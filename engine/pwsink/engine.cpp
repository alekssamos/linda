#include "link.h"

#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <thread>

#include <glib.h>
#include <sys/eventfd.h>
#include <unistd.h>

namespace linda::audio {

uint64_t monoNs() noexcept {
	timespec ts{};
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec * second + ts.tv_nsec;
}

uint64_t toNs(uint64_t ms) noexcept {
	return ms > UINT64_MAX / 1'000'000 ? UINT64_MAX : ms * 1'000'000;
}

static uint64_t after(uint64_t now, uint64_t ns) {
	return now + std::min(UINT64_MAX - now, ns);
}

void Devices::add(uint32_t id, const spa_dict& props) {
	auto property = [&](const char* key) -> const char* {
		auto* value = spa_dict_lookup(&props, key);
		return value && g_utf8_validate(value, -1, nullptr) ? value : "";
	};
	if (std::string_view(property("media.class")) != "Audio/Sink") return;
	const auto* name = property("node.name");
	if (!*name) return;
	const auto* description = property("node.description");
	remove(id);
	items.push_back({id, name, *description ? description : name});
}

void Devices::remove(uint32_t id) {
	std::erase_if(items, [id](const Device& device) { return device.id == id; });
}

Engine& Engine::instance() {
	static Engine engine;
	return engine;
}

int Engine::init() {
	std::call_once(once, [&] { status.store(start()); });
	return status.load();
}

int Engine::start() {
	pw_init(nullptr, nullptr);
	const auto* hooks = std::getenv("LINDA_PWSINK_TEST_HOOKS");
	testHooks = hooks && std::string_view(hooks) == "1";
	wakeFd = eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK);
	if (wakeFd < 0) return -errno;
	threadLoop = pw_thread_loop_new("pwsink", nullptr);
	if (!threadLoop) return -ENOMEM;
	auto* loop = pw_thread_loop_get_loop(threadLoop);
	auto onWake = [](void* data, int fd, uint32_t) noexcept {
		eventfd_t count;
		while (eventfd_read(fd, &count) < 0 && errno == EINTR) {}
		static_cast<Engine*>(data)->service();
	};
	auto onTimer = [](void* data, uint64_t) noexcept { static_cast<Engine*>(data)->service(); };
	if (!pw_loop_add_io(loop, wakeFd, SPA_IO_IN, false, +onWake, this)) return -ENOMEM;
	timer = pw_loop_add_timer(loop, +onTimer, this);
	if (!timer) return -ENOMEM;
	const int result = pw_thread_loop_start(threadLoop);
	if (result < 0) return result;
	signal();
	return 0;
}

void Engine::shutdown() {
	int running = 0;
	if (!status.compare_exchange_strong(running, -ESHUTDOWN)) return;
	pw_thread_loop_lock(threadLoop);
	disconnect();
	if (context) pw_context_destroy(context);
	context = nullptr;
	pw_thread_loop_unlock(threadLoop);
	pw_thread_loop_stop(threadLoop);
	std::lock_guard lock(streamsMutex);
	// A player can outlive shutdown. Keep its handle until pwsink_close.
	for (const auto& entry : pool) forget(entry.stream);
	pool.clear();
	poolSize.store(0);
	for (auto& stream : streams) stream->connected.store(false);
}

Engine::~Engine() {
	shutdown();
	if (threadLoop) pw_thread_loop_destroy(threadLoop);
	if (wakeFd >= 0) ::close(wakeFd);
}

void Engine::signal() noexcept {
	// EAGAIN means the loop has a wakeup pending already.
	while (eventfd_write(wakeFd, 1) < 0 && errno == EINTR) {}
}

Stream* Engine::open(Format format, const char* target) {
	const std::string name = target ? target : "";
	const auto now = monoNs();
	{
		std::lock_guard lock(streamsMutex);
		if (status.load() != 0) return nullptr;
		for (auto it = pool.rbegin(); it != pool.rend(); ++it) {
			auto* stream = it->stream;
			if (stream->format == format && stream->target == name) {
				pool.erase(std::next(it).base());
				poolSize.store(pool.size());
				stream->reuse(now);
				return stream;
			}
		}
	}
	bool expectConnection;
	{
		std::lock_guard lock(sinksMutex);
		expectConnection = !absent;
	}
	auto stream = std::make_shared<Stream>(format, name, now, expectConnection);
	{
		std::lock_guard lock(streamsMutex);
		if (status.load() != 0) return nullptr;
		streams.push_back(stream);
	}
	signal();
	return stream.get();
}

