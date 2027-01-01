#include "vbuf.h"
#include "engine.hpp"

#include <cstring>
#include <pthread.h>

namespace vbuf {

void Output::push(uint64_t source, Batch batch) {
	std::lock_guard lock(mutex);
	if (source != epoch) return;
	batches.push_back(std::move(batch));
	if (batches.size() > MAX_BATCHES) batches.pop_front();
	ready.notify_all();
}

int Output::next(Milliseconds timeout, Batch& batch) {
	auto deadline = Clock::now() + timeout;
	std::unique_lock lock(mutex);
	// A polling caller entering after shutdown must neither spin nor consume
	// output from an engine that restarts during this wait.
	if (shutdown) {
		ready.wait_until(lock, deadline, [] { return false; });
		return -1;
	}
	ready.wait_until(lock, deadline, [&] { return shutdown || !batches.empty(); });
	if (batches.empty()) return shutdown ? -1 : 0;
	batch = std::move(batches.front());
	batches.pop_front();
	return 1;
}

namespace {
struct Worker {
	Ptr<Inbox> inbox;
	Ptr<Output> output;
	uint64_t epoch;
	static void* run(void* data) noexcept {
		std::unique_ptr<Worker> worker(static_cast<Worker*>(data));
		auto& in = *worker->inbox;
		pthread_setname_np(pthread_self(), "vbuf engine");
		try {
			Engine(worker->inbox, worker->output, worker->epoch).run();
		} catch (...) {
		}
		{
			std::lock_guard lock(in.mutex);
			in.exited = true;
			in.requests.clear();
			in.signals.clear();
		}
		in.done.set_value();
		return nullptr;
	}
};

// Lock order is runtime, then either output or inbox. The engine thread
// never needs the runtime lock. Do not hold it while waiting for shutdown.
struct Runtime {
	std::mutex mutex;
	Ptr<Output> output = std::make_shared<Output>();
	Ptr<Inbox> active;
	pthread_t thread{};

	Ptr<Inbox> start() {
		std::lock_guard lock(mutex);
		if (active) {
			if (!active->exited) return active;
			pthread_join(thread, nullptr);
			active.reset();
		}
		auto in = std::make_shared<Inbox>();
		std::lock_guard queueLock(output->mutex);
		// Transfer ownership before pthread_create can run the worker.
		auto* worker = new Worker{in, output, output->epoch + 1};
		pthread_attr_t attr;
		int error = pthread_attr_init(&attr);
		if (!error) {
			// Deeply nested pages may recurse up to the explicit storage limit.
			error = pthread_attr_setstacksize(&attr, 32U << 20);
			if (!error) error = pthread_create(&thread, &attr, Worker::run, worker);
			pthread_attr_destroy(&attr);
		}
		if (error) {
			delete worker;
			throw std::system_error(error, std::generic_category(), "failed to start engine thread");
		}
		++output->epoch;
		output->shutdown = false;
		active = in;
		return in;
	}
	void stop() {
		Ptr<Inbox> in;
		pthread_t old;
		{
			std::lock_guard lock(mutex);
			in = std::exchange(active, {});
			old = thread;
			std::lock_guard queueLock(output->mutex);
			++output->epoch;
			output->shutdown = true;
			output->batches.clear();
			output->ready.notify_all();
			if (in) {
				in->stopping = true;
				g_main_context_wakeup(in->context.get());
			}
			named.clear();
		}
		if (!in) return;
		if (in->done.get_future().wait_for(2s) == std::future_status::ready)
			pthread_join(old, nullptr);
		else
			pthread_detach(old);
	}
	~Runtime() {
		try {
			if (active) stop();
		} catch (...) {
		}
	}
};
Runtime& runtime() {
	static Runtime instance;
	return instance;
}

string argument(const char* s) {
	if (!s) throw std::invalid_argument("null string argument");
	if (!g_utf8_validate(s, -1, nullptr)) throw std::invalid_argument("invalid UTF-8 argument");
	return s;
}
char* copy(const char* s) {
	auto n = std::strlen(s) + 1;
	auto* data = new char[n];
	std::memcpy(data, s, n);
	return data;
}
bool clear(uint16_t** stream, size_t* length, char** info) {
	if (stream) *stream = nullptr;
	if (length) *length = 0;
	if (info) *info = nullptr;
	return stream && length && info;
}

void give(const Batch& batch, uint16_t** stream, size_t* length, char** info) {
	std::unique_ptr<char[]> text(copy(batch.info.c_str()));
	if (batch.stream) {
		auto n = batch.stream->size();
		auto* out = new uint16_t[n];
		std::memcpy(out, batch.stream->data(), n * sizeof(uint16_t));
		*stream = out;
		*length = n;
	}
	*info = text.release();
}

Batch render(Request r) {
	auto in = runtime().start();
	r.cancel = cancellation();
	r.reply = std::make_shared<std::promise<Batch>>();
	auto reply = r.reply->get_future();
	auto cancel = r.cancel;
	Request abort(Operation::Cancel, r.bus, r.path);
	if (in->send(std::move(r))) {
		auto end = Clock::now() + MAX_WALK_TIME + 15s;
		while (!in->stopping && !in->exited) {
			if (reply.wait_until(std::min(end, Clock::now() + 250ms)) == std::future_status::ready) {
				try {
					return reply.get();
				} catch (const std::future_error&) {
					break;
				}
			}
			if (Clock::now() >= end) {
				g_cancellable_cancel(cancel.get());
				in->send(std::move(abort));
				return {{}, R"({"error":"render timed out"})"};
			}
		}
		g_cancellable_cancel(cancel.get());
	}
	return {{}, R"({"error":"the engine shut down"})"};
}
void notify(Operation op, const char* bus, const char* doc) noexcept {
	try {
		Request r(op, argument(bus), argument(doc));
		auto& rt = runtime();
		std::lock_guard lock(rt.mutex);
		if (rt.active) rt.active->send(std::move(r));
	} catch (...) {
	}
}
} // namespace

} // namespace vbuf

