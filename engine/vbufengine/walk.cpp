#include "walk.hpp"

#include <bit>
#include <cmath>

namespace vbuf {
using mirror::IFACE_ACCESSIBLE;
using mirror::IFACE_COLLECTION;
using mirror::IFACE_PROPERTIES;
using mirror::IFACE_TEXT;
namespace decode = mirror::decode;

namespace {
// Shared-bus traffic and partial updates keep four calls outstanding. Large
// private walks pipeline more small calls to cover GDBus dispatch latency,
// but never queue two expensive collection requests on the application's
// main thread. Stop reading ahead when enough ordinary work is ready.
constexpr size_t WINDOW = 4;
constexpr size_t BULK_WINDOW = 8;
constexpr size_t BULK_OBJECTS = 256;
constexpr size_t PREFETCH_BACKLOG = 128;
constexpr int32_t SUBTREE_LIMIT = 200;
constexpr size_t PARENT_TREE_CHILDREN = 16;
constexpr char TABLE[] = "org.a11y.atspi.Table";
constexpr char CELL[] = "org.a11y.atspi.TableCell";
constexpr char VALUE[] = "org.a11y.atspi.Value";
constexpr char LINK[] = "org.a11y.atspi.Hyperlink";
const uint32_t ACCESSIBLE_BIT = mirror::interfaceBits({IFACE_ACCESSIBLE});
const uint32_t TABLE_BIT = mirror::interfaceBits({TABLE});
const uint32_t CELL_BIT = mirror::interfaceBits({CELL});
const uint32_t VALUE_BIT = mirror::interfaceBits({VALUE});
const uint32_t LINK_BIT = mirror::interfaceBits({LINK});
const uint32_t ACTION_BIT = mirror::interfaceBits({IFACE_ACTION});
constexpr uint32_t STATE_INVALID_ENTRY = 36;
constexpr uint32_t ATSPI_FOCUSABLE = 11;
} // namespace

string_view fieldName(Field f) {
	static constexpr string_view names[] = {"Children", "Role", "States", "Name", "Description", "Interfaces",
		"Attributes", "Text", "TableRows", "TableColumns", "CellSpan", "ColumnHeaders", "RowHeaders", "Value",
		"Relations", "LinkUri", "Locale", "TextLanguage", "Actions", "ActionName", "Size", "Tree"};
	return names[static_cast<unsigned>(f)];
}

namespace {
GVariant* matchAll() {
	static constexpr int32_t states[2]{}, roles[5]{};
	return g_variant_new("(@aii@a{ss}i@aii@asib)",
		g_variant_new_fixed_array(G_VARIANT_TYPE_INT32, states, 2, 4), 1,
		g_variant_new_array(G_VARIANT_TYPE("{ss}"), nullptr, 0), 1,
		g_variant_new_fixed_array(G_VARIANT_TYPE_INT32, roles, 5, 4), 1, g_variant_new_strv(nullptr, 0), 1,
		FALSE);
}
} // namespace

GVariant* matches(int32_t limit) {
	return g_variant_new("(@(aiia{ss}iaiiasib)uib)", matchAll(), 1u, limit, TRUE);
}
GVariant* treeQuery() {
	static const char* props[] = {"Name", "Description", "Parent", "ChildCount", "Attributes",
		"Text.CharacterCount", "Table.NRows", "Table.NColumns", "Value.CurrentValue", "TableCell.Position",
		"Locale", "Action.NActions", nullptr};
	return g_variant_new("(@(aiia{ss}iaiiasib)^as)", matchAll(), props);
}

namespace {
struct Unref {
	void operator()(GVariant* v) const { g_variant_unref(v); }
};
using Child = std::unique_ptr<GVariant, Unref>;
Child child(GVariant* v, size_t n) {
	return Child(g_variant_get_child_value(v, n));
}
GVariant* unwrap(Child& v) {
	while (g_variant_is_of_type(v.get(), G_VARIANT_TYPE_VARIANT))
		v = child(v.get(), 0);
	return v.get();
}
} // namespace

optional<double> variantNumber(GVariant* v) {
	switch (g_variant_classify(v)) {
		case G_VARIANT_CLASS_VARIANT:
			return variantNumber(child(v, 0).get());
		case G_VARIANT_CLASS_BYTE:
			return g_variant_get_byte(v);
		case G_VARIANT_CLASS_INT16:
			return g_variant_get_int16(v);
		case G_VARIANT_CLASS_UINT16:
			return g_variant_get_uint16(v);
		case G_VARIANT_CLASS_INT32:
			return g_variant_get_int32(v);
		case G_VARIANT_CLASS_UINT32:
			return g_variant_get_uint32(v);
		case G_VARIANT_CLASS_INT64:
			return static_cast<double>(g_variant_get_int64(v));
		case G_VARIANT_CLASS_UINT64:
			return static_cast<double>(g_variant_get_uint64(v));
		case G_VARIANT_CLASS_DOUBLE:
			return g_variant_get_double(v);
		default:
			return {};
	}
}
namespace {
int32_t asInt(double n) {
	if (std::isnan(n)) return 0;
	return static_cast<int32_t>(std::clamp(n, double(INT32_MIN), double(INT32_MAX)));
}

void relations(Object& o, GVariant* body) {
	if (!g_variant_is_of_type(body, G_VARIANT_TYPE("(a(ua(so)))"))) return;
	auto list = child(body, 0);
	o.labelVisible = false;
	o.hasDetails = false;
	o.errorTargets.clear();
	for (size_t i = 0; i < g_variant_n_children(list.get()); ++i) {
		auto pair = child(list.get(), i);
		auto kind = g_variant_get_uint32(child(pair.get(), 0).get());
		auto refs = child(pair.get(), 1);
		if (!g_variant_n_children(refs.get())) continue;
		if (kind == 2)
			o.labelVisible = true;
		else if (kind == 19)
			o.hasDetails = true;
		else if (kind == 21) {
			GVariantIter it;
			g_variant_iter_init(&it, refs.get());
			const char *bus, *path;
			while (g_variant_iter_next(&it, "(&s&o)", &bus, &path))
				o.errorTargets.emplace_back(path);
		}
	}
}
} // namespace

void decodeInto(Object& o, Field f, GVariant* body) {
	switch (f) {
		case Field::Children:
		case Field::Tree:
		case Field::Size:
			break;
		case Field::Role:
			o.role = decode::role(body);
			break;
		case Field::States:
			o.states = decode::states(body);
			break;
		case Field::Name:
			o.name = decode::stringProperty(body);
			break;
		case Field::Description:
			o.description = decode::stringProperty(body);
			break;
		case Field::Interfaces:
			o.interfaces = decode::interfaces(body);
			break;
		case Field::Attributes:
			o.attributes = decode::attributes(body);
			break;
		case Field::Text:
			o.text = decode::string(body);
			break;
		case Field::TableRows:
		case Field::TableColumns:
		case Field::Actions:
		case Field::Value: {
			if (!g_variant_is_of_type(body, G_VARIANT_TYPE("(v)"))) return;
			auto n = variantNumber(child(body, 0).get());
			if (!n) return;
			if (f == Field::Value)
				o.value = *n;
			else if (f == Field::Actions)
				o.nActions = asInt(*n);
			else {
				if (!o.table) o.table.emplace();
				(f == Field::TableRows ? o.table->first : o.table->second) = asInt(*n);
			}
			break;
		}
		case Field::CellSpan: {
			bool hasFlag = g_variant_is_of_type(body, G_VARIANT_TYPE("(biiii)"));
			if (!hasFlag && !g_variant_is_of_type(body, G_VARIANT_TYPE("(iiii)"))) return;
			o.cell.emplace();
			for (size_t i = 0; i < 4; ++i)
				(*o.cell)[i] = g_variant_get_int32(child(body, i + hasFlag).get());
			break;
		}
		case Field::ColumnHeaders:
		case Field::RowHeaders: {
			auto& headers = f == Field::ColumnHeaders ? o.columnHeaders : o.rowHeaders;
			for (auto& ref : decode::children(body))
				headers.push_back(std::move(ref.path));
			break;
		}
		case Field::Relations:
			relations(o, body);
			break;
		case Field::LinkUri:
			o.linkUri = decode::string(body);
			break;
		case Field::Locale:
			o.locale = decode::stringProperty(body);
			break;
		case Field::TextLanguage:
			for (auto& [k, v] : decode::attributes(body))
				if (k == "language") o.locale = std::move(v);
			break;
		case Field::ActionName:
			o.action = decode::string(body);
			break;
	}
}

Walk::Walk(const mirror::Client& client, GCancellable* cancel, optional<Outer> outer, size_t maxObjects,
	Clock::duration maxTime)
	: client(client), cancel(cancel), outer(std::move(outer)), maxObjects(maxObjects),
	  deadline(started + maxTime) {
}

void Walk::start(const string& path, Key key) {
	starts.insert(path);
	admit(path, {}, std::move(key), BASE_BITS);
}
void Walk::admit(const string& path, optional<string> parent, Key key, uint32_t fields) {
	auto& o = objects[path];
	o.parent = std::move(parent);
	o.key = std::move(key);
	queue(path, fields);
}
void Walk::queue(const string& path, uint32_t fields) {
	auto it = objects.find(path);
	if (it == objects.end()) return;
	auto& o = it->second;
	fields &= ~o.queued;
	o.queued |= fields;
	// Map pointers remain stable on rehash, and entries are never erased in flight.
	for (; fields; fields &= fields - 1) {
		auto f = static_cast<Field>(std::countr_zero(fields));
		auto& q = oneOf(f, Field::Size, Field::Tree) ? heavy : heap;
		q.push({o.key, f, &it->first});
	}
}
bool Walk::await_suspend(std::coroutine_handle<> continuation) {
	resume = continuation;
	pump();
	return inFlight != 0;
}
void Walk::await_resume() {
	if (error) std::rethrow_exception(error);
}
void Walk::pump() {
	try {
		if (error || g_cancellable_is_cancelled(cancel)) return;
		if (Clock::now() >= deadline) {
			truncated |= inFlight || !heap.empty() || !heavy.empty() || !retries.empty();
			return;
		}
		const bool bulk =
			!outer && client.transport == mirror::Transport::PeerToPeer && objects.size() >= BULK_OBJECTS;
		while (inFlight < (bulk ? BULK_WINDOW : WINDOW)) {
			Work w;
			const bool prefetch = bulk && heap.size() <= PREFETCH_BACKLOG;
			if (!heavyInFlight && !heavy.empty() &&
				(prefetch || heap.empty() || heavy.top().key <= heap.top().key)) {
				heavyInFlight = true;
				w = heavy.top();
				heavy.pop();
			} else if (!heap.empty()) {
				w = heap.top();
				heap.pop();
			} else if (heavy.empty() && !normalInFlight && !retries.empty()) {
				w = retries.front();
				retries.pop();
			} else
				break;
			issue(w);
			++calls;
			++inFlight;
			if (!w.retry) ++normalInFlight;
		}
	} catch (...) {
		error = std::current_exception();
	}
}

void Walk::issue(Work w) {
	auto call = [&](const char* iface, const char* method, GVariant* args = nullptr) {
		client.callAsync(
			*w.path, iface, method, args,
			[this, w, t = Clock::now()](mirror::Reply r) { receive(w, t, std::move(r)); }, cancel);
	};
	auto property = [&](const char* iface, const char* name) {
		call(IFACE_PROPERTIES, "Get", g_variant_new("(ss)", iface, name));
	};
	switch (w.field) {
		case Field::Children:
			return call(IFACE_ACCESSIBLE, "GetChildren");
		case Field::Role:
			return call(IFACE_ACCESSIBLE, "GetRole");
		case Field::States:
			return call(IFACE_ACCESSIBLE, "GetState");
		case Field::Name:
			return property(IFACE_ACCESSIBLE, "Name");
		case Field::Description:
			return property(IFACE_ACCESSIBLE, "Description");
		case Field::Interfaces:
			return call(IFACE_ACCESSIBLE, "GetInterfaces");
		case Field::Attributes:
			return call(IFACE_ACCESSIBLE, "GetAttributes");
		case Field::Text:
			return call(IFACE_TEXT, "GetText", g_variant_new("(ii)", 0, -1));
		case Field::TableRows:
			return property(TABLE, "NRows");
		case Field::TableColumns:
			return property(TABLE, "NColumns");
		case Field::CellSpan:
			return call(CELL, "GetRowColumnSpan");
		case Field::ColumnHeaders:
			return call(CELL, "GetColumnHeaderCells");
		case Field::RowHeaders:
			return call(CELL, "GetRowHeaderCells");
		case Field::Value:
			return property(VALUE, "CurrentValue");
		case Field::Relations:
			return call(IFACE_ACCESSIBLE, "GetRelationSet");
		case Field::LinkUri:
			return call(LINK, "GetURI", g_variant_new("(i)", 0));
		case Field::Locale:
			return property(IFACE_ACCESSIBLE, "Locale");
		case Field::TextLanguage:
			return call(IFACE_TEXT, "GetDefaultAttributes");
		case Field::Actions:
			return property(IFACE_ACTION, "NActions");
		case Field::ActionName:
			return call(IFACE_ACTION, "GetName", g_variant_new("(i)", 0));
		case Field::Size:
			return call(IFACE_COLLECTION, "GetMatches", matches(SUBTREE_LIMIT));
		case Field::Tree:
			return call(IFACE_COLLECTION, "GetTree", treeQuery());
	}
}

void Walk::receive(Work w, Instant sent, mirror::Reply r) noexcept {
	--inFlight;
	if (!w.retry) --normalInFlight;
	if (oneOf(w.field, Field::Size, Field::Tree)) heavyInFlight = false;
	try {
		if (!error && !g_cancellable_is_cancelled(cancel)) {
			if (double took = elapsed(sent); took > slowest) {
				slowest = took;
				slowestField = w.field;
				slowestPath = *w.path;
			}
			reply(w, r);
			if (progress && (inFlight || !heap.empty() || !heavy.empty() || !retries.empty())) progress();
		}
	} catch (...) {
		error = std::current_exception();
	}
	pump();
	if (!inFlight) resume.resume();
}

void Walk::reply(Work w, const mirror::Reply& r) {
	auto& path = *w.path;
	auto& o = objects.at(path);
	auto f = w.field;
	if (f == Field::Size) {
		bool small = false;
		try {
			small = r && decode::children(r.body.get()).size() < SUBTREE_LIMIT;
		} catch (const mirror::Error&) {
		}
		o.awaitingTree = small;
		queue(path, small ? bit(Field::Tree) : BASE_BITS);
	} else if (f == Field::Tree) {
		tree(path, r.body.get());
	} else if (!r) {
		++errors;
		if (r.isTimeout()) {
			++timeouts;
			if (!w.retry) {
				w.retry = true;
				retries.push(w);
				return;
			}
		}
		if (r.isGone()) {
			o.gone = true;
			if (starts.contains(path) && std::find(gone.begin(), gone.end(), path) == gone.end())
				gone.push_back(path);
		}
	} else {
		try {
			if (f == Field::Children)
				children(path, r.body.get());
			else
				decodeInto(o, f, r.body.get());
		} catch (const mirror::Error&) {
			// A malformed optional property leaves only that field unavailable.
		}
		finish(o, f);
		followups(path);
		return;
	}
	finish(o, f);
}
void Walk::finish(Object& o, Field field) {
	bool was = o.complete();
	o.done |= bit(field);
	if (!was && o.complete()) ++complete;
}

// A group of new children can share one GetTree request through the
// existing parent. Otherwise query just their subtrees. For a full walk,
// choose GetTree only when the collection is small enough.
void Walk::children(const string& path, GVariant* body) {
	auto kids = decode::children(body);
	Strings own;
	Paths here;
	own.reserve(kids.size());
	for (auto& k : kids) {
		if (k.isNull()) continue;
		if (k.bus != client.appBus) {
			++foreign;
			continue;
		}
		if (objects.contains(k.path) || (kids.size() > 1 && !here.insert(k.path).second)) continue;
		own.push_back(std::move(k.path));
	}
	if (objects.size() + own.size() > maxObjects) {
		truncated = true;
		return;
	}
	auto& o = objects.at(path);
	auto novel = [&](const string& p) { return outer && !outer->objects.contains(p); };
	size_t fresh = outer ? std::count_if(own.begin(), own.end(), novel) : 0;
	bool throughParent = fresh >= PARENT_TREE_CHILDREN && fresh * 2 >= own.size();
	for (size_t i = 0; i < own.size(); ++i) {
		auto& c = own[i];
		if (novel(c)) {
			admit(c, path, o.key.child(i), throughParent ? 0 : bit(Field::Tree));
			objects.at(c).awaitingTree = true;
		} else if (subtrees && !outer) {
			admit(c, path, o.key.child(i), bit(Field::Size));
		} else if (reusable(c, path)) {
			reused.insert(c);
		} else {
			admit(c, path, o.key.child(i), BASE_BITS);
		}
	}
	if (throughParent) queue(path, bit(Field::Tree));
	o.children = std::move(own);
}

namespace {
struct Entry {
	string path, name, description;
	optional<string> parent, locale;
	Attributes attributes;
	optional<int32_t> childCount, characters, rows, columns, actions;
	optional<double> value;
	bool cell = false;
};

Attributes treeAttributes(GVariant* v) {
	Attributes result;
	if (!g_variant_is_of_type(v, G_VARIANT_TYPE("a{ss}")) &&
		!g_variant_is_of_type(v, G_VARIANT_TYPE("a{sv}")))
		return {};
	size_t count = g_variant_n_children(v);
	result.reserve(count);
	for (size_t i = 0; i < count; ++i) {
		auto pair = child(v, i);
		auto k = child(pair.get(), 0), value = child(pair.get(), 1);
		if (!g_variant_is_of_type(unwrap(value), G_VARIANT_TYPE_STRING)) return {};
		result.emplace_back(
			g_variant_get_string(k.get(), nullptr), g_variant_get_string(value.get(), nullptr));
	}
	std::sort(result.begin(), result.end());
	return result;
}

// Read children directly. Borrowed-string format specifiers force GLib to
// serialize whole property dictionaries before returning the first key.
vector<Entry> treeEntries(GVariant* body, const string& app) {
	vector<Entry> entries;
	if (!body || !g_variant_is_of_type(body, G_VARIANT_TYPE("(a((so)a{sv}))"))) return entries;
	auto list = child(body, 0);
	size_t count = g_variant_n_children(list.get());
	entries.reserve(count);
	for (size_t i = 0; i < count; ++i) {
		auto row = child(list.get(), i);
		auto ref = child(row.get(), 0);
		if (app != g_variant_get_string(child(ref.get(), 0).get(), nullptr)) continue;
		auto& e = entries.emplace_back();
		e.path = g_variant_get_string(child(ref.get(), 1).get(), nullptr);
		auto props = child(row.get(), 1);
		for (size_t j = 0, n = g_variant_n_children(props.get()); j < n; ++j) {
			auto pair = child(props.get(), j);
			auto key = child(pair.get(), 0);
			auto value = child(pair.get(), 1);
			auto* v = unwrap(value);
			string_view k(g_variant_get_string(key.get(), nullptr));
			if (k == "TableCell.Position")
				e.cell = true;
			else if (k == "Attributes")
				e.attributes = treeAttributes(v);
			else if (k == "Parent" && g_variant_is_of_type(v, G_VARIANT_TYPE("(so)"))) {
				if (app == g_variant_get_string(child(v, 0).get(), nullptr))
					e.parent = g_variant_get_string(child(v, 1).get(), nullptr);
			} else if (g_variant_is_of_type(v, G_VARIANT_TYPE_STRING)) {
				const char* s = g_variant_get_string(v, nullptr);
				if (k == "Name")
					e.name = s;
				else if (k == "Description")
					e.description = s;
				else if (k == "Locale")
					e.locale = s;
			} else if (auto n = variantNumber(v)) {
				if (k == "ChildCount")
					e.childCount = asInt(*n);
				else if (k == "Text.CharacterCount")
					e.characters = asInt(*n);
				else if (k == "Table.NRows")
					e.rows = asInt(*n);
				else if (k == "Table.NColumns")
					e.columns = asInt(*n);
				else if (k == "Value.CurrentValue")
					e.value = *n;
				else if (k == "Action.NActions")
					e.actions = asInt(*n);
			}
		}
	}
	return entries;
}

size_t utf16Length(const string& text) {
	size_t length = 0;
	for (unsigned char c : text)
		if ((c & 0xc0) != 0x80) length += 1 + (c >= 0xf0);
	return length;
}
} // namespace

// GetTree returns properties, not role or state. Complete each entry with
// individual calls, fetching text only if it cannot be inferred exactly.
void Walk::tree(const string& path, GVariant* body) {
	auto entries = treeEntries(body, client.appBus);
	if (entries.empty() || entries.front().path != path) {
		auto fallback = [&](const string& p) {
			if (auto* o = lookup(objects, p); o && o->awaitingTree) {
				o->awaitingTree = false;
				queue(p, BASE_BITS);
			}
		};
		fallback(path);
		if (auto* o = lookup(objects, path))
			for (auto& c : o->children)
				fallback(c);
		return;
	}
	Paths filled;
	vector<std::pair<Object*, int32_t>> embedded;
	for (auto& e : entries) {
		auto* found = lookup(objects, e.path);
		if (found) {
			if (!found->awaitingTree) continue;
		} else {
			if (!e.parent || !filled.contains(*e.parent)) continue;
			if (objects.size() >= maxObjects) {
				truncated = true;
				continue;
			}
			auto& parent = objects.at(*e.parent);
			found = &objects[e.path];
			found->parent = std::move(e.parent);
			found->key = parent.key.child(parent.children.size());
			parent.children.push_back(e.path);
		}
		auto& o = *found;
		o.awaitingTree = false;
		filled.insert(e.path);
		o.name = std::move(e.name);
		o.description = std::move(e.description);
		o.attributes = std::move(e.attributes);
		o.interfaces = ACCESSIBLE_BIT;
		o.partialInterfaces = true;
		if (e.characters) {
			auto chars = *e.characters;
			o.interfaces |= mirror::INTERFACE_TEXT_BIT;
			if (chars == 0)
				o.text = "";
			else if (chars > 0 && e.childCount == chars && utf16Length(o.name) != size_t(chars))
				embedded.emplace_back(&o, chars);
			else if (chars > 0 && e.childCount == 0 && o.attr("explicit-name") != "true" &&
				utf16Length(o.name) == size_t(chars))
				o.text = o.name;
			if (o.text) o.done |= bit(Field::Text);
		}
		if (e.rows && e.columns) {
			o.interfaces |= TABLE_BIT;
			o.table.emplace(*e.rows, *e.columns);
		}
		if (e.value) {
			o.interfaces |= VALUE_BIT;
			o.value = e.value;
			o.done |= bit(Field::Value);
		}
		if (e.cell) o.interfaces |= CELL_BIT;
		if (e.locale) {
			o.locale = std::move(e.locale);
			o.done |= bit(Field::Locale);
		}
		if (e.actions) {
			o.interfaces |= ACTION_BIT;
			o.nActions = e.actions;
			o.done |= bit(Field::Actions);
		}
		o.done |= bit(Field::Children) | bit(Field::Name) | bit(Field::Description) | bit(Field::Interfaces) |
			bit(Field::Attributes) | bit(Field::TableRows) | bit(Field::TableColumns);
		o.queued |= o.done;
	}
	for (auto [obj, chars] : embedded) {
		// A lying or stale child count must not turn into an arbitrary allocation.
		if (size_t(chars) != obj->children.size()) continue;
		bool leaf = std::any_of(obj->children.begin(), obj->children.end(), [&](const auto& c) {
			auto* child = lookup(objects, c);
			return child && child->mayBeTextLeaf();
		});
		if (leaf) continue;
		auto& text = obj->text.emplace();
		text.reserve(size_t(chars) * 3);
		for (int32_t i = 0; i < chars; ++i)
			text += "\uFFFC";
		obj->queued |= bit(Field::Text);
		obj->done |= bit(Field::Text);
	}
	for (auto& p : filled)
		queue(p, bit(Field::Role) | bit(Field::States));
}

bool Walk::reusable(const string& child, const string& parent) const {
	if (!outer || !outer->reuse || outer->dirty.contains(child)) return false;
	auto* c = lookup(outer->objects, child);
	auto* p = lookup(outer->objects, parent);
	return c && p && p->rendered && p->childReuse && c->rendered && !c->escalate && c->parent == parent;
}

const string* Walk::linkAncestor(const string& path) const {
	auto* p = &path;
	for (int i = 0; i < 4; ++i) {
		auto* obj = lookup(objects, *p);
		if ((!obj || !obj->parent) && outer) obj = lookup(outer->objects, *p);
		if (!obj || !obj->parent) break;
		p = &*obj->parent;
		auto* current = lookup(objects, *p);
		if (current && !current->known(Field::Role)) continue;
		if (!current && outer) current = lookup(outer->objects, *p);
		if (current && roleName(current->role) == "link") return p;
	}
	return nullptr;
}

namespace {
bool hasWords(const string& text) {
	for (auto* p = text.c_str(); *p; p = g_utf8_next_char(p)) {
		auto c = g_utf8_get_char(p);
		if (c != 0xfffc && !g_unichar_isspace(c) && c != 0x85 && c != 0xb) return true;
	}
	return false;
}
} // namespace

void Walk::followups(const string& path) {
	auto& o = objects.at(path);
	auto name = roleName(o.role);
	bool known = o.known(Field::Role);
	uint32_t more = 0;
	if (o.known(Field::Interfaces)) {
		auto i = o.interfaces;
		if (i & mirror::INTERFACE_TEXT_BIT) more |= bit(Field::Text);
		auto language = chromium ? Field::TextLanguage : Field::Locale;
		if (!(o.queued & bit(language)) && o.language().empty() && o.text && hasWords(*o.text))
			more |= bit(language);
		if ((i & ACTION_BIT) && known &&
			!oneOf(name, "link", "push button", "button", "check box", "radio button", "toggle button",
				"menu item", "check menu item", "radio menu item", "page tab", "slider", "document web",
				"entry", "password text", "combo box", "internal frame")) {
			more |= bit(Field::Actions);
			if (o.nActions > 0) more |= bit(Field::ActionName);
		}
		if (i & TABLE_BIT) more |= bit(Field::TableRows) | bit(Field::TableColumns);
		if ((i & CELL_BIT) ||
			(o.partialInterfaces && known && oneOf(name, "table cell", "column header", "row header")))
			more |= bit(Field::CellSpan) | bit(Field::ColumnHeaders) | bit(Field::RowHeaders);
		bool numeric =
			known && oneOf(name, "slider", "spin button", "progress bar", "level bar", "scroll bar", "dial");
		if (((i & VALUE_BIT) || (o.partialInterfaces && numeric)) && o.known(Field::Attributes) &&
			!o.attr("valuetext"))
			more |= bit(Field::Value);
	}
	if ((o.known(Field::States) && hasState(o.states, STATE_INVALID_ENTRY)) ||
		(o.known(Field::Attributes) && o.attr("details-from")))
		more |= bit(Field::Relations);
	if (known && o.known(Field::Attributes) && o.attr("explicit-name") == "true") {
		auto r = nvdaRole(o.role);
		if ((!nameRole(r) && !oneOf(r, ROLE_GRAPHIC, ROLE_STATICTEXT)) || r == ROLE_CHECKBOX ||
			name == "radio button")
			more |= bit(Field::Relations);
	}
	if (known) {
		bool action = o.known(Field::Interfaces) && (o.partialInterfaces || (o.interfaces & ACTION_BIT));
		if (name == "link" && !firstLink && o.known(Field::States) && hasState(o.states, ATSPI_FOCUSABLE) &&
			action)
			firstLink = path;
		if (o.known(Field::Name)) {
			if (name == "image" && o.name.empty()) {
				if (auto* ancestor = linkAncestor(path)) queue(*ancestor, bit(Field::LinkUri));
			}
			if (name == "link" &&
				(o.name.empty() ||
					(objects.size() <= 256 && o.known(Field::Interfaces) &&
						(o.partialInterfaces || (o.interfaces & LINK_BIT)))))
				more |= bit(Field::LinkUri);
		}
	}
	if (more & ~o.queued) queue(path, more);
}

} // namespace vbuf