void Engine::forget(Stream* stream) {
	std::erase_if(streams, [stream](const auto& item) { return item.get() == stream; });
}

void Engine::evict(uint64_t now) {
	while (!pool.empty() && (pool.size() > poolMax || after(pool.front().since, poolIdleNs) <= now)) {
		forget(pool.front().stream);
		pool.erase(pool.begin());
	}
	poolSize.store(pool.size());
}

void Engine::close(Stream* stream) {
	const auto now = monoNs();
	stream->stop();
	stream->reset(now);
	{
		std::lock_guard lock(streamsMutex);
		if (status.load() != 0) {
			forget(stream);
			return;
		}
		try {
			pool.push_back({stream, now});
		} catch (const std::bad_alloc&) {
			forget(stream);
		}
		evict(now);
	}
	signal();
}

void Engine::keepAwake(uint64_t ms) {
	const auto until = after(monoNs(), toNs(ms));
	if (until < keepAwakeUntil.exchange(until)) signal();
}

void Engine::setLimits(uint64_t max, uint64_t idleMs) {
	{
		std::lock_guard lock(streamsMutex);
		poolMax = max;
		poolIdleNs = toNs(idleMs);
	}
	signal();
}

void Engine::blockLoop(uint64_t ms) {
	if (testHooks) {
		blockMs.store(ms);
		signal();
	}
}

std::vector<Device> Engine::devices(uint64_t waitMs) {
	std::unique_lock lock(sinksMutex);
	const auto wait = std::chrono::nanoseconds(std::min<uint64_t>(INT64_MAX / 2, toNs(waitMs)));
	settled.wait_for(lock, wait, [&] { return complete || absent; });
	return sinks.items;
}

void Engine::markAbsent() {
	{
		std::lock_guard lock(sinksMutex);
		absent = true;
		complete = false;
		sinks.items.clear();
	}
	connected.store(false);
	settled.notify_all();
}

void Engine::disconnect() {
	links.clear();
	attachedCount.store(0);
	if (registry) {
		spa_hook_remove(&registryHook);
		pw_proxy_destroy(reinterpret_cast<pw_proxy*>(registry));
		registry = nullptr;
	}
	if (core) {
		spa_hook_remove(&coreHook);
		pw_core_disconnect(core);
		core = nullptr;
	}
	lost = false;
	roundtrip = -1;
	markAbsent();
}

void Engine::connect() {
	if (!context) {
		auto* props = pw_properties_new("application.name", "Linda", "application.id", "linda", nullptr);
		if (props) context = pw_context_new(pw_thread_loop_get_loop(threadLoop), props, 0);
	}
	if (!context || !(core = pw_context_connect(context, nullptr, 0))) {
		markAbsent();
		return;
	}
	coreEvents.version = PW_VERSION_CORE_EVENTS;
	coreEvents.done = [](void* data, uint32_t id, int seq) noexcept {
		auto& engine = *static_cast<Engine*>(data);
		if (id != PW_ID_CORE || seq != engine.roundtrip) return;
		{
			std::lock_guard lock(engine.sinksMutex);
			engine.complete = true;
		}
		engine.settled.notify_all();
	};
	coreEvents.error = [](void* data, uint32_t id, int, int res, const char*) noexcept {
		if (id != PW_ID_CORE || res != -EPIPE) return;
		auto& engine = *static_cast<Engine*>(data);
		engine.lost = true;
		engine.signal();
	};
	pw_core_add_listener(core, &coreHook, &coreEvents, this);
	registry = pw_core_get_registry(core, PW_VERSION_REGISTRY, 0);
	if (!registry) {
		disconnect();
		return;
	}
	registryEvents.version = PW_VERSION_REGISTRY_EVENTS;
	registryEvents.global = [](void* data, uint32_t id, uint32_t, const char* type, uint32_t,
								const spa_dict* props) noexcept {
		if (!props || !type || std::string_view(type) != PW_TYPE_INTERFACE_Node) return;
		auto& engine = *static_cast<Engine*>(data);
		try {
			std::lock_guard lock(engine.sinksMutex);
			engine.sinks.add(id, *props);
		} catch (...) {
			// Skip this announcement if the list cannot grow.
		}
	};
	registryEvents.global_remove = [](void* data, uint32_t id) noexcept {
		auto& engine = *static_cast<Engine*>(data);
		std::lock_guard lock(engine.sinksMutex);
		engine.sinks.remove(id);
	};
	pw_registry_add_listener(registry, &registryHook, &registryEvents, this);
	roundtrip = pw_core_sync(core, PW_ID_CORE, 0);
	{
		std::lock_guard lock(sinksMutex);
		absent = false;
	}
	connected.store(true);
}

