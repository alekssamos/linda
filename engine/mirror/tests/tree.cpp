#include "check.hpp"
#include "../maintain.hpp"

#include <algorithm>
#include <limits>
#include <thread>

namespace checks {
using enum Operation;
using namespace fetch;
namespace {
using Strings = std::vector<std::string>;
decode::ObjRef ref(const char* path) {
	return {APP, path};
}
decode::CacheItem item(const char* path, const char* parent, int32_t index = 0, int32_t count = 0) {
	return {
		ref(path), ref(ROOT_PATH), ref(parent), index, count, 0, std::string("name of ") + path, 73, "", {}};
}
decode::Event event(std::string member, std::string minor, std::string path, decode::AnyData any = {},
	int32_t first = 0, int32_t second = 0) {
	return {
		APP, std::move(path), "Object", std::move(member), std::move(minor), first, second, std::move(any)};
}
decode::Event add(const char* parent, const char* child, int32_t index = 0) {
	return event("ChildrenChanged", "add:system", parent, ref(child), index);
}
decode::Event remove(const char* parent, const char* child) {
	return event("ChildrenChanged", "remove:system", parent, ref(child));
}
decode::Event named(const char* path, const char* name) {
	return event("PropertyChange", "accessible-name", path, std::string(name));
}
Node node(std::optional<std::string> parent, Strings children = {}) {
	Node n;
	n.parent = std::move(parent);
	n.children = std::move(children);
	n.role = 1;
	n.name = "";
	n.states = States{};
	n.text = "";
	return n;
}
Tree sample() {
	Tree tree(APP, ROOT_PATH);
	tree.nodes[ROOT_PATH] = node({}, {"/doc"});
	tree.nodes["/doc"] = node(ROOT_PATH, {"/a", "/b"});
	tree.nodes["/a"] = node("/doc", {"/a1"});
	tree.nodes["/a1"] = node("/a");
	tree.nodes["/b"] = node("/doc");
	tree.renumberAll();
	return tree;
}
WalkResult walked(const char* root, Strings children = {}) {
	Tree tree(APP, root);
	tree.nodes[root] = node({}, children);
	for (const auto& child : children)
		tree.nodes[child] = node(root);
	tree.renumberAll();
	return {std::move(tree), WalkFields::all()};
}

void consistent(const Mirror& m) {
	CHECK(m.tree.reachable().size() == m.tree.nodes.size());
	for (const auto& [path, n] : m.tree.nodes) {
		CHECK(Paths(n.children.begin(), n.children.end()).size() == n.children.size());
		for (size_t i = 0; i < n.children.size(); ++i) {
			auto& child = m.tree.nodes.at(n.children[i]);
			CHECK(child.parent == path && child.indexInParent == static_cast<int32_t>(i));
		}
	}
}

void trees() {
	auto t = Tree::fromItems(APP, {item(ROOT_PATH, NULL_PATH), item("/a", ROOT_PATH), item("/t", "/a", -1),
									  item("/c", "/a", 1), item("/b", "/a", 0), item("/orphan", "/gone")});
	CHECK(!t.nodes.at(ROOT_PATH).parent && t.nodes.at("/a").children == Strings{"/b", "/c", "/t"});
	CHECK(t.ancestors("/c") == Strings{"/a", ROOT_PATH});
	auto original = t;
	CHECK(t.pruneUnreachable() == 1 && !t.get("/orphan"));
	CHECK(diff(original, original, Compared::item()).total() == diff(t, t, Compared::item()).total());
	t.renumberAll();
	auto other = t;
	other.nodes.at("/b").parent = "/elsewhere";
	other.nodes.at("/c").indexInParent = 0;
	auto d = diff(t, other, Compared::item());
	CHECK(d.parentWrong == 1 && d.samples["parent_wrong"] == Strings{"/b"});
	CHECK(d.samples["index_wrong"] == Strings{"/c"});
	other = t;
	other.nodes.erase("/b");
	other.nodes["/d"] = node("/a");
	other.nodes["/a"].children = {"/d", "/c", "/t"};
	other.nodes["/a"].name = "different";
	other.nodes["/a"].states = States{1 << 12, 0};
	d = diff(t, other, Compared::item());
	CHECK(!t.sameObjects(other).equal && t.sameObjects(t).equal);
	CHECK(d.missing == 1 && d.extra == 1 && d.nameWrong == 1 && d.statesWrong == 1 && d.childOrderWrong == 1);
	CHECK(d.stateBitsWrong["focused"] == 1 && d.absent.empty() && d.textWrong == 0);
	for (auto& [path, n] : t.nodes)
		n.attributes = Attributes{};
	other = t;
	other.nodes["/b"].text = "new";
	other.nodes["/a"].attributes.reset();
	other.nodes["/a"].name.reset();
	d = diff(t, other, Compared::all());
	CHECK(d.absent["text"] == 1 && d.absent["attributes"] == 1 && d.absent["name"] == 1);
	CHECK(d.total() == diff(t, t, Compared::all()).total() + 3);

	auto stale = t;
	stale.nodes["/b"].children = {"/c"};
	CHECK(stale.subtree("/b") == Paths{"/b"});
	CHECK(stale.removeSubtree("/b") == Strings{"/b"} && stale.nodes.at("/c").parent == "/a");
	CHECK(stale.nodes.at("/c").indexInParent == 0 && stale.nodes.at("/t").indexInParent == 1);
	t.nodes["/a"].parent = "/b";
	t.nodes["/b"].children = {"/a"};
	CHECK(t.ancestors("/b") == Strings{"/a"} && t.ancestors("/gone").empty());
	CHECK(t.subtree("/b").size() == 4 && t.removeSubtree("/b").size() == 4);
	std::vector<decode::TreeEntry> entries;
	for (auto [path, parent] : {std::pair{ROOT_PATH, NULL_PATH}, std::pair{"/a", ROOT_PATH},
			 std::pair{"/a1", "/a"}, std::pair{"/b", ROOT_PATH}}) {
		decode::TreeEntry entry;
		entry.object = ref(path);
		entry.parent = ref(parent);
		entries.push_back(entry);
	}
	t = Tree::fromTreeEntries(APP, ROOT_PATH, entries);
	CHECK(t.reachable().size() == 4 && t.nodes["/b"].indexInParent == 1);
	auto part = Tree::fromTreeEntries(APP, "/a", entries);
	CHECK(!part.nodes["/a"].parent && part.nodes["/a1"].parent == "/a");
}

void events() {
	Mirror m(sample());
	CHECK(m.applyEvent(remove("/doc", "/a")).empty());
	CHECK(m.stats.objectsDroppedWithSubtrees == 2 && !m.tree.get("/a1"));
	CHECK(m.tree.nodes["/b"].indexInParent == 0);
	m.applyAddAccessible(item("/new", "/doc"));
	CHECK(m.poolLen() == 1 && !m.tree.get("/new"));
	CHECK(m.applyEvent(add("/doc", "/new")) == Repairs{{FetchSubtree, "/new"}});
	CHECK(m.tree.nodes["/new"].name == "name of /new" && m.tree.nodes["/new"].childrenUnknown);
	CHECK(m.tree.nodes["/doc"].childCount == 2);
	CHECK(m.applyEvent(add("/doc", "/bad", -1)) == Repairs{{RefetchChildren, "/doc"}});
	CHECK(m.applyEvent(add("/doc", "/bad", 10)) == Repairs{{RefetchChildren, "/doc"}});
	CHECK(m.applyEvent(add("/doc", "/new")).empty());
	CHECK(m.applyEvent(add("/b", "/new")) == Repairs{{RefetchChildren, "/b"}});
	CHECK(m.stats.childrenAddAlreadyPresent == 2);
	m.applyEvent(named("/new", "fresh"));
	CHECK(!m.pooled("/new") && m.tree.nodes["/new"].name == "fresh");
	CHECK(m.applyEvent(add("/b", "/x")) == Repairs{{FetchSubtree, "/x"}});
	m.admitSubtree(walked("/x", {"/x1"}));
	CHECK(m.tree.nodes["/x"].parent == "/b" && !m.tree.nodes["/x"].childrenUnknown);
	auto load = event("LoadComplete", "", "/doc");
	load.eventClass = "Document";
	CHECK(m.applyEvent(load) == Repairs{{FetchSubtree, "/doc"}});
	CHECK(m.applyEvent(named("/unknown", "x")) == Repairs{{Locate, "/unknown"}});
	m.applyEvent(event("StateChanged", "focused", "/b", {}, 1));
	CHECK(m.tree.nodes["/b"].states == States{1 << 12, 0});
	m.applyEvent(event("StateChanged", "focused", "/b"));
	CHECK(m.tree.nodes["/b"].states == States{});
	CHECK(m.applyEvent(event("PropertyChange", "accessible-role", "/b", int64_t{88})) ==
		  Repairs{{RefetchAttributes, "/b"}});
	CHECK(m.tree.nodes["/b"].role == 88);
	m.applyEvent(event("StateChanged", "defunct", "/x", {}, 1));
	CHECK(!m.tree.get("/x1"));
	consistent(m);
	NaiveMirror baseline{sample()};
	baseline.applyAddAccessible(item("/new", "/doc"));
	CHECK(baseline.tree.nodes["/doc"].children == Strings{"/new", "/a", "/b"});
	baseline.applyRemoveAccessible(ref("/a"));
	CHECK(!baseline.tree.get("/a1"));
}

void textChanges() {
	std::string text = "a😀b";
	CHECK(!patchText(text, "insert", 2, 1, "x") && !patchText(text, "delete", 1, 1, ""));
	CHECK(patchText(text, "insert", 3, 2, "XY") && text == "a😀XYb");
	CHECK(patchText(text, "delete", 1, 2, "😀") && text == "aXYb");
	CHECK(!patchText(text, "delete", 0, 2, "zz") && !patchText(text, "insert", 9, 1, "q"));
	CHECK(!patchText(text, "delete", -1, 3, "") && !patchText(text, "delete", 1, INT32_MAX, "") &&
		  text == "aXYb");
	Mirror m(sample());
	m.setText("/b", "Hello");
	auto insert = event("TextChanged", "insert", "/b", std::string(" world"), 5, 6);
	CHECK(m.applyEvent(insert).empty() && m.tree.nodes["/b"].text == "Hello world");
	CHECK(m.applyEvent(event("TextChanged", "delete", "/b", std::string("wrong"), 0, 5)) ==
		  Repairs{{RefetchText, "/b"}});
	m.startBatch();
	CHECK(m.applyEvent(insert) == Repairs{{RefetchText, "/b"}} && m.tree.nodes["/b"].text == "Hello world");
	m.startBatch();
	CHECK(m.applyEvent(insert).empty());
}

void reconcile() {
	Mirror m(sample());
	m.applyAddAccessible(item("/c", "/doc"));
	auto result = m.reconcileChildren("/doc", {ref("/c"), ref("/b"), ref("/a1"), ref("/b")});
	CHECK(result == Repairs{{FetchSubtree, "/c"}});
	CHECK(!m.tree.get("/a") && m.tree.nodes["/a1"].parent == "/doc");
	CHECK(m.stats.reconcileMoved == 1 && m.stats.objectsDroppedWithSubtrees == 1);
	consistent(m);
	m = Mirror(sample());
	CHECK(m.reconcileChildren("/b", {ref("/b")}).empty() && m.stats.cyclesRefused == 1);
	CHECK(m.tree.nodes["/b"].childrenUnknown);
	CHECK(m.reconcileChildren("/b", {ref("/doc")}) == Repairs{{RefetchChildren, ROOT_PATH}});
	CHECK(m.dueRetries() == Repairs{{RefetchChildren, "/b"}} && m.dueRetries().empty());
	CHECK(m.admitSubtree(walked("/b", {"/doc"})) == Repairs{{RefetchChildren, ROOT_PATH}});
	CHECK(m.tree.nodes["/doc"].parent == ROOT_PATH && m.tree.nodes["/b"].childrenUnknown);
	m.applyEvent(add("/b", "/x"));
	consistent(m);

	m = Mirror(sample());
	CHECK(m.reconcileChildren("/a1", {ref("/a")}) == Repairs{{RefetchChildren, "/doc"}});
	CHECK(m.reconcileChildren("/doc", {ref("/a1"), ref("/b")}).empty());
	CHECK(m.dueRetries() == Repairs{{RefetchChildren, "/a1"}});
	CHECK(m.reconcileChildren("/a1", {ref("/a")}) == Repairs{{FetchSubtree, "/a"}});
	consistent(m);
	m = Mirror(sample());
	m.tree.nodes["/a"].children.push_back("/a2");
	m.tree.nodes["/a2"] = node("/a");
	m.setAttributes("/a2", {{"posinset", "2"}});
	CHECK(m.reconcileChildren("/b", {ref("/a1")}) == Repairs{{RefetchAttributes, "/a2"}});
	m.tree.nodes["/doc"].role = ROLE_TABLE;
	m.setAttributes("/a1", {{"table-cell-index", "1"}});
	m.setAttributes("/doc", {{"child-item-count", "2"}});
	auto repairs = m.reconcileChildren("/doc", {ref("/row"), ref("/a"), ref("/b")});
	CHECK(std::ranges::find(repairs, Repair{RefetchAttributes, "/doc"}) != repairs.end());
	CHECK(std::ranges::find(repairs, Repair{RefetchAttributes, "/a1"}) != repairs.end());
	CHECK(std::ranges::find(repairs, Repair{FetchSubtree, "/row"}) != repairs.end());
	consistent(m);
}

void movement() {
	Mirror m(sample());
	m.admitSubtree(walked("/b", {"/a1"}));
	CHECK(m.tree.nodes["/a"].children.empty() && m.stats.subtreeMoved == 1);
	CHECK(m.applyEvent(remove("/a", "/a1")).empty() && m.stats.childrenRemoveAfterMove == 1);
	CHECK(m.applyEvent(add("/b", "/a1")).empty() && m.tree.nodes["/a1"].parent == "/b");
	m.tree.nodes["/a"].children.push_back("/a1");
	m.applyEvent(remove("/a", "/a1"));
	CHECK(m.tree.nodes["/a"].children.empty() && m.tree.get("/a1"));
	consistent(m);

	m = Mirror(sample());
	m.tree.nodes["/b"].children.push_back("/a1");
	m.admitSubtree(walked("/b"));
	CHECK(m.tree.nodes["/a1"].parent == "/a" && m.tree.nodes["/b"].children.empty());
	m.admitSubtree(walked("/doc", {"/a", "/b"}));
	CHECK(!m.tree.get("/a1") && m.stats.objectsDroppedWithSubtrees == 1);
	consistent(m);

	m = Mirror(sample());
	m.tree.nodes["/a"].childrenUnknown = true;
	m.tree.nodes["/a"].childCount = 3;
	auto walk = walked("/doc", {"/a", "/b"});
	walk.tree.nodes["/b"].children = {"/a1"};
	walk.tree.nodes["/a1"] = node("/b");
	walk.failed["/a"][Field::Children].kind = FailureKind::Timeout;
	m.admitSubtree(std::move(walk));
	CHECK(m.tree.nodes["/a"].children.empty() && m.tree.nodes["/a"].childCount == 2);
	m.applyEvent(add("/a", "/n"));
	CHECK(m.tree.nodes["/a"].childCount == 3);
	m.applyEvent(remove("/a", "/n"));
	CHECK(m.tree.nodes["/a"].childCount == 2 && m.tree.nodes["/a"].childrenUnknown);
	consistent(m);
}

void retries() {
	Mirror m(sample());
	m.setAttributes("/b", {{"tag", "p"}});
	auto walk = walked("/b");
	walk.failed["/b"][Field::Attributes].kind = FailureKind::Timeout;
	m.admitSubtree(std::move(walk));
	CHECK(
		m.stats.fieldsKeptAfterFailedCall == 1 && m.tree.nodes["/b"].attributes == Attributes{{"tag", "p"}});
	CHECK(m.dueRetries() == Repairs{{RefetchAttributes, "/b"}});
	m.limits.maxTries = 2;
	m.limits.maxRetriesPerBatch = 1;
	for (int i = 0; i < 3; ++i)
		m.retryLater({RefetchText, "/b"});
	m.retryLater({RefetchText, "/a1"});
	m.retryLater({Locate, "/a"});
	m.retryLater({RefetchText, "/gone"});
	CHECK(m.retriesPending() == 2 && m.stats.retriesGivenUp == 1);
	CHECK(m.dueRetries().size() == 1 && m.dueRetries().size() == 1 && m.dueRetries().empty());
	CHECK(m.applyEvent(event("PropertyChange", "accessible-parent", "/b")).empty());
	CHECK(m.applyEvent(named("/b", "new")) == Repairs{{RefetchText, "/b"}, {RefetchAttributes, "/b"}});
	CHECK(m.stats.retriesRevived == 1);
	m.retryLater({RefetchText, "/b"});
	m.setText("/b", "x");
	m.retryLater({RefetchText, "/a1"});
	m.retryLater({FetchSubtree, "/b"});
	m.forget("/a");
	CHECK(m.dueRetries() == Repairs{{FetchSubtree, "/b"}});
	for (int i = 0; i < 3; ++i)
		m.retryLater({FetchSubtree, "/b"});
	m.admitSubtree(walked("/b"));
	CHECK(m.applyEvent(named("/b", "x")) == Repairs{{RefetchAttributes, "/b"}});
	CHECK(!m.retriesPending());
}

void limits() {
	Mirror m(sample());
	m.limits.maxSignalKinds = 4;
	auto foreign = named("/b", "other");
	foreign.sender = ":1.9";
	CHECK(m.applyEvent(foreign).empty() && m.stats.signals.empty());
	for (int i = 0; i < 20; ++i)
		m.applyEvent(event("Unknown", std::to_string(i), "/b"));
	CHECK(m.stats.signals.size() == 5 && m.stats.signals["other"] == 16);
	m.applyRemoveAccessible({":1.9", "/a"});
	CHECK(m.tree.get("/a1") && m.stats.removeHintsForUnknownObjects == 1);

	m.limits.maxPooled = 2;
	m.limits.poolBatches = 2;
	for (auto p : {"/p", "/q", "/r"})
		m.applyAddAccessible(item(p, "/a"));
	CHECK(m.poolLen() == 2 && m.stats.addAccessiblePoolFull == 1);
	m.startBatch();
	m.startBatch();
	CHECK(m.poolLen() == 2);
	m.startBatch();
	CHECK(!m.poolLen() && m.stats.pooledItemsDropped == 2);
	m.applyAddAccessible(item("/b", "/doc"));
	CHECK(m.tree.nodes["/b"].role == 73 && !m.pooled("/b") && m.stats.addAccessibleUpdatedExisting == 1);
	m.applyAddAccessible(item("/q", "/a"));
	m.applyEvent(event("PropertyChange", "accessible-parent", "/q"));
	CHECK(m.pooled("/q"));
	CHECK(m.applyEvent(named("/q", "new")) == Repairs{{Locate, "/q"}} && !m.pooled("/q"));
	m.applyAddAccessible(item("/gone", "/b"));
	m.applyEvent(remove("/b", "/gone"));
	CHECK(!m.poolLen());
	m.applyAddAccessible(item("/x", "/b"));
	m.applyEvent(add("/b", "/x"));
	CHECK(m.pooled("/x"));
	m.startBatch();
	CHECK(!m.pooled("/x"));
	m.forget("/x");

	m.limits.maxObjects = 6;
	m.applyEvent(add("/b", "/x"));
	CHECK(m.isFull() && m.applyEvent(add("/b", "/y")).empty() && m.tree.nodes["/b"].childrenUnknown);
	CHECK(m.reconcileChildren("/a", {ref("/a1"), ref("/z")}).empty());
	CHECK(m.tree.nodes["/a"].childrenUnknown && m.tree.nodes["/a"].childCount == 2);
	m.reconcileChildren("/a", {ref("/a1")});
	CHECK(!m.tree.nodes["/a"].childrenUnknown);
	m.admitSubtree(walked("/x", {"/x1"}));
	CHECK(m.stats.objectsRefusedMirrorFull == 3 && !m.tree.get("/x1"));
	consistent(m);
	m = Mirror(sample());
	auto walk = walked("/b", {"/x"});
	walk.tree.nodes["/x"].childCount = 4;
	walk.failed["/x"][Field::Children].kind = FailureKind::OverLimit;
	m.admitSubtree(std::move(walk));
	CHECK(m.tree.nodes["/x"].childrenUnknown && m.tree.nodes["/x"].childCount == 4);
	m.admitSubtree(walked("/x", {"/x1"}));
	CHECK(!m.tree.nodes["/x"].childrenUnknown && m.tree.nodes["/x"].childCount == 1);
	consistent(m);
}

GVariant* children(Strings paths) {
	GVariantBuilder values;
	g_variant_builder_init(&values, G_VARIANT_TYPE("a(so)"));
	for (const auto& path : paths)
		g_variant_builder_add(&values, "(so)", APP, path.c_str());
	return g_variant_new("(a(so))", &values);
}

void runWalks() {
	using Clock = std::chrono::steady_clock;
	const WalkLimits limits{100000, 60s};
	Mirror m(sample());
	Fake partial(
		[](auto* conn, auto* call) {
			std::string_view path = g_dbus_message_get_path(call);
			std::string_view method = g_dbus_message_get_member(call);
			if (method == "GetChildren") {
				if (path == "/a") return;
				respond(conn, call, children(path == "/doc" ? Strings{"/a", "/b"} : Strings{}));
			} else if (method == "GetRole")
				respond(conn, call, g_variant_new("(u)", 42u));
			else if (method == "GetState")
				respond(conn, call, g_variant_new("(au)", nullptr));
			else if (method == "Get")
				respond(conn, call, g_variant_new("(v)", g_variant_new_string("fresh")));
			else if (method == "GetInterfaces")
				respond(conn, call, g_variant_new("(as)", nullptr));
			else if (method == "GetAttributes") {
				if (path == "/a")
					respond(conn, call, g_variant_new("(u)", 7u));
				else if (path == "/b")
					reject(conn, call, "org.freedesktop.DBus.Error.Failed");
				else
					respond(conn, call, g_variant_new("(a{ss})", nullptr));
			}
		},
		200ms);
	m.tree.nodes["/a"].childCount = 1;
	auto result = walk(partial.client, "/doc", 16, WalkFields::item(), {}, limits);
	CHECK(result.failure("/a", Field::Children)->kind == FailureKind::Timeout);
	CHECK(!result.failure("/b", Field::Children) && result.errors["GetChildren"] == 1);
	m.admitSubtree(std::move(result));
	CHECK(m.tree.nodes["/a"].children == Strings{"/a1"} && m.tree.nodes["/a"].name == "fresh");
	CHECK(m.tree.nodes["/a"].childCount == 1 && !m.tree.nodes["/a"].childrenUnknown);
	consistent(m);
	CHECK(m.dueRetries() == Repairs{{FetchSubtree, "/a"}});
	auto extra = supplement(partial.client, m.tree, 16, WalkFields::all());
	CHECK(extra.errors["GetAttributes"] == 2 && extra.failures.size() == 2);
	auto* issue = extra.failure("/a", Field::Attributes);
	CHECK(issue->kind == FailureKind::Undecodable && issue->expected == "a{ss}" && issue->received == "u");
	CHECK(extra.failure("/b", Field::Attributes)->kind == FailureKind::ErrorReply);
	CHECK(m.tree.nodes["/doc"].attributes == Attributes{});

	m.startBatch();
	m.applyAddAccessible(item("/x", "/b"));
	m.applyEvent(add("/b", "/x"));
	m.applyEvent(named("/x", "fresh"));
	m.admitSubtree(walk(
		partial.client, "/x", 16, WalkFields::all(), [&](const auto& p) { return m.pooled(p); }, limits));
	CHECK(m.tree.nodes["/x"].name == "fresh" && !m.tree.nodes["/x"].childrenUnknown);

	Fake silent([](auto*, auto*) {}, 30s);
	auto before = m.tree;
	auto start = Clock::now();
	auto unanswered = walk(silent.client, "/doc", 16, WalkFields::all(), {}, {1000, 150ms});
	CHECK(Clock::now() - start < 3s && unanswered.truncated);
	CHECK(unanswered.failure("/doc", Field::Children)->kind == FailureKind::NotMade);
	m.admitSubtree(std::move(unanswered));
	CHECK(m.tree.nodes == before.nodes);
	CHECK(m.dueRetries() == Repairs{{FetchSubtree, "/doc"}});
	silent.client.method = 100ms;
	m.admitSubtree(walk(silent.client, "/doc", 16, WalkFields::all(), {}, limits));
	CHECK(m.tree.nodes == before.nodes);

	Fake gone([](auto* conn, auto* call) {
		bool removed = std::string_view(g_dbus_message_get_member(call)) == "GetChildren";
		reject(conn, call,
			removed ? "org.freedesktop.DBus.Error.UnknownObject" : "org.freedesktop.DBus.Error.Failed");
	});
	auto missing = walk(gone.client, "/doc", 16, WalkFields::item(), {}, limits);
	CHECK(missing.failure("/doc", Field::Children)->isGone() &&
		  !missing.failure("/doc", Field::Role)->worthRetrying());
	Fake inventing(
		[next = 0](auto* conn, auto* call) mutable {
			next += 2;
			respond(conn, call, children({"/o" + std::to_string(next), "/o" + std::to_string(next + 1)}));
		},
		30s);
	auto capped = walk(inventing.client, "/doc", 16, WalkFields::structure(), {}, {500, 30s});
	CHECK(capped.truncated && capped.tree.nodes.size() <= 500 && !capped.failed.empty());
	CHECK(capped.failed.begin()->second.at(Field::Children).kind == FailureKind::OverLimit);
	start = Clock::now();
	auto endless = walk(inventing.client, "/doc", 16, WalkFields::structure(), {}, {SIZE_MAX, 150ms});
	CHECK(endless.truncated && Clock::now() - start < 3s);
	Fake cyclic([](auto* conn, auto* call) {
		if (std::string_view(g_dbus_message_get_member(call)) == "GetRole")
			respond(conn, call, g_variant_new("(u)", 50u));
		else
			respond(conn, call, children({"/frame", ROOT_PATH}));
	});
	CHECK(!app::findDocument(cyclic.client, "title"));
	Fake activating([remaining = 2](auto* conn, auto* call) mutable {
		if (remaining-- > 0)
			reject(conn, call, "org.freedesktop.DBus.Error.UnknownMethod");
		else
			respond(conn, call, g_variant_new("(a((so)(so)(so)iiassusau))", nullptr));
	});
	CHECK(app::getItemsOnceActive(activating.client, 3s).empty() && activating.client.counters().calls == 3);
}
} // namespace
void checkTrees() {
	trees();
	events();
	textChanges();
	reconcile();
	movement();
	retries();
	limits();
}
void checkWalks() {
	runWalks();
}
} // namespace checks