extern "C" {
int32_t bre_vbuf_render(const char* bus, const char* doc, int32_t handle, uint32_t flags, uint16_t** stream,
	size_t* length, char** info) noexcept {
	try {
		if (!vbuf::clear(stream, length, info)) throw std::invalid_argument("null output pointer");
		vbuf::Request request(vbuf::Operation::Render, vbuf::argument(bus), vbuf::argument(doc));
		request.handle = handle;
		request.flags = flags & 3;
		auto batch = vbuf::render(std::move(request));
		vbuf::give(batch, stream, length, info);
		return batch.stream.has_value();
	} catch (const std::exception& e) {
		try {
			if (info) *info = vbuf::copy(vbuf::Json{{"error", e.what()}}.dump().c_str());
		} catch (...) {
		}
	} catch (...) {
	}
	return 0;
}

int32_t bre_vbuf_next(uint32_t timeoutMs, uint16_t** stream, size_t* length, char** info) noexcept {
	try {
		if (!vbuf::clear(stream, length, info)) return -1;
		vbuf::Batch batch;
		auto result = vbuf::runtime().output->next(vbuf::Milliseconds(timeoutMs), batch);
		if (result == 1) vbuf::give(batch, stream, length, info);
		return result;
	} catch (...) {
		return -1;
	}
}

void bre_vbuf_unwatch(const char* bus, const char* doc) noexcept {
	vbuf::notify(vbuf::Operation::Unwatch, bus, doc);
}
void bre_vbuf_reconcile(const char* bus, const char* doc) noexcept {
	vbuf::notify(vbuf::Operation::Reconcile, bus, doc);
}
void bre_vbuf_resync(const char* bus, const char* doc) noexcept {
	vbuf::notify(vbuf::Operation::Resync, bus, doc);
}
void bre_vbuf_shutdown() noexcept {
	try {
		vbuf::runtime().stop();
	} catch (...) {
	}
}
void bre_vbuf_free_stream(uint16_t* stream, size_t) noexcept {
	delete[] stream;
}
void bre_vbuf_free_str(char* s) noexcept {
	delete[] s;
}
int32_t bre_vbuf_named_id(const char* path) noexcept {
	try {
		return vbuf::named.id(vbuf::argument(path));
	} catch (...) {
		return 0;
	}
}
char* bre_vbuf_named_path(int32_t id) noexcept {
	try {
		auto path = vbuf::named.path(id);
		return path ? vbuf::copy(path->c_str()) : nullptr;
	} catch (...) {
		return nullptr;
	}
}
}
