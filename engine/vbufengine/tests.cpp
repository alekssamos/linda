#include "engine.hpp"
#include "vbuf.h"

#include <cassert>
#include <thread>

namespace vbuf {
namespace {
using namespace std::string_literals;
const Paths NONE;
const string ROOT = "/a/1";
uint32_t role(string_view name) {
	auto p = std::find(std::begin(ROLE_NAMES), std::end(ROLE_NAMES), name);
	assert(p != std::end(ROLE_NAMES));
	return p - std::begin(ROLE_NAMES);
}

Object object(string_view name, optional<string> parent, optional<string> text = {}, Strings children = {}) {
	Object o;
	o.parent = std::move(parent);
	o.role = role(name);
	o.states = {(1u << 30) | (1u << 8) | (1u << 24), 0};
	if (text) o.interfaces |= mirror::INTERFACE_TEXT_BIT;
	o.text = std::move(text);
	o.children = std::move(children);
	return o;
}
Objects page() {
	Objects o;
	o[ROOT] = object("document web", {}, "\uFFFC\uFFFC", {"/a/2", "/a/4"});
	o["/a/2"] = object("paragraph", ROOT, "Hi \uFFFC", {"/a/3"});
	o["/a/3"] = object("link", "/a/2", "there");
	o["/a/3"].name = "there";
	o["/a/4"] = object("table cell", ROOT, "");
	return o;
}
Words render(const Objects& o, const string& root = ROOT) {
	Renderer r(o, 7, root, false, NONE);
	r.render(root);
	assert(r.nodes == r.marks.size());
	return r.out;
}
bool contains(const Words& out, std::u16string_view text) {
	return out.find(text) != Words::npos;
}
void testNames() {
	assert(nameForUrl("file:///tmp/pages/second.html") == "second");
	assert(nameForUrl("https://example.com/") == "example.com");
	assert(nameForUrl("https://example.com/a/b/picture.png?x=1#top") == "picture x=1 top");
	assert(nameForUrl("mailto:someone@example.com") == "someone@example.com");
	assert(nameForUrl("data:image/png;base64,AAAA").empty());
	assert(nameForUrl("picture.png") == "picture");
	assert(nameForUrl("abcdefghijklmnopqrstuvwx😀😀😀😀😀😀😀") == "abcdefghijklmnopqrstuvwx😀😀😀😀😀😀…");
	assert(stripFiller("😀\uFEFFok\uFEFF!") == "😀ok\uFEFF!");
	assert(!idOf("/root") && !idOf("/a/"));
	assert(idOf("/a/2147483648") == INT32_MIN);
	assert(idOf("/a/4294967295") == -1);
	assert(idOf("/a/0") == 0);
	assert(isNamedPath("/org/a11y/webkit/uuid"));
	NamedPaths paths(3);
	auto a = paths.id("/a"), b = paths.id("/b"), c = paths.id("/c");
	assert(a == -2 && b == -3 && c == -4);
	assert(paths.id("/a") == a);
	auto d = paths.id("/d");
	assert(!paths.path(b) && paths.path(a) == "/a");
	assert(paths.id("/c", 1) == c && paths.id("/d", 1) == d);
	paths.cloneDoc(1, 2);
	paths.cloneDoc(1, 2);
	paths.pruneDoc(1, {c});
	paths.detachDocPaths(2, {"/c", "/d"}, {d});
	assert(paths.path(c) && paths.path(d));
	for (int i = 0; i < 10000; ++i) {
		paths.id("/fresh" + std::to_string(i));
		assert(paths.id("/c") == c);
	}
	assert(!paths.path(a) && paths.path(c) && paths.path(d));
	paths.pruneDoc(2);
	assert(paths.path(c) && !paths.path(d));
	paths.pruneDoc(1);
	assert(!paths.path(c));
	paths.clear();
	assert(paths.id("/a") < d);
}
void testRenderer() {
	auto o = page();
	auto s = render(o);
	assert(s.starts_with(u"C7,1,"));
	assert(s.find(u"T3:Hi 0;") < s.find(u"C7,3,"));
	assert(s.find(u"C7,3,") < s.find(u"T5:there0;"));
	assert(contains(s, u"C7,4,0,") && s.ends_with(u"T1: 0;EE"));
	for (auto& [key, obj] : o)
		obj.rendered = true;
	Paths keep{"/a/3"};
	Renderer replacement(o, 7, ROOT, false, keep);
	replacement.replace("/a/2");
	assert(replacement.out.starts_with(u"S7,2;C7,2,"));
	assert(contains(replacement.out, u"T3:Hi 0;R7,3;E") && !contains(replacement.out, u"there"));
	Renderer prefix(o, 7, ROOT, true, NONE);
	prefix.render(ROOT);
	assert(prefix.out.empty() && prefix.stopped);
	o.at(ROOT).done = BASE_BITS;
	o.at(ROOT).text = "pre\uFFFCpost";
	Renderer part(o, 7, ROOT, true, NONE);
	part.render(ROOT);
	assert(part.stopped && contains(part.out, u"T3:pre0;") && !contains(part.out, u"post"));
	o = page();
	o.at(ROOT).locale = "pl";
	o.at("/a/3").locale = "en";
	auto& p = o.at("/a/2");
	p.action = "click";
	p.hasDetails = true;
	p.errorTargets = {"/a/3"};
	s = render(o);
	assert(contains(s, u"T3:Hi 1;8:language2:pl") && contains(s, u"T5:there1;8:language2:en"));
	assert(s.ends_with(u"T1: 1;8:language2:plEE"));
	assert(contains(s, u"19:atspi::action_click1:1"));
	assert(contains(s, u"10:hasDetails4:true") && contains(s, u"12:errorMessage5:there"));
	o.at("/a/3").locale.reset();
	Renderer inherited(o, 7, ROOT, false, NONE);
	inherited.replace("/a/3");
	assert(contains(inherited.out, u"T5:there1;8:language2:pl"));

	States raw{(1u << ATSPI_EDITABLE) | (1u << ATSPI_VISIBLE) | (1u << ATSPI_ENABLED), 1u << (43 - 32)};
	assert(!(nvdaStates(raw, ROLE_EDITABLETEXT) & STATE_EDITABLE));
	assert(nvdaStates(raw, ROLE_LIST) & STATE_EDITABLE);
	raw = {(1u << 4) | (1u << ATSPI_VISIBLE) | (1u << ATSPI_ENABLED), 1u << (ATSPI_INDETERMINATE - 32)};
	auto states = nvdaStates(raw, ROLE_CHECKBOX);
	assert((states & STATE_HALFCHECKED) && !(states & STATE_CHECKED));
}

void testTableAndUnicode() {
	Objects o;
	string uuid = "/org/a11y/webkit/kitchen_sink_uuid", qt = "/a/2147483648";
	o[ROOT] = object("document web", {}, "\uFFFC\uFFFC\uFFFC\uFFFC", {qt, uuid, "/a/10", "/a/20"});
	o[ROOT].locale = "pl";
	o[qt] = object("paragraph", ROOT, "a\0b 😀\uFEFF\uFFFCzażółć"s, {"/a/2", "/a/3", "/a/4"});
	o[qt].attributes = {
		{"valuetext", "vt"}, {"level", "2"}, {"tag", "p"}, {"sort", "ascending"}, {"display", "block"}};
	o["/a/2"] = object("static", qt, "a");
	o["/a/3"] = object("link", qt, "go");
	o["/a/3"].name = "go";
	o["/a/4"] = object("static", qt, "z");
	o[uuid] = object("link", ROOT, "\uFFFC", {"/a/5"});
	o[uuid].linkUri = "https://example.com/docs/intro.html";
	o["/a/5"] = object("section", uuid, "");
	o["/a/5"].attributes = {{"display", "block"}};
	o["/a/10"] = object("table", ROOT, {}, {"/a/11", "/a/12"});
	o["/a/10"].table = {1, 2};
	o["/a/10"].attributes = {{"layout-guess", "true"}};
	o["/a/11"] = object("column header", "/a/10", "Col");
	o["/a/11"].cell = {0, 0, 1, 2};
	o["/a/11"].attributes = {{"colindex", "1"}};
	o["/a/12"] = object("table cell", "/a/10", "");
	o["/a/12"].cell = {0, 1, 1, 1};
	o["/a/12"].columnHeaders = {"/a/11"};
	o["/a/20"] = object("paragraph", ROOT, "\uFEFFsolo");
	Renderer r(o, -7, ROOT, false, NONE, 900001);
	r.render(ROOT);
	auto id = named.id(uuid, 900001);
	assert(r.namedIds.contains(id));
	auto& s = r.out;
	assert(s.starts_with(u"C-7,1,1,") && contains(s, u"C-7,-2147483648,1,"));
	assert(contains(s, u"5:level1:23:tag1:p7:display5:block4:sort9:ascending9:valuetext2:vt"));
	assert(contains(s, u"T5:ab 😀1;8:language2:pl") && contains(s, u"T6:zażółć1;8:language2:pl"));
	assert(contains(s, u"T5:\uFEFFsolo1;8:language2:pl"));
	assert(contains(s, u"5:value35:https://example.com/docs/intro.html"));
	assert(s.find(u"T5:intro1;8:language2:pl") < s.find(u"C-7,5,"));
	assert(contains(s, u"23:table-columnheadercells6:-7,11;"));
	assert(contains(s, u"33:table-columnnumber-presentational1:1") && contains(s, u"C-7,12,0,"));
	named.pruneDoc(900001);
	assert(!named.path(id));
}

void testChromium() {
	assert(pageLanguage("pl") == "pl" && pageLanguage("en-GB") == "en-GB");
	for (auto locale : {"", "C", "POSIX", "C.UTF-8", "pl_PL", "en@bar", "x", "X", "x-default", "X-test"})
		assert(pageLanguage(locale).empty());
	auto o = page();
	auto& p = o.at("/a/2");
	p.locale = "nl";
	p.text = "Grüße \uFFFC café!";
	p.children = {"/a/5", "/a/3", "/a/6", "/a/7"};
	o["/a/5"] = object("static", "/a/2", "Grüße ");
	o["/a/5"].locale = "de";
	o["/a/6"] = object("static", "/a/2", " café");
	o["/a/6"].locale = "fr";
	o["/a/7"] = object("static", "/a/2", "stale");
	o["/a/7"].locale = "pl";
	auto s = render(o);
	assert(contains(s, u"T6:Grüße 1;8:language2:deC7,3,"));
	assert(contains(s, u"T5:there1;8:language2:nlE"));
	assert(contains(s, u"T5: café1;8:language2:frT1:!1;8:language2:nl"));
	assert(!contains(s, u"stale"));
	assert(embeddedChildren(p, o, 4).size() == 4 && embeddedChildren(p, o, 1).size() == 1);
	o["/a/6"].gone = true;
	o["/a/7"].attributes = {{"tag", "img"}};
	assert(embeddedChildren(p, o, 1).size() == 2 && embeddedChildren(p, o, 3).size() == 3);
	o["/a/2"] = object("entry", ROOT, "");
	o["/a/2"].name = "City";
	o["/a/2"].attributes = {{"placeholder", "for example Utrecht"}};
	assert(contains(render(o), u"16:placeholder-text19:for example Utrecht"));
}

void testApplications() {
	auto o = page();
	o["/a/2"] = object("static", ROOT, "\uFFFC", {"/a/3"});
	o["/a/2"].attributes = {{"tag", "span"}, {"display", "inline"}, {"explicit-name", "true"}};
	o["/a/2"].name = "span title";
	o["/a/4"] = object("static", ROOT, "Plain text");
	o["/a/4"].attributes = {{"tag", "span"}, {"explicit-name", "true"}};
	o["/a/4"].name = "plain title";
	auto s = render(o);
	assert(contains(s, u"T5:there") && contains(s, u"T10:Plain text"));
	o["/a/2"] = object("embedded", ROOT, "\uFFFC\uFFFC", {"/a/3", "/a/5"});
	o["/a/2"].name = "Workbench";
	o["/a/2"].attributes = {{"xml-roles", "application"}};
	o["/a/5"] = object("dialog", "/a/2", "\uFFFC", {"/a/6"});
	o["/a/5"].name = "App Dialog";
	o["/a/6"] = object("button", "/a/5", "OK");
	s = render(o);
	assert(contains(s, u"T9:Workbench0;") && !contains(s, u"C7,3,"));
	s = render(o, "/a/2");
	assert(contains(s, u"C7,3,") && contains(s, u"App Dialog") && !contains(s, u"C7,6,"));
	o[ROOT] = object("document text", {}, {}, {"/a/2", "/a/3"});
	o["/a/2"] = object("heading", ROOT, "Heading");
	o["/a/3"] = object("paragraph", ROOT, "Body");
	for (auto& [k, v] : o)
		v.states = {1u << ATSPI_EDITABLE, 0};
	s = render(o);
	assert(contains(s, u"C7,2,1,") && contains(s, u"C7,3,1,"));
	o[ROOT] = object("document web", {}, "\uFFFC", {"/a/2"});
	o["/a/2"] = object("embedded", ROOT, "\uFFFC", {"/a/3"});
	o["/a/3"] = object("document web", "/a/2", "\uFFFC", {"/a/4"});
	o["/a/4"] = object("embedded", "/a/3", "\uFFFC", {"/a/5"});
	o["/a/5"] = object("document frame", "/a/4", "\uFFFC\uFFFC", {"/a/6", "/a/8"});
	o["/a/6"] = object("landmark", "/a/5", "\uFFFC", {"/a/7"});
	o["/a/7"] = object("static", "/a/6", "Finished loading PDF");
	o["/a/8"] = object("landmark", "/a/5", "\uFFFC", {"/a/9"});
	o["/a/8"].name = "Page 1";
	o["/a/9"] = object("paragraph", "/a/8", "Chapter one\r\n");
	s = render(o);
	assert(contains(s, u"T11:Chapter one0;") && !contains(s, u"\r") && !contains(s, u"\n"));
	assert(contains(s, u"C7,6,1,2;4:role") && contains(s, u"C7,8,1,4;4:role"));
	assert(contains(s, u"4:name6:Page 1") && contains(s, u"16:alwaysReportName4:true"));
}

struct Shape {
	vector<int64_t> ids;
	Words text;
	size_t deepest = 0;
	explicit Shape(const Words& out) {
		size_t pos = 0, depth = 0;
		auto number = [&]() {
			bool neg = out.at(pos) == '-';
			if (neg) ++pos;
			int64_t n = 0;
			while (out.at(pos) >= '0' && out.at(pos) <= '9')
				n = n * 10 + out.at(pos++) - '0';
			++pos;
			return neg ? -n : n;
		};
		while (pos < out.size()) {
			auto op = out.at(pos++);
			if (op == 'E') {
				assert(depth);
				--depth;
				continue;
			}
			if (op == 'C') {
				number();
				ids.push_back(number());
				number();
				deepest = std::max(deepest, ++depth);
			} else if (op == 'T') {
				auto n = number();
				text.append(out, pos, n);
				pos += n;
			} else {
				assert(op == 'S' || op == 'R');
				number();
				ids.push_back(-number());
				continue;
			}
			auto n = number();
			for (int64_t i = 0; i < n * 2; ++i) {
				auto length = number();
				pos += length;
			}
		}
		assert(depth == 0 && pos == out.size());
	}
};

void testDepthAndBreadth() {
	constexpr size_t COUNT = 50000;
	auto path = [](size_t i) { return "/a/" + std::to_string(i); };
	Objects objects;
	Words expected;
	for (size_t i = 1; i <= COUNT; ++i) {
		auto text = std::to_string(i - 1) + " ";
		expected.append(text.begin(), text.end());
		auto& obj = objects[path(i)];
		obj = object("section", {}, text + "\uFFFC");
		if (i > 1) obj.parent = path(i - 1);
		if (i < COUNT) obj.children.push_back(path(i + 1));
		obj.rendered = true;
	}
	Renderer r(objects, 7, ROOT, false, NONE);
	r.render(ROOT);
	Shape shape(r.out);
	assert(shape.deepest == MAX_DEPTH + 2 && shape.ids.size() == COUNT && shape.text == expected);
	for (size_t i = 0; i < COUNT; ++i)
		assert(shape.ids[i] == int64_t(i + 1));
	for (auto& m : r.marks) {
		auto i = *idOf(m.path);
		assert(m.childReuse == (size_t(i) <= MAX_DEPTH));
		assert(m.escalate == (size_t(i) > MAX_DEPTH + 1));
	}
	Renderer update(objects, 7, ROOT, false, NONE);
	update.replace(path(MAX_DEPTH - 1));
	Shape changed(update.out);
	assert(changed.deepest == 4 && changed.ids.front() == -int64_t(MAX_DEPTH - 1));
	for (size_t i = 1; i < changed.ids.size(); ++i)
		assert(changed.ids[i] == int64_t(i + MAX_DEPTH - 2));
	objects.clear();
	auto& root = objects[ROOT];
	root = object("document web", {});
	root.locale = "en";
	for (size_t i = 2; i <= 10000; ++i) {
		root.children.push_back(path(i));
		objects[path(i)] = object(i % 5 ? "paragraph" : "link", ROOT, "sample text");
	}
	Shape wide(render(objects));
	assert(wide.ids.size() == 10000 && wide.deepest == 2);
}

void testUpdates() {
	auto o = page();
	for (auto& [path, v] : o)
		v.rendered = v.childReuse = true;
	auto [roots, dirty] = targets(o, {"/a/2", "/a/3"});
	assert((roots == Strings{"/a/2"}) && (dirty == Paths{ROOT, "/a/2", "/a/3"}));
	o.at("/a/3").rendered = false;
	assert(targetFor(o, "/a/3", ROOT) == "/a/2");
	o.at("/a/2").escalate = true;
	assert(targetFor(o, "/a/3", ROOT) == ROOT);
	assert((trailingSpine(o, ROOT) == Strings{ROOT, "/a/4"}));
	Objects next;
	next["/a/2"] = object("section", {}, {}, {"/a/3", "/a/5"});
	next["/a/5"] = object("paragraph", "/a/2", "new");
	merge(o, next, roots, {"/a/3"});
	assert(o.at("/a/2").parent == ROOT && o.at("/a/3").text == "there" && o.at("/a/5").text == "new");
	o.at("/a/3").parent = "/a/4";
	next["/a/2"] = object("section", {});
	merge(o, next, roots, {});
	assert(o.contains("/a/3") && !o.contains("/a/5"));
	next[ROOT] = object("document web", "/a/2", {}, {"/a/2"});
	next["/a/2"] = object("section", {}, {}, {ROOT});
	merge(o, next, roots, {});
	assert(parentCycle(o, "/a/2"));
	assert(!routeChanged("", "x") && !routeChanged("a#x", "a#y") && routeChanged("a", "b#x"));
}

void testReconciliation() {
	auto o = page();
	Strings live{"/a/2", "/a/3", "/a/4"};
	assert(planReconcile(o, ROOT, live).empty());
	auto removed = planReconcile(o, ROOT, {"/a/2", "/a/4"});
	assert((removed.invalid == Paths{"/a/2"}));
	auto added = planReconcile(o, ROOT, {"/a/2", "/a/5", "/a/6", "/a/3", "/a/4"});
	assert(added.runs.size() == 1);
	auto& run = added.runs.front();
	assert(run.start == 1 && run.end == 2 && run.prev == "/a/2" && run.next == "/a/3");
	assert(lca(o, run.prev, run.next, ROOT) == "/a/2");
	assert(lca(o, "/a/3", "/a/4", ROOT) == ROOT);
	auto moved = planReconcile(o, ROOT, {"/a/4", "/a/2", "/a/3"});
	assert(moved.reorder && moved.reorder->first == "/a/2" && moved.reorder->second == "/a/4");
}

void testWalk() {
	Key key;
	auto nested = key.child(1).child(0);
	auto copy = nested;
	assert(!key.data && copy.data == nested.data && key < nested && key.child(1) < nested &&
		nested < key.child(2));
	for (size_t i = 0; i < Key::MAX_PREFIX; ++i)
		nested = nested.child(0);
	auto deep = nested;
	for (size_t i = 0; i < 50'000; ++i)
		deep = deep.child(0);
	assert(deep.data == nested.data && deep.get().size() == Key::MAX_PREFIX);
	Variant size(g_variant_ref_sink(matches(200)), g_variant_unref);
	Variant tree(g_variant_ref_sink(treeQuery()), g_variant_unref);
	assert(g_variant_is_of_type(size.get(), G_VARIANT_TYPE("((aiia{ss}iaiiasib)uib)")));
	assert(g_variant_is_of_type(tree.get(), G_VARIANT_TYPE("((aiia{ss}iaiiasib)as)")));
	Object obj;
	auto body = [](const GVariantType* type, const char* text) {
		auto* v = g_variant_parse(type, text, nullptr, nullptr, nullptr);
		assert(v);
		return Variant(v, g_variant_unref);
	};
	auto relations = body(G_VARIANT_TYPE("(a(ua(so)))"),
		"([(2, [(':1.42','/label')]),(21, [(':1.42','/e1'),(':1.42','/e2')]),(19,[])],)");
	decodeInto(obj, Field::Relations, relations.get());
	assert(obj.labelVisible && !obj.hasDetails && (obj.errorTargets == Strings{"/e1", "/e2"}));
	auto span = body(G_VARIANT_TYPE("(biiii)"), "(true,0,1,2,3)");
	decodeInto(obj, Field::CellSpan, span.get());
	assert(obj.cell && obj.cell->at(3) == 3);
	auto cancel = cancellation();
	Client client = Client::p2p({}, ":1.42");
	auto o = page();
	for (auto& [path, v] : o)
		v.rendered = v.childReuse = true;
	o["/a/4"].escalate = true;
	Walk partial(client, cancel.get(), Outer{o, {}, true});
	assert(partial.reusable("/a/2", ROOT) && !partial.reusable("/a/4", ROOT));
	Walk walk(client, cancel.get());
	auto& link = walk.objects[ROOT];
	link.role = role("link");
	link.name = "go";
	link.done = link.queued = BASE_BITS;
	walk.followups(ROOT);
	assert(!walk.firstLink);
	link.states[0] = 1u << 11;
	walk.followups(ROOT);
	assert(!walk.firstLink);
	link.interfaces = mirror::interfaceBits({IFACE_ACTION});
	walk.followups(ROOT);
	assert(walk.firstLink == ROOT);
	auto mask = link.queued;
	walk.followups(ROOT);
	assert(mask == link.queued);
	auto response = body(G_VARIANT_TYPE("(a((so)a{sv}))"),
		"([ ((':1.42','/a/2'),{'Name':<'a'>,'ChildCount':<1>,'Text.CharacterCount':<1>}),"
		"((':1.42','/a/3'),{'Parent':<(':1.42',objectpath "
		"'/a/2')>,'ChildCount':<0>,'Text.CharacterCount':<1>,'Name':<'x'>}),"
		"((':1.42','/a/4'),{'Parent':<(':1.42',objectpath "
		"'/a/2')>,'ChildCount':<-1>,'Text.CharacterCount':<-1>}),"
		"((':1.77','/a/5'),{}) ],)");
	walk.objects["/a/2"].awaitingTree = true;
	walk.tree("/a/2", response.get());
	assert(!walk.objects.at("/a/2").text && walk.objects.at("/a/3").text == "x");
	assert(!walk.objects.at("/a/4").text && !walk.objects.contains("/a/5"));
}

void testFirstPaint() {
	FirstPaint paint;
	assert(!paint.minimumNodes(999, 300, 0.29));
	assert(!paint.minimumNodes(1000, 39, 0.1));
	assert(paint.minimumNodes(1000, 40, 0.1) == 8);
	assert(!paint.minimumNodes(1000, 79, 0.2));
	assert(paint.minimumNodes(1000, 80, 0.2) == 8);
	assert(paint.minimumNodes(1000, 81, 0.3) == 0);
	assert(paint.minimumNodes(4000, FIRST_PART_OBJECTS, 0.1) == 0);
}
void testCoalescing() {
	Doc d(Request(Operation::Render, ":1.31", "/doc"));
	auto start = Clock::now();
	assert(!d.due(start));
	d.since = d.lastChange = start;
	d.invalid.insert("/list");
	d.changes = 1;
	assert(d.due(start) == start + 100ms);
	d.changes = 200;
	assert(d.due(start) == start + 10ms);
	d.lastChange = start + 30ms;
	assert(d.due(start) == start + 40ms);
	d.invalid.insert("/other");
	assert(d.due(start) == start + 100ms);
	d.invalid.erase("/other");
	d.lastChange = start + 95ms;
	assert(d.due(start) == start + 100ms);
	d.requestResync();
	assert(d.due(start) == start);
}
void testQueues() {
	Output q;
	Batch b;
	q.epoch = 2;
	q.push(1, {{}, "stale"});
	assert(q.next(0ms, b) == 0);
	for (size_t i = 0; i <= MAX_BATCHES; ++i)
		q.push(2, {{}, std::to_string(i)});
	assert(q.next(0ms, b) == 1 && b.info == "1");
	q.batches.clear();
	auto waiter = std::async(std::launch::async, [&] { return q.next(1s, b); });
	std::this_thread::sleep_for(20ms);
	{
		std::lock_guard lock(q.mutex);
		q.shutdown = true;
		q.ready.notify_all();
	}
	assert(waiter.wait_for(500ms) == std::future_status::ready && waiter.get() == -1);
	Inbox in;
	Message msg(g_dbus_message_new_signal("/test", "com.example.Test", "Signal"), g_object_unref);
	for (size_t i = 0; i <= MAX_SIGNALS; ++i)
		in.signal(msg.get());
	assert(in.signals.size() == MAX_SIGNALS && in.overflow);
	in.stopping = true;
	assert(!in.send({Operation::Unwatch, "bus", "doc"}));
	AppHints hints;
	for (size_t i = 0; i <= MAX_HINTS; ++i)
		hints.insert(std::to_string(i), {});
	assert(hints.hints.size() == MAX_HINTS && !hints.hints.contains("0"));
	hints.remove("1");
	assert(hints.hints.size() == MAX_HINTS - 1 && hints.order.front() == "2");
	assert(matchRules(":1.23").size() == 9);
}
void testAbi() {
	uint16_t* stream = nullptr;
	size_t length = 1;
	char* info = nullptr;
	assert(bre_vbuf_render("x", "y", 1, 0, nullptr, &length, &info) == 0);
	assert(info && Json::parse(info)["error"] == "null output pointer" && !length);
	bre_vbuf_free_str(info);
	for (const char* bad : {static_cast<const char*>(nullptr), "\xff"}) {
		assert(!bre_vbuf_render(bad, "/doc", 1, 0, &stream, &length, &info));
		assert(info && !stream && !length);
		bre_vbuf_free_str(info);
		assert(!bre_vbuf_named_id(bad));
		bre_vbuf_unwatch(bad, bad);
		bre_vbuf_reconcile(bad, bad);
		bre_vbuf_resync(bad, bad);
	}
	assert(bre_vbuf_next(0, nullptr, &length, &info) == -1 && !info);
	assert(bre_vbuf_next(0, &stream, &length, &info) == 0 && !info);
	auto id = bre_vbuf_named_id("/uuid");
	auto* path = bre_vbuf_named_path(id);
	assert(path && string_view(path) == "/uuid");
	bre_vbuf_free_str(path);
	for (size_t i = 0; i < 4096; ++i)
		bre_vbuf_named_id(("/id" + std::to_string(i)).c_str());
	assert(!bre_vbuf_named_path(id));
	auto latest = bre_vbuf_named_id("/uuid");
	bre_vbuf_shutdown();
	assert(!bre_vbuf_named_path(latest));
	assert(bre_vbuf_next(0, &stream, &length, &info) == -1 && !info && !stream && !length);
	bre_vbuf_free_str(nullptr);
	bre_vbuf_free_stream(nullptr, 0);
}
} // namespace

} // namespace vbuf
int main() {
	using namespace vbuf;
	testNames();
	testRenderer();
	testTableAndUnicode();
	testChromium();
	testApplications();
	testDepthAndBreadth();
	testUpdates();
	testReconciliation();
	testWalk();
	testFirstPaint();
	testCoalescing();
	testQueues();
	testAbi();
}
