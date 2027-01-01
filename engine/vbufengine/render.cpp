#include "render.hpp"

#include <cmath>

namespace vbuf {
namespace {
constexpr string_view EMBEDDED = "\uFFFC";
constexpr string_view FILLER = "\uFEFF";

// Strings decoded by GDBus are UTF-8. Iterate by scalar, including embedded
// NULs in test data. AT-SPI indexes scalars but the VBuf wire format uses UTF-16.
gunichar take(string_view& s) {
	auto c = g_utf8_get_char(s.data());
	s.remove_prefix(g_utf8_next_char(s.data()) - s.data());
	return c;
}
bool space(gunichar c) {
	return g_unichar_isspace(c) || c == 0x85 || c == 0xb;
}
string_view trim(string_view s) {
	string_view result;
	const char* start = nullptr;
	while (!s.empty()) {
		auto at = s.data();
		if (!space(take(s))) {
			if (!start) start = at;
			result = {start, size_t(s.data() - start)};
		}
	}
	return result;
}
} // namespace

string stripFiller(string_view s) {
	string result;
	result.reserve(s.size());
	bool astral = false;
	while (!s.empty()) {
		auto at = s.data();
		auto c = take(s);
		if (!(astral && c == 0xfeff)) result.append(at, s.data());
		astral = c > 0xffff;
	}
	return result;
}
string nameForUrl(string_view url) {
	auto colon = url.find(':');
	if (colon != string_view::npos && !url.substr(colon).starts_with("://")) {
		if (url.size() >= 11 && !g_ascii_strncasecmp(url.data(), "data:image/", 11)) return {};
		return string(url.substr(colon + 1));
	}
	auto query = url.rfind('?'), anchor = url.rfind('#');
	auto path = url.substr(0, query == string_view::npos ? anchor : query);
	bool strip = !path.ends_with('/');
	if (!strip) path.remove_suffix(1);
	size_t start = path.rfind('/') + 1;
	auto base = path.substr(start);
	if (strip && (colon == string_view::npos || start != colon + 3)) {
		auto dot = base.rfind('.');
		if (dot) base = base.substr(0, dot);
	}
	string name(base);
	if (query != string_view::npos) {
		name += ' ';
		name += url.substr(query + 1, anchor > query ? anchor - query - 1 : string_view::npos);
	}
	if (anchor != string_view::npos) {
		name += ' ';
		name += url.substr(anchor + 1);
	}
	string_view rest(name);
	for (int i = 0; i < 30 && !rest.empty(); ++i)
		take(rest);
	if (!rest.empty()) {
		name.resize(name.size() - rest.size());
		name += "…";
	}
	return name;
}

namespace {
template <typename T> void number(Words& out, T n) {
	char buf[32];
	auto [end, ec] = std::to_chars(buf, buf + sizeof(buf), n);
	out.append(buf, end);
}

void pairId(Words& out, int32_t handle, int32_t id, char16_t terminator = ';') {
	number(out, handle);
	out += ',';
	number(out, id);
	out += terminator;
}
} // namespace

void replacePrefix(Words& out, int32_t handle, int32_t id) {
	out += 'S';
	pairId(out, handle, id);
}

namespace {
void push(Words& out, string_view s) {
	size_t length = 0;
	bool ascii = true;
	for (unsigned char c : s) {
		if (!c || c > 127) ascii = false;
		if (c && (c & 0xc0) != 0x80) length += 1 + (c >= 0xf0);
	}
	number(out, length);
	out += ':';
	if (ascii) {
		out.append(s.begin(), s.end());
		return;
	}
	while (!s.empty()) {
		auto c = take(s);
		if (!c) continue;
		if (c >= 0x10000) {
			c -= 0x10000;
			out += char16_t(0xd800 + (c >> 10));
			c = 0xdc00 + (c & 1023);
		}
		out += char16_t(c);
	}
}
} // namespace

uint64_t nvdaStates(States raw, uint32_t role) {
	uint64_t s = 0;
	for (auto [b, v] : NVDA_STATES)
		if (hasState(raw, b)) s |= v;
	if (!hasState(raw, ATSPI_SENSITIVE) && !hasState(raw, ATSPI_ENABLED) && role != ROLE_ICON)
		s |= STATE_UNAVAILABLE;
	if (!hasState(raw, ATSPI_VISIBLE)) s |= STATE_INVISIBLE;
	if (hasState(raw, ATSPI_EXPANDABLE) && !hasState(raw, ATSPI_EXPANDED)) s |= STATE_COLLAPSED;
	if (hasState(raw, ATSPI_INDETERMINATE))
		s |= oneOf(role, ROLE_CHECKBOX, ROLE_CHECKMENUITEM) ? STATE_HALFCHECKED : STATE_INDETERMINATE;
	if (role == ROLE_LINK) s |= STATE_LINKED;
	if (!oneOf(role, ROLE_LIST, ROLE_LISTITEM) && (s & STATE_READONLY)) s &= ~STATE_EDITABLE;
	if (s & STATE_HALFCHECKED) s &= ~STATE_CHECKED;
	return s;
}

namespace {
string formatValue(double value) {
	if (std::isnan(value)) return "NaN";
	if (value == 0) return "0";
	char buf[384];
	auto [end, ec] = std::to_chars(buf, buf + sizeof(buf), value, std::chars_format::fixed);
	return string(buf, end);
}

string summary(const Object& obj) {
	string result;
	if (obj.text) {
		string_view s(*obj.text);
		bool gap = false;
		while (!s.empty()) {
			auto at = s.data();
			auto c = take(s);
			if (c == 0xfffc) continue;
			if (space(c)) {
				gap = !result.empty();
				continue;
			}
			if (gap) result += ' ';
			gap = false;
			result.append(at, s.data());
		}
	}
	if (result.empty()) result.assign(trim(obj.name));
	return result;
}
} // namespace

Renderer::Renderer(const Objects& objects, int32_t handle, const string& root, bool prefixOnly,
	const Paths& reuse, optional<uint64_t> docId)
	: objects(objects), handle(handle), root(root), prefixOnly(prefixOnly), reuse(reuse), docId(docId) {
	out.reserve(1 << 16);
	attrBuf.reserve(256);
}

Context Renderer::inherited(const string& path, size_t& depth) {
	language = {};
	Context ctx;
	auto* p = lookup(objects, path);
	for (size_t hops = 0; p && p->parent && hops < objects.size(); ++hops) {
		p = lookup(objects, *p->parent);
		if (!p) break;
		if (p->rendered) {
			if (!depth) ctx = p->childCtx;
			++depth;
		}
		if (language.empty()) language = p->language();
	}
	depth = std::min(depth, MAX_DEPTH);
	return ctx;
}

void Renderer::render(const string& path, Context ctx) {
	size_t depth = 0;
	inherited(path, depth);
	node(path, ctx, true, 0);
}

void Renderer::replace(const string& path) {
	auto id = resolve(path);
	if (!id) return;
	replacePrefix(out, handle, *id);
	size_t depth = 0;
	auto ctx = inherited(path, depth);
	node(path, ctx, true, depth);
}

void Renderer::child(const string& path, Context ctx, size_t depth) {
	if (depth > MAX_DEPTH + 1) {
		deferred.push_back({&path, ctx, language});
		return;
	}
	node(path, ctx, false, depth);
	if (depth != MAX_DEPTH + 1 || deferred.empty()) return;
	// Beyond the storage depth limit, render descendants as siblings in DFS order.
	auto outer = language;
	vector<Deferred> stack;
	while (!deferred.empty() || !stack.empty()) {
		stack.insert(stack.end(), deferred.rbegin(), deferred.rend());
		deferred.clear();
		auto item = stack.back();
		stack.pop_back();
		language = item.language;
		node(*item.path, item.ctx, false, depth);
	}
	language = outer;
}

void Renderer::text(string_view s, string_view lang) {
	if (s.empty() || stopped) return;
	out += 'T';
	push(out, s);
	if (!lang.empty()) {
		out += u"1;8:language";
		push(out, lang);
	} else {
		out += u"0;";
	}
	while (!s.empty()) {
		auto c = take(s);
		units += 1 + (c > 0xffff);
		usefulUnits += !space(c) && !(c >= 0xe000 && c <= 0xf8ff);
	}
}

void Renderer::textWithLeaves(string_view s, const Object& o, size_t& next) {
	auto lang = language;
	size_t start = 0, offset = 0;
	while (offset < s.size() && next < o.children.size()) {
		auto* leaf = lookup(objects, o.children[next++]);
		if (!leaf || leaf->gone || !leaf->isTextLeaf()) continue;
		if (!leaf->text || !s.substr(offset).starts_with(*leaf->text)) break;
		auto nextLanguage = leaf->language().empty() ? language : leaf->language();
		if (lang != nextLanguage) {
			text(s.substr(start, offset - start), lang);
			lang = nextLanguage;
			start = offset;
		}
		offset += leaf->text->size();
	}
	if (lang != language) {
		text(s.substr(start, offset - start), lang);
		start = offset;
	}
	text(s.substr(start));
}

struct Renderer::Node {
	const Object& obj;
	Context ctx;
	size_t depth;
	int32_t id;
	Context childCtx;
	uint32_t role;
	uint64_t states;
	bool isRoot, editable, interactive, embeddedApp, content, explicitName;
	string_view name, value;
	string stripped;
	size_t flagsAt, startUnits, startUseful, contentAt;
	const string* selected = nullptr;
	Node(const Object& obj, Context ctx, size_t depth, int32_t id)
		: obj(obj), ctx(ctx), depth(depth), id(id), childCtx(ctx), role(nvdaRole(obj.role)), name(obj.name) {}
};

void Renderer::node(const string& path, Context ctx, bool start, size_t depth) {
	if (stopped) return;
	if (!start && depth <= MAX_DEPTH && reuse.contains(path)) {
		if (auto id = resolve(path)) {
			out += 'R';
			pairId(out, handle, *id);
			units += 4;
			++usefulUnits;
		}
		return;
	}
	auto* o = lookup(objects, path);
	if (!o || o->gone) return;
	if (prefixOnly && !o->complete()) {
		stopped = true;
		return;
	}
	if (!seen.insert(o).second) return;
	auto id = resolve(path);
	if (!id) {
		for (auto& c : o->children)
			child(c, ctx, depth + 1);
		return;
	}
	++nodes;
	auto outer = language;
	if (!o->language().empty()) language = o->language();
	Node n(*o, ctx, depth, *id);
	n.isRoot = path == root;
	open(n);
	contents(n);
	if (!n.editable && (n.content || oneOf(n.role, ROLE_SECTION, ROLE_TEXTFRAME)) &&
		units - n.startUnits <= 3 && usefulUnits == n.startUseful) {
		size_t at = out.size();
		if (!n.name.empty())
			text(n.name);
		else if (n.role == ROLE_LINK && o->linkUri)
			text(nameForUrl(*o->linkUri));
		if (out.size() > at && at > n.contentAt)
			std::rotate(out.begin() + n.contentAt, out.begin() + at, out.end());
	}
	if (units == n.startUnits &&
		oneOf(n.role, ROLE_TABLECELL, ROLE_TABLEROWHEADER, ROLE_TABLECOLUMNHEADER, ROLE_UNKNOWN)) {
		text(" ");
		out[n.flagsAt] = '0';
	}
	if (units == n.startUnits &&
		(n.interactive || n.role == ROLE_SEPARATOR || !n.name.empty() || !o->description.empty()))
		text(" ");
	out += 'E';
	bool inTable = ctx.tableId && !o->cell;
	bool group = inTable && !o->table && n.role != ROLE_TABLEROW;
	marks.push_back({path, !n.childCtx.noReuse && !inTable && !n.childCtx.tableId && depth < MAX_DEPTH,
		group || depth > MAX_DEPTH, n.childCtx});
	if (n.selected) {
		for (auto m = marks.rbegin(); m != marks.rend(); ++m) {
			if (m->path != *n.selected) continue;
			m->escalate = true;
			break;
		}
	}
	language = outer;
}

void Renderer::open(Node& n) {
	auto& o = n.obj;
	auto raw = o.states;
	auto rawName = roleName(o.role);
	auto tag = o.attr("tag");
	if ((o.interfaces & mirror::INTERFACE_TEXT_BIT) && o.text) {
		n.value = *o.text;
		if (n.value.find(FILLER) != string_view::npos) {
			n.stripped = stripFiller(n.value);
			n.value = n.stripped;
		}
	}
	auto& role = n.role;
	auto& name = n.name;
	auto xml = o.attr("xml-roles").value_or("");
	xml = xml.substr(0, xml.find(' '));
	if (rawName == "embedded" && xml == "application")
		role = ROLE_APPLICATION;
	else if (rawName == "landmark" && xml.empty() && name.empty())
		role = ROLE_SECTION;
	else if (rawName == "static" && tag == "img") {
		role = ROLE_GRAPHIC;
		if (name.empty()) name = trim(n.value);
		n.value = {};
	} else if (rawName == "static" && (tag || !o.children.empty()) && !hasState(raw, ATSPI_EDITABLE)) {
		role = ROLE_TEXTFRAME;
	} else if (oneOf(rawName, "text", "static")) {
		role = hasState(raw, ATSPI_EDITABLE) ? ROLE_EDITABLETEXT : ROLE_STATICTEXT;
	}
	n.states = nvdaStates(raw, role);
	n.editable = hasState(raw, ATSPI_EDITABLE) && role != ROLE_DOCUMENT;
	n.childCtx.inLink = n.ctx.inLink || role == ROLE_LINK;
	n.embeddedApp = !n.isRoot &&
		(role == ROLE_APPLICATION || rawName == "dialog" || (rawName == "embedded" && o.children.empty()));
	bool neverInteractive = !n.editable && (n.isRoot || oneOf(role, ROLE_DOCUMENT, ROLE_INTERNALFRAME));
	n.interactive = !neverInteractive &&
		(n.editable || n.childCtx.inLink || n.embeddedApp ||
			(n.states & (STATE_FOCUSABLE | STATE_UNAVAILABLE)));
	n.explicitName =
		o.attr("explicit-name") == "true" || (rawName == "landmark" && xml.empty() && !name.empty());
	n.content = n.embeddedApp || nameRole(role) || (role == ROLE_GRAPHIC && o.children.empty()) ||
		(role == ROLE_STATICTEXT && !n.editable) ||
		(oneOf(role, ROLE_CHECKBOX, ROLE_RADIOBUTTON) && !o.labelVisible);
	bool labelVisible =
		n.explicitName && !name.empty() && (!n.content || role == ROLE_TABLE) && o.labelVisible;
	bool block = hasState(raw, ATSPI_MULTI_LINE);
	if (!block) {
		if (auto d = o.attr("display"))
			block = !oneOf(*d, "inline", "inline-block", "inline-flex");
		else
			block = rawName == "landmark" ||
				oneOf(role, ROLE_TABLE, ROLE_TABLECELL, ROLE_SECTION, ROLE_DOCUMENT, ROLE_INTERNALFRAME,
					ROLE_UNKNOWN, ROLE_SEPARATOR, ROLE_PAGE, ROLE_PARAGRAPH, ROLE_HEADING);
	}

	size_t count = 0;
	attrBuf.clear();
	auto attr = [&](string_view key, string_view value) {
		push(attrBuf, key);
		push(attrBuf, value);
		++count;
	};
	auto integer = [&](string_view key, auto value) {
		char buf[32];
		auto [end, ec] = std::to_chars(buf, buf + sizeof(buf), value);
		attr(key, string_view(buf, end));
	};
	integer("role", role);
	attr("atspi::role", rawName);
	for (uint64_t m = n.states; m; m &= m - 1) {
		char buf[32] = "state_";
		auto [end, ec] = std::to_chars(buf + 6, buf + sizeof(buf), m & -m);
		attr(string_view(buf, end), "1");
	}
	if (!o.attributes.empty()) {
		for (string_view key : {"level", "xml-roles", "tag", "display", "explicit-name", "posinset",
				 "setsize", "placeholder-text", "roledescription", "description-from", "current", "haspopup",
				 "autocomplete", "sort", "valuetext"}) {
			auto v = o.attr(key);
			if (!v && key == "placeholder-text") v = o.attr("placeholder");
			if (v) attr(key, *v);
		}
	}
	if (!name.empty() && !n.content) attr("name", name);
	if (role == ROLE_LINK && o.linkUri && !o.linkUri->empty()) attr("value", *o.linkUri);
	if (!o.description.empty()) attr("description", o.description);
	if (n.explicitName && !n.content && role != ROLE_TABLE && !labelVisible) attr("alwaysReportName", "true");
	if (o.action == "click") attr("atspi::action_click", "1");
	if (o.hasDetails) attr("hasDetails", "true");
	for (auto& target : o.errorTargets) {
		if (auto* object = lookup(objects, target)) {
			auto message = summary(*object);
			if (message.empty()) continue;
			attr("errorMessage", message);
			break;
		}
	}
	n.childCtx.noReuse |= n.content;
	string_view tableSummary;
	if (o.cell) {
		auto [row, column, rowSpan, columnSpan] = *o.cell;
		integer("table-rownumber", row == INT32_MAX ? row : row + 1);
		integer("table-columnnumber", column == INT32_MAX ? column : column + 1);
		if (columnSpan > 1) integer("table-columnsspanned", columnSpan);
		if (rowSpan > 1) integer("table-rowsspanned", rowSpan);
		auto headers = [&](string_view key, const Strings& paths) {
			string list;
			for (auto& path : paths) {
				if (auto id = resolve(path)) list += std::to_string(handle) + "," + std::to_string(*id) + ";";
			}
			if (!list.empty()) attr(key, list);
		};
		headers("table-columnheadercells", o.columnHeaders);
		headers("table-rowheadercells", o.rowHeaders);
		integer("table-id", n.ctx.tableId.value_or(0));
		n.childCtx.tableId.reset();
	} else if (o.table && !n.ctx.tableId) {
		auto [rows, columns] = *o.table;
		if (o.attr("layout-guess") == "true") attr("table-layout", "1");
		integer("table-id", n.id);
		integer("table-rowcount", rows);
		integer("table-columncount", columns);
		if (rows > 0 || columns > 0) n.childCtx.tableId = n.id;
		if (!o.description.empty())
			tableSummary = o.description;
		else if (!labelVisible)
			tableSummary = name;
	}
	if (!o.attributes.empty()) {
		if (auto v = o.attr("rowindex")) attr("table-rownumber-presentational", *v);
		if (auto v = o.attr("colindex")) attr("table-columnnumber-presentational", *v);
		if (auto v = o.attr("rowcount")) attr("table-rowcount-presentational", *v);
		if (auto v = o.attr("colcount")) attr("table-columncount-presentational", *v);
	}
	out += 'C';
	pairId(out, handle, n.id, ',');
	n.flagsAt = out.size();
	out += block ? '1' : '0';
	out += ',';
	number(out, count);
	out += ';';
	out += attrBuf;
	n.startUnits = units;
	n.startUseful = usefulUnits;
	n.contentAt = out.size();
	text(tableSummary);
	if (n.interactive && !name.empty()) n.childCtx.ignoreUnlabelledGraphics = true;
}

vector<const string*> embeddedChildren(const Object& o, const Objects& objects, size_t count) {
	vector<const string*> alive;
	for (auto& c : o.children) {
		auto* obj = lookup(objects, c);
		if (!obj || !obj->gone) alive.push_back(&c);
	}
	if (alive.size() > count) {
		std::erase_if(alive, [&](auto* c) {
			auto* obj = lookup(objects, *c);
			return obj && obj->isTextLeaf();
		});
	}
	return alive;
}

void Renderer::embedded(Node& n) {
	auto& o = n.obj;
	auto s = n.value;
	size_t pos = s.find(EMBEDDED);
	size_t next = 0;
	textWithLeaves(s.substr(0, pos), o, next);
	if (pos == string_view::npos) return;
	size_t count = 0;
	for (size_t offset = pos; offset != string_view::npos;
		offset = s.find(EMBEDDED, offset + EMBEDDED.size()))
		++count;
	bool raw = o.children.size() <= count;
	vector<const string*> filtered;
	if (!raw) filtered = embeddedChildren(o, objects, count);
	for (size_t index = 0; pos != string_view::npos && !stopped; ++index) {
		s.remove_prefix(pos + EMBEDDED.size());
		pos = s.find(EMBEDDED);
		const string* c = nullptr;
		if (raw && index < o.children.size())
			c = &o.children[index];
		else if (index < filtered.size())
			c = filtered[index];
		if (c) child(*c, n.childCtx, n.depth + 1);
		if (!stopped) textWithLeaves(s.substr(0, pos), o, next);
	}
}

namespace {
bool unneededSpace(string_view s) {
	if (s.empty()) return false;
	while (!s.empty()) {
		auto c = take(s);
		if (c == '\n' || !space(c)) return false;
	}
	return true;
}
} // namespace

void Renderer::contents(Node& n) {
	auto& o = n.obj;
	auto rawName = roleName(o.role);
	bool selectedOnly =
		(rawName == "list box" && !(n.states & STATE_READONLY)) || oneOf(rawName, "tree", "tree table");
	bool renderChildren = !((!n.editable && (unneededSpace(n.value) || n.role == ROLE_COMBOBOX)) ||
		selectedOnly || n.embeddedApp || (n.content && n.explicitName));
	if (!n.editable && oneOf(n.role, ROLE_PARAGRAPH, ROLE_HEADING) && !o.attr("tag"))
		n.value = n.value.substr(0, n.value.find_last_not_of("\r\n") + 1);
	if (renderChildren && !n.value.empty()) {
		embedded(n);
	} else if (renderChildren && !o.children.empty()) {
		for (auto& c : o.children)
			child(c, n.childCtx, n.depth + 1);
	} else if (selectedOnly) {
		for (auto& c : o.children) {
			auto* item = lookup(objects, c);
			if (item && hasState(item->states, ATSPI_SELECTED)) {
				n.selected = &c;
				break;
			}
		}
		if (!n.selected && !o.children.empty()) n.selected = &o.children.front();
		if (n.selected) child(*n.selected, n.childCtx, n.depth + 1);
	} else if (n.role == ROLE_COMBOBOX) {
		text(comboValue(o));
	} else if (n.role == ROLE_GRAPHIC) {
		if (!n.name.empty())
			text(n.name);
		else if (n.ctx.ignoreUnlabelledGraphics)
			n.interactive = false;
		else if (n.interactive) {
			auto uri = n.childCtx.inLink ? linkUri(o) : string_view{};
			if (uri.empty()) uri = o.attr("src").value_or("");
			text(nameForUrl(uri));
		}
	} else if (n.role == ROLE_PROGRESSBAR && hasState(o.states, ATSPI_INDETERMINATE)) {
		text(" ");
	} else if (!n.content) {
		if (auto v = o.attr("valuetext"))
			text(*v);
		else if (o.value)
			text(formatValue(*o.value));
	}
}

string_view Renderer::linkUri(const Object& obj) const {
	auto* p = &obj;
	for (int i = 0; i < 4 && p->parent; ++i) {
		p = lookup(objects, *p->parent);
		if (!p) break;
		if (roleName(p->role) == "link") return p->linkUri ? string_view(*p->linkUri) : string_view{};
	}
	return {};
}

string_view Renderer::comboValue(const Object& o) const {
	for (auto& c : o.children) {
		if (auto* popup = lookup(objects, c)) {
			for (auto& path : popup->children) {
				if (auto* item = lookup(objects, path); item && hasState(item->states, ATSPI_SELECTED))
					return item->name;
			}
		}
	}
	return {};
}

} // namespace vbuf
