#include "engine.hpp"

namespace vbuf {
namespace {
constexpr size_t MAX_RECONCILE = 15000;
constexpr size_t MAX_ADD_RUNS = 16;
constexpr size_t MAX_PARENT_HOPS = 16;

// Chromium sometimes changes the accessibility tree without sending the
// corresponding structural event. Compare canonical DFS order periodically.
// Remember the last mismatch so an unchanged tree cannot cause an update loop.
std::pair<size_t, uint64_t> fingerprint(const Strings& paths) {
	uint64_t hash = 0xcbf29ce484222325ULL;
	for (auto& path : paths) {
		for (unsigned char c : path)
			hash = (hash ^ c) * 0x100000001b3ULL;
		hash = (hash ^ 0xff) * 0x100000001b3ULL;
	}
	return {paths.size(), hash};
}

Strings dfsOrder(const Objects& objects, const string& root) {
	Strings out;
	out.reserve(objects.size());
	Paths seen;
	Strings stack{root};
	while (!stack.empty()) {
		auto path = std::move(stack.back());
		stack.pop_back();
		if (!seen.insert(path).second) continue;
		if (auto* o = lookup(objects, path))
			stack.insert(stack.end(), o->children.rbegin(), o->children.rend());
		if (path != root) out.push_back(std::move(path));
	}
	return out;
}

const string* parent(const Objects& objects, const string& path) {
	auto* o = lookup(objects, path);
	return o && o->parent ? &*o->parent : nullptr;
}
} // namespace

string lca(const Objects& objects, const optional<string>& a, const optional<string>& b, const string& root) {
	if (!a || !b) return a ? *a : b.value_or(root);
	Paths ancestors, seen;
	for (auto* p = &*a; p; p = parent(objects, *p))
		if (!ancestors.insert(*p).second || *p == root) break;
	for (auto* p = &*b; p; p = parent(objects, *p)) {
		if (ancestors.contains(*p)) return *p;
		if (!seen.insert(*p).second || *p == root) break;
	}
	return root;
}

Plan planReconcile(const Objects& objects, const string& root, const Strings& live) {
	Paths set(live.begin(), live.end());
	set.insert(root);
	Plan plan;
	for (auto& [path, o] : objects) {
		if (set.contains(path)) continue;
		Paths seen;
		auto* survivor = &root;
		for (auto* p = parent(objects, path); p && seen.insert(*p).second; p = parent(objects, *p)) {
			if (set.contains(*p)) {
				survivor = p;
				break;
			}
		}
		plan.invalid.insert(*survivor);
	}
	for (size_t i = 0; i < live.size();) {
		if (objects.contains(live[i])) {
			++i;
			continue;
		}
		auto start = i;
		while (i < live.size() && !objects.contains(live[i]))
			++i;
		Plan::Run run{start, i - 1, {}, {}};
		if (start) run.prev = live[start - 1];
		if (i < live.size()) run.next = live[i];
		plan.runs.push_back(std::move(run));
	}
	if (plan.empty()) {
		auto cached = dfsOrder(objects, root);
		if (cached.size() != live.size())
			plan.invalid.insert(root);
		else {
			auto [expected, actual] = std::mismatch(cached.begin(), cached.end(), live.begin());
			if (expected != cached.end()) plan.reorder.emplace(*expected, *actual);
		}
	}
	return plan;
}

namespace {
Task<optional<string>> ancestor(
	const Doc& d, const Client& client, const string& start, const string* stop, const Paths& live) {
	string current = start;
	Paths seen;
	for (size_t i = 0; i < MAX_PARENT_HOPS && seen.insert(current).second; ++i) {
		auto p = co_await parentOf(client, d.cancel.get(), current);
		if (!p || (stop && *p == *stop) || *p == d.root || (live.contains(*p) && d.objects.contains(*p)))
			co_return p;
		current = std::move(*p);
	}
	co_return std::nullopt;
}
} // namespace

Running Engine::reconcile(Ptr<Doc> d, Ptr<App> app) {
	CountTask active(tasks);
	d->reconcileDue.reset();
	if (!app->chromium() || d->unsupported || d->truncated) co_return;
	d->reconciling = true;
	size_t next = d->stage + 1;
	try {
		next = co_await reconcileDoc(*d, *app);
	} catch (const Aborted&) {
	} catch (const std::exception&) {
	}
	d->reconciling = false;
	if (d->aborted() || d->unsupported || d->truncated)
		d->reconcileDue.reset();
	else
		d->schedule(next);
}

Task<size_t> Engine::reconcileDoc(Doc& d, App& app) {
	if (d.objects.size() > MAX_RECONCILE) co_return STEADY;
	auto stage = d.stage;
	auto client = app.client;
	auto reply = co_await ask(
		*client, d.cancel.get(), d.root, mirror::IFACE_COLLECTION, "GetMatches", matches(MAX_RECONCILE + 1));
	if (!reply) {
		if (reply.isUnknownMethod())
			d.unsupported = true;
		else if (client->transport == Transport::PeerToPeer && client->lost()) {
			auto why = "its peer-to-peer connection was lost during reconcile: " + *client->lost();
			co_await fallback(d, app, client, why);
			co_return stage;
		}
		co_return stage + 1;
	}
	Strings live;
	Paths set{d.root};
	for (auto& r : mirror::decode::children(reply.body.get())) {
		if (r.bus == d.bus && !r.isNull() && set.insert(r.path).second) live.push_back(std::move(r.path));
	}
	if (live.size() > MAX_RECONCILE) co_return STEADY;
	auto fp = fingerprint(live);
	auto plan = planReconcile(d.objects, d.root, live);
	if (plan.empty()) {
		d.fingerprint.reset();
		co_return stage + 1;
	}
	if (fp == d.fingerprint) co_return STEADY;
	auto& invalid = plan.invalid;
	bool resync = plan.runs.size() > MAX_ADD_RUNS;
	if (!resync) {
		for (auto& run : plan.runs) {
			auto& first = live[run.start];
			auto a = co_await ancestor(d, *client, first, nullptr, set);
			auto b = a;
			if (run.end > run.start) {
				b = co_await ancestor(d, *client, live[run.end], &first, set);
				if (b == first) b = a;
			}
			// Include both ends to dirty the entire chain between them.
			if (a) invalid.insert(*a);
			if (b) invalid.insert(*b);
			if (!a || !b) {
				if (run.prev) invalid.insert(*run.prev);
				invalid.insert(lca(d.objects, run.prev, run.next, d.root));
			}
		}
		if (invalid.empty() && plan.reorder) {
			auto& [expected, actual] = *plan.reorder;
			if (auto* p = parent(d.objects, expected)) invalid.insert(*p);
			if (auto* p = parent(d.objects, actual)) invalid.insert(*p);
			auto p = co_await parentOf(*client, d.cancel.get(), actual);
			if (p && d.objects.contains(*p)) invalid.insert(*p);
			resync = invalid.empty();
		}
	}
	if (resync) {
		d.resync = true;
		d.reason("reconcile");
		if (!d.since) d.since = Clock::now();
	} else {
		for (auto& t : invalid)
			invalidate(d.bus, t, "reconcile");
	}
	d.fingerprint = fp;
	d.urlCheck = true;
	co_return 1;
}

} // namespace vbuf