void Engine::service() noexcept {
	if (status.load() == -ESHUTDOWN) return;
	try {
		if (auto ms = blockMs.exchange(0)) std::this_thread::sleep_for(std::chrono::milliseconds(ms));
		reconcile(monoNs());
	} catch (...) {
		// In particular a failed snapshot allocation must not escape into C.
		const auto now = monoNs();
		armTimer(now + second, now);
	}
}

void Engine::reconcile(uint64_t now) {
	if (lost) {
		disconnect();
		nextConnect = now + second;
	}
	auto next = updateActivity(now);
	std::vector<std::shared_ptr<Stream>> current;
	{
		std::lock_guard lock(streamsMutex);
		evict(now);
		if (!pool.empty()) next = std::min(next, after(pool.front().since, poolIdleNs));
		current = streams;
	}
	std::erase_if(links, [&](const auto& link) {
		auto& stream = link->stream;
		if (std::find(current.begin(), current.end(), stream) == current.end()) return true;
		if (!stream->broken.exchange(false)) return false;
		stream->retryNs = now + second;
		return true;
	});
	if (!core && now >= nextConnect) {
		connect();
		nextConnect = now + second;
	}
	if (!core) next = std::min(next, nextConnect);
	for (auto& stream : current) {
		stream->connected.store(core != nullptr);
		if (!core || stream->attachedNs.load()) continue;
		if (stream->retryNs <= now) {
			auto link = std::make_unique<Link>(*this, stream);
			if (link->attach(core, now)) {
				links.push_back(std::move(link));
				continue;
			}
			stream->retryNs = now + second;
		}
		next = std::min(next, stream->retryNs);
	}
	for (auto& link : links) link->watchNode(registry);
	attachedCount.store(links.size());
	armTimer(next, now);
}

uint64_t Engine::updateActivity(uint64_t now) {
	constexpr auto drainCheck = second / 10;
	const auto awake = keepAwakeUntil.load();
	uint64_t next = UINT64_MAX;
	for (auto& link : links) {
		auto& stream = *link->stream;
		auto check = [&] { return now + (stream.silenced() ? second : stream.pendingNs()) + drainCheck; };
		if (!stream.active.load()) {
			if (!stream.empty()) {
				stream.active.store(true);
				link->setActive(true);
				next = std::min(next, std::max(awake, check()));
			}
		} else if (!stream.processCalls.load()) {
			// Let the session manager finish linking the new stream.
			next = std::min(next, now + second);
		} else if (now < awake) {
			next = std::min(next, awake);
		} else if (!stream.empty()) {
			next = std::min(next, check());
		} else if (stream.drainFrames.load()) {
			next = std::min(next, now + drainCheck);
		} else if (stream.deactivateIfEmpty()) {
			link->setActive(false);
		} else {
			next = std::min(next, now + second);
		}
	}
	return next;
}

void Engine::armTimer(uint64_t deadline, uint64_t now) noexcept {
	timespec value{}, interval{};
	if (deadline != UINT64_MAX) {
		deadline = std::max(deadline, now + 1'000'000);
		value.tv_sec = deadline / second;
		value.tv_nsec = deadline % second;
	}
	pw_loop_update_timer(pw_thread_loop_get_loop(threadLoop), timer, &value, &interval, true);
}

} // namespace linda::audio
