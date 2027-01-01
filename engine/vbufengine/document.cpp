#include "engine.hpp"

namespace vbuf {
using mirror::IFACE_ACCESSIBLE;
using mirror::IFACE_PROPERTIES;
namespace decode = mirror::decode;
namespace {
constexpr char DOCUMENT[] = "org.a11y.atspi.Document";
constexpr unsigned PRIME_DELAYS[] = {
	10, 10, 20, 20, 40, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50};
const Paths NO_REUSE;
} // namespace

bool bySubtrees() {
	static const bool enabled = g_strcmp0(g_getenv("LINDA_VBUF_WALK"), "objects") != 0;
	return enabled;
}

namespace {
string docUrl(const Reply& r) {
	if (r) {
		try {
			for (auto& [k, v] : decode::attributes(r.body.get()))
				if (isDocUrl(k)) return v;
		} catch (const mirror::Error&) {
		}
	}
	return {};
}
optional<string> parent(const Reply& r) {
	if (r) {
		try {
			return decode::refProperty(r.body.get()).path;
		} catch (const mirror::Error&) {
		}
	}
	return {};
}
} // namespace

Task<optional<string>> parentOf(const Client& client, GCancellable* cancel, const string& path) {
	auto r = co_await ask(
		client, cancel, path, IFACE_PROPERTIES, "Get", g_variant_new("(ss)", IFACE_ACCESSIBLE, "Parent"));
	co_return parent(r);
}

namespace {
// Gecko starts filling these caches on demand without announcing readiness.
Task<size_t> prime(const Client& client, GCancellable* cancel, const string& root) {
	for (size_t i = 0;; ++i) {
		auto r = co_await ask(client, cancel, root, IFACE_ACCESSIBLE, "GetAttributes");
		if (r) {
			try {
				if (!decode::attributes(r.body.get()).empty()) co_return i + 1;
			} catch (const mirror::Error&) {
				co_return i + 1;
			}
		} else if (r.isConnectionLost() || r.isGone() || r.isUnknownMethod())
			co_return i + 1;
		if (i == std::size(PRIME_DELAYS)) co_return i + 1;
		co_await Delay{PRIME_DELAYS[i]};
	}
}

Task<bool> primeActions(const Client& client, GCancellable* cancel, const string& link) {
	for (size_t i = 0;; ++i) {
		auto reply = co_await ask(
			client, cancel, link, IFACE_PROPERTIES, "Get", g_variant_new("(ss)", IFACE_ACTION, "NActions"));
		if (!reply || !g_variant_is_of_type(reply.body.get(), G_VARIANT_TYPE("(v)"))) co_return false;
		Variant n(g_variant_get_child_value(reply.body.get(), 0), g_variant_unref);
		for (int depth = 0; depth < 2 && g_variant_is_of_type(n.get(), G_VARIANT_TYPE_VARIANT); ++depth)
			n.reset(g_variant_get_variant(n.get()), g_variant_unref);
		if (!g_variant_is_of_type(n.get(), G_VARIANT_TYPE_INT32)) co_return false;
		if (g_variant_get_int32(n.get()) > 0 || i == 12) co_return true;
		co_await Delay{PRIME_DELAYS[i]};
	}
}

bool busy(const Objects& objects, const string& path) {
	auto* root = lookup(objects, path);
	return root && hasState(root->states, mirror::STATE_BUSY);
}

bool defunct(const Objects& objects, const string& path) {
	auto* root = lookup(objects, path);
	return root && hasState(root->states, mirror::STATE_DEFUNCT);
}

void applyMarks(Objects& objects, const vector<Mark>& marks) {
	for (auto& m : marks) {
		if (auto* o = lookup(objects, m.path)) {
			o->rendered = true;
			o->childReuse = m.childReuse;
			o->escalate = m.escalate;
			o->childCtx = m.childCtx;
		}
	}
}
void walkInfo(Json& info, const Walk& walk) {
	info["calls"] = walk.calls;
	info["walkSeconds"] = walk.seconds();
	string field = walk.slowestField ? "Some(" + string(fieldName(*walk.slowestField)) + ")" : "None";
	info["slowestCall"] = {walk.slowest, field, walk.slowestPath};
}
} // namespace

Running Engine::render(Ptr<Doc> d, Request request) {
	CountTask active(tasks);
	auto info = Json::object();
	bool sent = false;
	try {
		co_await renderDoc(*d, request, info, sent);
		co_return;
	} catch (const std::exception& e) {
		info["error"] = e.what();
	} catch (...) {
		info["error"] = "render failed";
	}
	if (d->aborted()) info["error"] = "unwatched";
	drop(d);
	if (!sent) request.reply->set_value({{}, info.dump(-1, ' ', false, Json::error_handler_t::replace)});
}

Task<bool> Engine::renderDoc(Doc& d, const Request& request, Json& info, bool& sent) {
	auto begin = Clock::now();
	auto* cancel = d.cancel.get();
	check(cancel);
	auto app = co_await connect(d, info);
	bool progressive = request.flags & 1;
	for (;;) {
		check(cancel);
		auto client = app->client;
		if (app->gecko() && !app->primed) {
			auto t = Clock::now();
			info["primeCalls"] = co_await prime(*client, cancel, d.root);
			info["primeSeconds"] = elapsed(t);
			if (!client->lost()) app->primed = true;
		}
		Calls init(cancel);
		init.add(*client, d.root, DOCUMENT, "GetAttributes");
		init.add(*client, d.root, IFACE_PROPERTIES, "Get", g_variant_new("(ss)", IFACE_ACCESSIBLE, "Parent"));
		auto replies = co_await init;
		d.url = docUrl(replies[0]);
		info["docURL"] = d.url;
		d.frame = parent(replies[1]);
		auto before = client->counters().calls;
		Walk walk(*client, cancel);
		walk.chromium = app->chromium();
		walk.subtrees = bySubtrees();
		walk.start(d.root);
		if (progressive && !sent) {
			walk.progress = [&, paint = FirstPaint{}]() mutable {
				if (sent || !walk.objects.at(d.root).complete()) return;
				auto minimum = paint.minimumNodes(walk.objects.size(), walk.complete, walk.seconds());
				if (!minimum || client->lost()) return;
				Renderer first(walk.objects, d.handle, d.root, true, NO_REUSE, d.id);
				first.render(d.root);
				if (first.nodes < *minimum) return;
				auto part = info;
				app->takeNote(part);
				part["complete"] = false;
				part["busy"] = busy(walk.objects, d.root);
				part["objects"] = first.nodes;
				part["seconds"] = elapsed(begin);
				check(cancel);
				request.reply->set_value({std::move(first.out), part.dump()});
				sent = true;
			};
		}
		co_await walk;
		check(cancel);
		if (client->transport == Transport::PeerToPeer && client->lost()) {
			auto why = "its peer-to-peer connection was lost during a render: " + *client->lost();
			co_await fallback(d, *app, client, why);
			continue;
		}
		// A closed document renders as an empty stream, which is not a buffer.
		// Firefox still answers calls on a closed page's root, so a walk that
		// found no gone object must also check the root for STATE_DEFUNCT.
		if (!sent && (!walk.gone.empty() || defunct(walk.objects, d.root))) throw std::runtime_error("gone");
		if (app->gecko() && !app->actionsPrimed && walk.firstLink) {
			auto& link = *walk.firstLink;
			if (walk.objects.at(link).nActions > 0)
				app->actionsPrimed = true;
			else
				app->actionsPrimed = co_await primeActions(*client, cancel, link);
		}
		walkInfo(info, walk);
		info["calls"] = client->counters().calls - before;
		info["walkErrors"] = walk.errors;
		info["walkTimeouts"] = walk.timeouts;
		info["walkTruncated"] = walk.truncated;
		info["documentObjects"] = walk.objects.size();
		auto state = co_await ask(*client, cancel, d.root, IFACE_ACCESSIBLE, "GetState");
		bool live = busy(walk.objects, d.root);
		if (state) {
			try {
				live = hasState(decode::states(state.body.get()), mirror::STATE_BUSY);
			} catch (const mirror::Error&) {
			}
		}
		info["busy"] = live || d.loadComplete;
		auto t = Clock::now();
		Renderer r(walk.objects, d.handle, d.root, false, NO_REUSE, d.id);
		if (sent) replacePrefix(r.out, d.handle, idOf(d.root, d.id, &r.namedIds).value_or(0));
		r.render(d.root);
		check(cancel);
		named.pruneDoc(d.id, r.namedIds);
		info["renderSeconds"] = elapsed(t);
		info["objects"] = r.nodes;
		info["complete"] = true;
		info["seconds"] = elapsed(begin);
		d.objects = std::move(walk.objects);
		applyMarks(d.objects, r.marks);
		app->takeNote(info);
		if (sent)
			emit(d.bus, d.root, {"complete"}, std::move(r.out), std::move(info));
		else {
			request.reply->set_value({std::move(r.out), info.dump()});
			sent = true;
		}
		d.walking = false;
		d.truncated = walk.truncated;
		replay(d);
		if (app->chromium()) d.schedule(2);
		co_return true;
	}
}

optional<string> targetFor(const Objects& objects, const string& path, const string& root) {
	const string* current = &path;
	optional<string> rendered;
	for (size_t hops = 0; hops <= objects.size(); ++hops) {
		auto* o = lookup(objects, *current);
		if (!o) break;
		if (o->rendered) {
			rendered = *current;
			if (!o->escalate || *current == root) break;
		}
		if (!o->parent) break;
		current = &*o->parent;
	}
	return rendered;
}
bool parentCycle(const Objects& objects, const string& path) {
	Paths seen;
	auto* p = &path;
	while (p) {
		if (!seen.insert(*p).second) return true;
		auto* obj = lookup(objects, *p);
		p = obj && obj->parent ? &*obj->parent : nullptr;
	}
	return false;
}
Strings trailingSpine(const Objects& objects, const string& root) {
	Strings out;
	Paths seen;
	auto* path = &root;
	while (out.size() < 64 && seen.insert(*path).second) {
		out.push_back(*path);
		auto* obj = lookup(objects, *path);
		if (!obj || !obj->childReuse || obj->children.empty()) break;
		path = &obj->children.back();
	}
	return out;
}

std::pair<Strings, Paths> targets(const Objects& objects, const Paths& invalid) {
	Paths dirty;
	Strings roots;
	for (auto& path : invalid) {
		auto* o = lookup(objects, path);
		if (!o) continue;
		dirty.insert(path);
		bool nested = false;
		for (size_t i = 0; o && o->parent && i < objects.size(); ++i) {
			nested |= invalid.contains(*o->parent);
			dirty.insert(*o->parent);
			o = lookup(objects, *o->parent);
		}
		if (!nested) roots.push_back(path);
	}
	return {std::move(roots), std::move(dirty)};
}
Strings merge(Objects& objects, Objects& found, const Strings& roots, const Paths& kept) {
	Paths remove;
	for (auto& t : roots) {
		auto* old = lookup(objects, t);
		if (auto* o = lookup(found, t); o && old) o->parent = old->parent;
		Strings stack{t};
		while (!stack.empty()) {
			auto path = std::move(stack.back());
			stack.pop_back();
			if (kept.contains(path) || !remove.insert(path).second) continue;
			if (auto* o = lookup(objects, path)) {
				for (auto& c : o->children)
					if (auto* child = lookup(objects, c); child && child->parent == path) stack.push_back(c);
			}
		}
	}
	Strings removed;
	for (auto& p : remove) {
		objects.erase(p);
		if (!found.contains(p) && isNamedPath(p)) removed.push_back(p);
	}
	objects.merge(found);
	for (auto& [path, o] : found)
		objects.at(path) = std::move(o);
	return removed;
}

bool routeChanged(string_view a, string_view b) {
	return !a.empty() && !b.empty() && a.substr(0, a.find('#')) != b.substr(0, b.find('#'));
}

namespace {
struct RetryUpdate {};
} // namespace

Task<optional<Words>> Engine::rewalk(Doc& d, App& app, Json& info) {
	auto client = app.client;
	Walk walk(*client, d.cancel.get());
	walk.chromium = app.chromium();
	walk.subtrees = bySubtrees();
	walk.start(d.root);
	co_await walk;
	check(d.cancel.get());
	if (client->transport == Transport::PeerToPeer && client->lost()) {
		auto why = "its peer-to-peer connection was lost during an update: " + *client->lost();
		co_await fallback(d, app, client, why);
		throw RetryUpdate{};
	}
	if (!walk.gone.empty()) co_return std::nullopt;
	Renderer r(walk.objects, d.handle, d.root, false, NO_REUSE, d.id);
	auto root = idOf(d.root, d.id);
	if (root) replacePrefix(r.out, d.handle, *root);
	auto prefix = r.out.size();
	r.render(d.root);
	d.objects = std::move(walk.objects);
	applyMarks(d.objects, r.marks);
	d.truncated = walk.truncated;
	named.pruneDoc(d.id, r.namedIds);
	info["objects"] = r.nodes;
	info["documentObjects"] = d.objects.size();
	info["targets"] = Json::array({d.root});
	walkInfo(info, walk);
	info["reused"] = 0;
	if (!root || r.out.size() == prefix) co_return std::nullopt;
	co_return std::move(r.out);
}

Task<optional<Words>> Engine::partial(Doc& d, App& app, const Paths& invalid, Json& info) {
	auto [roots, dirty] = targets(d.objects, invalid);
	if (roots.empty()) co_return std::nullopt;
	auto client = app.client;
	Walk walk(*client, d.cancel.get(), Outer{d.objects, std::move(dirty), d.reuse});
	walk.chromium = app.chromium();
	for (auto& root : roots)
		walk.start(root);
	co_await walk;
	check(d.cancel.get());
	if (client->transport == Transport::PeerToPeer && client->lost()) {
		auto why = "its peer-to-peer connection was lost during an update: " + *client->lost();
		co_await fallback(d, app, client, why);
		throw RetryUpdate{};
	}
	Paths gone(walk.gone.begin(), walk.gone.end());
	std::erase_if(roots, [&](auto& root) { return gone.contains(root); });
	for (auto& path : gone)
		walk.objects.erase(path);
	auto removed = merge(d.objects, walk.objects, roots, walk.reused);
	optional<Words> stream;
	if (std::any_of(roots.begin(), roots.end(), [&](auto& root) { return parentCycle(d.objects, root); })) {
		named.detachDocPaths(d.id, removed, {});
		d.requestResync();
	} else {
		Renderer r(d.objects, d.handle, d.root, false, walk.reused, d.id);
		for (auto& t : roots)
			r.replace(t);
		applyMarks(d.objects, r.marks);
		named.detachDocPaths(d.id, removed, r.namedIds);
		if (!r.out.empty()) stream = std::move(r.out);
	}
	for (auto& path : gone)
		if (auto* o = lookup(d.objects, path); o && o->parent) invalidate(d.bus, *o->parent, "gone");
	info["objects"] = roots.size();
	if (roots.size() > 16) roots.resize(16);
	info["targets"] = roots;
	walkInfo(info, walk);
	info["reused"] = walk.reused.size();
	co_return stream;
}

Running Engine::update(Ptr<Doc> d, Ptr<App> app) {
	CountTask active(tasks);
	d->updating = true;
	try {
		co_await updateDoc(*d, *app);
	} catch (const Aborted&) {
	} catch (...) {
		d->requestResync();
	}
	d->updating = false;
	if (d->aborted()) co_return;
	replay(*d);
	if (app->chromium()) d->schedule(STEADY);
}

Task<bool> Engine::updateDoc(Doc& d, App& app) {
	auto start = Clock::now();
	d.since.reset();
	d.changes = 0;
	bool resync = std::exchange(d.resync, false);
	bool load = std::exchange(d.loadComplete, false);
	bool urlCheck = std::exchange(d.urlCheck, false);
	auto invalid = std::exchange(d.invalid, {});
	auto signals = std::exchange(d.why, {});
	Strings events;
	optional<Words> stream;
	auto info = Json::object();
	bool full = resync || (load && d.objects.size() <= FIRST_PART_OBJECTS);
	try {
		if (full) {
			stream = co_await rewalk(d, app, info);
			if (resync) events.push_back("resync");
			if (load) events.push_back("loadComplete");
		} else {
			if (load) {
				events.push_back("loadComplete");
				for (auto& t : trailingSpine(d.objects, d.root))
					invalid.insert(t);
			}
			stream = co_await partial(d, app, invalid, info);
		}
		if (urlCheck || stream) {
			auto client = app.client;
			auto reply = co_await ask(*client, d.cancel.get(), d.root, DOCUMENT, "GetAttributes");
			auto url = docUrl(reply);
			if (!url.empty() && url != d.url) {
				auto old = std::exchange(d.url, url);
				events.push_back("urlChanged");
				if (!full && routeChanged(old, url) && d.objects.size() <= FIRST_PART_OBJECTS) {
					try {
						stream = co_await rewalk(d, app, info);
					} catch (const RetryUpdate&) {
						d.url = old;
						d.checkUrl();
						for (auto& signal : signals)
							d.reason(signal);
						co_return false;
					}
				} else if (app.chromium() && routeChanged(old, url))
					d.trigger();
			}
		}
	} catch (const RetryUpdate&) {
		d.resync |= resync;
		d.loadComplete |= load;
		d.invalid.insert(invalid.begin(), invalid.end());
		d.urlCheck |= urlCheck;
		for (auto& signal : signals)
			d.reason(signal);
		if (!d.since) d.since = Clock::now();
		co_return false;
	}
	info["seconds"] = elapsed(start);
	info["signals"] = signals;
	if ((stream || !events.empty()) && !d.aborted()) {
		app.takeNote(info);
		emit(d.bus, d.root, events, std::move(stream), std::move(info));
	}
	co_return true;
}

} // namespace vbuf
