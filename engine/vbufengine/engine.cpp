#include "engine.hpp"

namespace vbuf {
namespace {
std::atomic<uint64_t> nextDocId{1};

void invalidateDoc(Doc& d, const string& path, const string& why) {
	if (d.aborted()) return;
	if (d.walking || d.updating) {
		if (d.early.size() < MAX_EARLY)
			d.early.emplace_back(path, why + " while walking");
		else
			d.resync = true;
	} else if (auto t = targetFor(d.objects, path, d.root)) {
		d.reason(why + " " + path.substr(path.rfind('/') + 1));
		d.fingerprint.reset();
		d.invalid.insert(*t);
		++d.changes;
		d.lastChange = Clock::now();
		if (!d.since) d.since = d.lastChange;
	}
}
} // namespace

bool Inbox::send(Request request) {
	{
		std::lock_guard lock(mutex);
		if (stopping || exited) return false;
		requests.push_back(std::move(request));
	}
	g_main_context_wakeup(context.get());
	return true;
}

void Inbox::signal(GDBusMessage* msg) {
	{
		std::lock_guard lock(mutex);
		if (stopping || exited) return;
		if (signals.size() >= MAX_SIGNALS) {
			signals.pop_front();
			overflow = true;
		}
		signals.emplace_back(static_cast<GDBusMessage*>(g_object_ref(msg)), g_object_unref);
	}
	g_main_context_wakeup(context.get());
}

void AppHints::insert(const string& bus, const AppHint& hint) {
	if (hints.insert_or_assign(bus, hint).second) order.push_back(bus);
	if (order.size() > MAX_HINTS) {
		hints.erase(order.front());
		order.pop_front();
	}
}
void AppHints::remove(const string& bus) {
	if (hints.erase(bus)) std::erase(order, bus);
}

Doc::Doc(const Request& r)
	: id(nextDocId++), bus(r.bus), root(r.path), handle(r.handle), reuse(r.flags & 2), cancel(r.cancel) {
}
optional<Instant> Doc::due(Instant now) const {
	if (resync || loadComplete) return now;
	if (!since) return reconcileDue;
	auto deadline = *since + 100ms;
	// Inserting a list can generate hundreds of events for the same parent.
	// Start its more expensive update after a quiet interval, keeping the
	// original deadline if the burst continues or spills into other targets.
	if (changes >= 16 && invalid.size() == 1) return std::min(deadline, lastChange + 10ms);
	return deadline;
}
void Doc::trigger() {
	if (unsupported || truncated || aborted()) return;
	stage = 0;
	fingerprint.reset();
	auto target = Clock::now() + RECONCILE_DELAYS[0];
	if (!reconcileDue || *reconcileDue > target) reconcileDue = target;
}
void Doc::schedule(size_t next) {
	if (unsupported || truncated || aborted() || reconcileDue) return;
	stage = std::min(next, STEADY);
	reconcileDue = Clock::now() + RECONCILE_DELAYS[stage];
}
void Doc::checkUrl() {
	urlCheck = true;
	if (!since) since = Clock::now();
}
void Doc::requestResync() {
	resync = true;
	fingerprint.reset();
	reconcileDue.reset();
	reason("resync");
}
void Doc::reason(string signal) {
	if (why.size() < 8) why.push_back(std::move(signal));
}

Ptr<App> Engine::findApp(const string& name) {
	auto* app = lookup(apps, name);
	return app ? *app : nullptr;
}
bool Engine::chromium(const string& name) {
	auto app = findApp(name);
	return app && app->chromium();
}
void Engine::cleanup(const string& name) {
	if (!docsOf(name).empty()) return;
	auto app = apps.extract(name);
	if (app.empty()) return;
	hints.insert(name, *app.mapped());
	unsubscribe(bus, app.mapped()->rules);
}

vector<Ptr<Doc>> Engine::docsOf(const string& name) {
	vector<Ptr<Doc>> found;
	for (auto& [key, d] : docs)
		if (d->bus == name) found.push_back(d);
	return found;
}
Ptr<Doc> Engine::doc(const string& name, const string& path) {
	auto it = docs.find({name, path});
	return it != docs.end() ? it->second : nullptr;
}
void Engine::drop(Ptr<Doc> d) {
	if (doc(d->bus, d->root) == d) docs.erase({d->bus, d->root});
	g_cancellable_cancel(d->cancel.get());
	named.pruneDoc(d->id);
	cleanup(d->bus);
}
void Engine::emit(
	const string& name, const string& path, const Strings& events, optional<Words> stream, Json info) {
	info["bus"] = name;
	info["doc"] = path;
	info["events"] = events;
	if (!info.contains("docURL")) {
		auto d = doc(name, path);
		info["docURL"] = d ? d->url : "";
	}
	output->push(epoch, {std::move(stream), info.dump()});
}

void Engine::invalidate(const string& name, const string& path, const string& why) {
	for (auto& d : docsOf(name)) {
		invalidateDoc(*d, path, why);
	}
}
void Engine::replay(Doc& d) {
	Paths seen;
	for (auto& [path, why] : std::exchange(d.early, {}))
		if (seen.insert(path).second) invalidate(d.bus, path, why);
}

void Engine::onSignal(GDBusMessage* msg) {
	const char* member = g_dbus_message_get_member(msg);
	const char* sender = g_dbus_message_get_sender(msg);
	const char* iface = g_dbus_message_get_interface(msg);
	const char* path = g_dbus_message_get_path(msg);
	auto* body = g_dbus_message_get_body(msg);
	if (!member || !sender || !iface || !path || !body) return;
	if (string_view(member) == "NameOwnerChanged" && string_view(sender) == "org.freedesktop.DBus" &&
		g_variant_is_of_type(body, G_VARIANT_TYPE("(sss)"))) {
		const char *name, *old, *next;
		g_variant_get(body, "(&s&s&s)", &name, &old, &next);
		if (!*next) appGone(name);
		return;
	}
	try {
		if (auto e = mirror::decode::event(sender, path, iface, member, body)) onEvent(*e);
	} catch (const mirror::Error&) {
	}
}

void Engine::onEvent(const Event& e) {
	auto d = doc(e.sender, e.path);
	if (e.eventClass == "Document") {
		if (e.member == "LoadComplete")
			loadComplete(e.sender, e.path);
		else if (e.member == "Reload" && d)
			emit(e.sender, e.path, {"reload"});
		return;
	}
	if (e.eventClass != "Object") return;
	if (e.member == "ChildrenChanged") {
		bool structural = e.detail1 >= 0;
		if (!structural && e.minorKind() == "remove") {
			auto* ref = std::get_if<ObjRef>(&e.any);
			if (ref && ref->bus == e.sender && !ref->isNull()) {
				for (auto& current : docsOf(e.sender)) {
					auto* obj = lookup(current->objects, ref->path);
					if (obj && !obj->isTextLeaf()) structural = true;
				}
			}
		}
		if (structural) invalidate(e.sender, e.path, "children-changed:" + e.minor);
	} else if (e.member == "TextChanged") {
		invalidate(e.sender, e.path, "text-changed:" + e.minor);
	} else if (e.member == "StateChanged") {
		auto state = e.minorKind();
		auto trigger = [&] {
			if (chromium(e.sender))
				for (auto& current : docsOf(e.sender))
					if (current == d || current->objects.contains(e.path)) current->trigger();
		};
		if (state == "focused" && e.detail1 == 1) {
			if (d) d->checkUrl();
			trigger();
		} else if (state == "defunct" && d && e.detail1 == 1) {
			emit(e.sender, e.path, {"gone"});
			drop(d);
		} else if (!(state == "busy" && d) &&
			!oneOf(state, "focused", "showing", "active", "stale", "armed", "selectable-text")) {
			invalidate(e.sender, e.path, "state-changed:" + e.minor + " " + std::to_string(e.detail1));
			if (oneOf(state, "selected", "checked", "pressed", "expanded")) trigger();
		}
	} else if (e.member == "PropertyChange") {
		invalidate(e.sender, e.path, "property-change:" + e.minor);
		if (d && e.minor == "accessible-name") {
			d->checkUrl();
			if (chromium(e.sender)) d->trigger();
		}
	}
}

void Engine::loadComplete(const string& name, const string& path) {
	if (auto d = doc(name, path)) {
		d->loadComplete = true;
		d->urlCheck = true;
		d->reason("load-complete");
		if (!d->walking && !d->updating && !d->since) d->since = Clock::now();
		return;
	}
	if (docsOf(name).empty()) return;
	emit(name, path, {"loadComplete"});
	if (auto app = findApp(name)) checkFrame(name, path, app->client);
}
Running Engine::checkFrame(string name, string path, Ptr<Client> client) {
	CountTask active(tasks);
	// Parent can arrive after a replacement render. Only the watches alive
	// when this LoadComplete arrived are candidates for retirement or refresh.
	const auto cutoff = nextDocId.load();
	auto frame = co_await parentOf(*client, stopping.get(), path);
	if (!frame) co_return;
	for (auto& d : docsOf(name)) {
		if (d->id >= cutoff) continue;
		if (d->root != path && d->frame == frame) {
			emit(name, d->root, {"gone"});
			drop(d);
		} else {
			invalidateDoc(*d, *frame, "load-complete");
		}
	}
}

void Engine::appGone(const string& name) {
	auto app = apps.extract(name);
	if (!app.empty()) unsubscribe(bus, app.mapped()->rules);
	hints.remove(name);
	for (auto& d : docsOf(name)) {
		emit(name, d->root, {"gone"});
		drop(d);
	}
}

void Engine::dispatch(Request r, vector<std::pair<Ptr<Doc>, Request>>& renders) {
	auto existing = doc(r.bus, r.path);
	switch (r.op) {
		case Operation::Render: {
			if (g_cancellable_is_cancelled(r.cancel.get())) {
				r.reply->set_value({{}, R"({"error":"render timed out"})"});
				break;
			}
			auto d = std::make_shared<Doc>(r);
			if (existing) {
				named.cloneDoc(existing->id, d->id);
				g_cancellable_cancel(existing->cancel.get());
			}
			docs[{d->bus, d->root}] = d;
			renders.emplace_back(d, std::move(r));
			break;
		}
		case Operation::Unwatch:
			if (existing) drop(existing);
			break;
		case Operation::Reconcile:
			if (existing && chromium(r.bus)) existing->trigger();
			break;
		case Operation::Resync:
			if (existing) existing->requestResync();
			break;
		case Operation::Cancel:
			if (existing && existing->aborted()) drop(existing);
			break;
	}
}

optional<Instant> Engine::due() {
	auto now = Clock::now();
	optional<Instant> next;
	for (auto& [key, d] : docs) {
		if (d->walking || d->updating || d->reconciling || d->aborted()) continue;
		auto at = d->due(now);
		if (!at) continue;
		if (*at > now) {
			if (!next || *next > *at) next = *at;
		} else if (auto app = findApp(d->bus)) {
			if (d->resync || d->loadComplete || d->since)
				update(d, app);
			else
				reconcile(d, app);
			// A task with no RPC may finish synchronously and rearm itself.
			if (!d->updating && !d->reconciling && d->reconcileDue && (!next || *next > *d->reconcileDue))
				next = d->reconcileDue;
		}
	}
	return next;
}

void Engine::run() {
	auto* context = inbox->context.get();
	g_main_context_push_thread_default(context);
	auto* timer = g_timeout_source_new(0);
	g_source_set_callback(timer, [](gpointer) -> gboolean { return G_SOURCE_CONTINUE; }, nullptr, nullptr);
	g_source_attach(timer, context);
	try {
		while (!inbox->stopping) {
			std::deque<Request> requests;
			std::deque<Message> signals;
			bool overflow;
			{
				std::lock_guard lock(inbox->mutex);
				for (int i = 0; i < 32 && !inbox->requests.empty(); ++i) {
					requests.push_back(std::move(inbox->requests.front()));
					inbox->requests.pop_front();
				}
				for (int i = 0; i < 64 && !inbox->signals.empty(); ++i) {
					signals.push_back(std::move(inbox->signals.front()));
					inbox->signals.pop_front();
				}
				overflow = std::exchange(inbox->overflow, false);
			}
			// Admit a FIFO burst before polling any render. A back-to-back
			// unwatch or replacement then costs no accessibility calls.
			vector<std::pair<Ptr<Doc>, Request>> renders;
			for (auto& r : requests)
				dispatch(std::move(r), renders);
			for (auto& msg : signals)
				onSignal(msg.get());
			if (overflow)
				for (auto& [key, d] : docs)
					d->requestResync();
			for (auto& [d, r] : renders)
				render(d, std::move(r));
			auto next = due();
			g_source_set_ready_time(timer,
				next ? g_get_monotonic_time() +
						std::max<int64_t>(0,
							std::chrono::duration_cast<std::chrono::microseconds>(*next - Clock::now())
								.count())
					 : -1);
			bool wait;
			{
				std::lock_guard lock(inbox->mutex);
				wait = !inbox->stopping && inbox->requests.empty() && inbox->signals.empty();
			}
			g_main_context_iteration(context, wait);
		}
	} catch (...) {
		inbox->stopping = true;
	}
	g_source_destroy(timer);
	g_source_unref(timer);
	g_cancellable_cancel(stopping.get());
	for (auto& [key, d] : docs)
		g_cancellable_cancel(d->cancel.get());
	if (filter) g_dbus_connection_remove_filter(bus.get(), filter);
	while (tasks)
		g_main_context_iteration(context, TRUE);
	g_main_context_pop_thread_default(context);
}

} // namespace vbuf
