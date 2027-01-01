#include "mirror.hpp"

#include <algorithm>
#include <map>

namespace mirror {
namespace {
// AT-SPI enum order and ATK's spelling of the state-changed minor.

constexpr std::string_view STATE_NAMES[] = {
	"invalid",
	"active",
	"armed",
	"busy",
	"checked",
	"collapsed",
	"defunct",
	"editable",
	"enabled",
	"expandable",
	"expanded",
	"focusable",
	"focused",
	"has-tooltip",
	"horizontal",
	"iconified",
	"modal",
	"multi-line",
	"multiselectable",
	"opaque",
	"pressed",
	"resizable",
	"selectable",
	"selected",
	"sensitive",
	"showing",
	"single-line",
	"stale",
	"transient",
	"vertical",
	"visible",
	"manages-descendants",
	"indeterminate",
	"required",
	"truncated",
	"animated",
	"invalid-entry",
	"supports-autocompletion",
	"selectable-text",
	"is-default",
	"visited",
	"checkable",
	"has-popup",
	"read-only",
};
constexpr std::string_view INTERFACE_NAMES[] = {
	"org.a11y.atspi.Accessible",
	"org.a11y.atspi.Action",
	"org.a11y.atspi.Application",
	"org.a11y.atspi.Collection",
	"org.a11y.atspi.Component",
	"org.a11y.atspi.Document",
	"org.a11y.atspi.EditableText",
	"org.a11y.atspi.Hyperlink",
	"org.a11y.atspi.Hypertext",
	"org.a11y.atspi.Image",
	"org.a11y.atspi.Selection",
	"org.a11y.atspi.Table",
	"org.a11y.atspi.TableCell",
	"org.a11y.atspi.Text",
	"org.a11y.atspi.Value",
	"org.a11y.atspi.Socket",
	"org.a11y.atspi.StreamableContent",
	"org.a11y.atspi.Cache",
};
uint32_t bitForInterface(std::string_view name) {
	auto it = std::ranges::find(INTERFACE_NAMES, name);
	return it == std::end(INTERFACE_NAMES) ? 0u : (1u << (it - std::begin(INTERFACE_NAMES)));
}
} // namespace

std::optional<uint32_t> stateFromName(std::string_view name) {
	if (name == "default") name = "is-default";
	auto it = std::ranges::find(STATE_NAMES, name);
	if (it == std::end(STATE_NAMES)) return std::nullopt;
	return static_cast<uint32_t>(it - std::begin(STATE_NAMES));
}
std::string_view stateName(uint32_t bit) {
	return bit < std::size(STATE_NAMES) ? STATE_NAMES[bit] : "unknown";
}
bool hasState(States states, uint32_t bit) {
	return bit < 64 && (states[bit / 32] & (1u << (bit % 32)));
}
void setState(States& states, uint32_t bit, bool on) {
	if (bit >= 64) return;
	auto mask = 1u << (bit % 32);
	if (on)
		states[bit / 32] |= mask;
	else
		states[bit / 32] &= ~mask;
}
uint32_t interfaceBits(const std::vector<std::string_view>& names) {
	uint32_t bits = 0;
	for (auto name : names)
		bits |= bitForInterface(name);
	return bits;
}

namespace decode {
namespace {
using Value = std::unique_ptr<GVariant, decltype(&g_variant_unref)>;
Value child(GVariant* value, size_t i) {
	return Value(g_variant_get_child_value(value, i), g_variant_unref);
}
Value unwrap(Value v) {
	while (g_variant_is_of_type(v.get(), G_VARIANT_TYPE_VARIANT))
		v.reset(g_variant_get_variant(v.get()));
	return v;
}
bool is(GVariant* v, const char* type) {
	return v && g_variant_is_of_type(v, G_VARIANT_TYPE(type));
}

[[noreturn]] void malformed(GVariant* body, const std::string& expected) {
	std::string signature = body ? g_variant_get_type_string(body) : "";
	if (signature.starts_with('(') && signature.ends_with(')'))
		signature = signature.substr(1, signature.size() - 2);
	Failure f{FailureKind::Undecodable, {}, {}, expected, signature};
	throw Error(f.describe(), f);
}
Value single(GVariant* body, const char* type) {
	if (!is(body, type)) malformed(body, std::string(type + 1, std::char_traits<char>::length(type) - 2));
	return child(body, 0);
}

// Read leaf values directly. Borrowed strings in a g_variant_get format
// force GVariant to serialise the surrounding container first.
ObjRef asRef(GVariant* value) {
	return {g_variant_get_string(child(value, 0).get(), nullptr),
		g_variant_get_string(child(value, 1).get(), nullptr)};
}
States asStates(GVariant* value) {
	gsize n;
	auto words = static_cast<const uint32_t*>(g_variant_get_fixed_array(value, &n, sizeof(uint32_t)));
	return {n ? words[0] : 0, n > 1 ? words[1] : 0};
}
uint32_t asInterfaces(GVariant* value) {
	uint32_t bits = 0;
	auto count = g_variant_n_children(value);
	for (size_t i = 0; i < count; ++i)
		bits |= bitForInterface(g_variant_get_string(child(value, i).get(), nullptr));
	return bits;
}
std::optional<int64_t> asInt(GVariant* value) {
	switch (g_variant_classify(value)) {
		case G_VARIANT_CLASS_INT16:
			return g_variant_get_int16(value);
		case G_VARIANT_CLASS_UINT16:
			return g_variant_get_uint16(value);
		case G_VARIANT_CLASS_INT32:
			return g_variant_get_int32(value);
		case G_VARIANT_CLASS_UINT32:
			return g_variant_get_uint32(value);
		case G_VARIANT_CLASS_INT64:
			return g_variant_get_int64(value);
		case G_VARIANT_CLASS_BYTE:
			return g_variant_get_byte(value);
		default:
			return std::nullopt;
	}
}

CacheItem asItem(GVariant* v) {
	CacheItem item;
	item.object = asRef(child(v, 0).get());
	item.app = asRef(child(v, 1).get());
	item.parent = asRef(child(v, 2).get());
	item.indexInParent = g_variant_get_int32(child(v, 3).get());
	item.childCount = g_variant_get_int32(child(v, 4).get());
	item.interfaces = asInterfaces(child(v, 5).get());
	item.name = g_variant_get_string(child(v, 6).get(), nullptr);
	item.role = g_variant_get_uint32(child(v, 7).get());
	item.description = g_variant_get_string(child(v, 8).get(), nullptr);
	item.states = asStates(child(v, 9).get());
	return item;
}

std::optional<Attributes> asAttributes(GVariant* dict) {
	if (!is(dict, "a{?*}")) return {};
	Attributes result;
	auto count = g_variant_n_children(dict);
	result.reserve(count);
	for (size_t i = 0; i < count; ++i) {
		auto pair = child(dict, i);
		auto key = unwrap(child(pair.get(), 0));
		auto val = unwrap(child(pair.get(), 1));
		if (!is(key.get(), "s") || !is(val.get(), "s")) return {};
		result.emplace_back(
			g_variant_get_string(key.get(), nullptr), g_variant_get_string(val.get(), nullptr));
	}
	std::ranges::sort(result);
	return result;
}

TreeEntry asEntry(GVariant* v) {
	TreeEntry entry;
	entry.object = asRef(child(v, 0).get());
	auto props = child(v, 1);
	auto n = g_variant_n_children(props.get());
	for (size_t i = 0; i < n; ++i) {
		auto pair = child(props.get(), i);
		auto key = child(pair.get(), 0);
		std::string_view name = g_variant_get_string(key.get(), nullptr);
		auto value = unwrap(child(pair.get(), 1));
		auto* raw = value.get();
		if (name == "Parent" && is(raw, "(so)"))
			entry.parent = asRef(raw);
		else if (name == "Name" && is(raw, "s"))
			entry.name = g_variant_get_string(raw, nullptr);
		else if (name == "Description" && is(raw, "s"))
			entry.description = g_variant_get_string(raw, nullptr);
		else if (name == "Attributes")
			entry.attributes = asAttributes(raw);
		else if (name == "ChildCount") {
			if (auto count = asInt(raw); count && std::in_range<int32_t>(*count))
				entry.childCount = static_cast<int32_t>(*count);
		}
	}
	return entry;
}

template <class T> std::vector<T> array(Value value, T (*decode)(GVariant*)) {
	auto n = g_variant_n_children(value.get());
	std::vector<T> result;
	result.reserve(n);
	for (size_t i = 0; i < n; ++i)
		result.push_back(decode(child(value.get(), i).get()));
	return result;
}
} // namespace

std::vector<ObjRef> children(GVariant* body) {
	return array(single(body, "(a(so))"), asRef);
}
uint32_t role(GVariant* body) {
	return g_variant_get_uint32(single(body, "(u)").get());
}
States states(GVariant* body) {
	return asStates(single(body, "(au)").get());
}
uint32_t interfaces(GVariant* body) {
	return asInterfaces(single(body, "(as)").get());
}
Attributes attributes(GVariant* body) {
	auto dict = single(body, "(a{ss})");
	std::map<std::string, std::string> sorted;
	auto count = g_variant_n_children(dict.get());
	for (size_t i = 0; i < count; ++i) {
		auto pair = child(dict.get(), i);
		sorted[g_variant_get_string(child(pair.get(), 0).get(), nullptr)] =
			g_variant_get_string(child(pair.get(), 1).get(), nullptr);
	}
	return {sorted.begin(), sorted.end()};
}
std::string string(GVariant* body) {
	return g_variant_get_string(single(body, "(s)").get(), nullptr);
}
std::string stringProperty(GVariant* body) {
	auto value = unwrap(single(body, "(v)"));
	if (!is(value.get(), "s")) malformed(body, "v holding s");
	return g_variant_get_string(value.get(), nullptr);
}
ObjRef objRef(GVariant* body) {
	return asRef(single(body, "((so))").get());
}
ObjRef refProperty(GVariant* body) {
	auto value = unwrap(single(body, "(v)"));
	if (!is(value.get(), "(so)")) malformed(body, "v holding (so)");
	return asRef(value.get());
}
std::vector<CacheItem> items(GVariant* body) {
	return array(single(body, "(a((so)(so)(so)iiassusau))"), asItem);
}
CacheItem addAccessible(GVariant* body) {
	return asItem(single(body, "(((so)(so)(so)iiassusau))").get());
}
ObjRef removeAccessible(GVariant* body) {
	return objRef(body);
}
std::vector<TreeEntry> tree(GVariant* body) {
	return array(single(body, "(a((so)a{sv}))"), asEntry);
}
std::optional<Event> event(const std::string& sender, const std::string& path, const std::string& iface,
	const std::string& member, GVariant* body) {
	if (!iface.starts_with(EVENT_PREFIX)) return std::nullopt;
	if (!is(body, "(siiva{sv})") && !is(body, "(siiv(so))")) malformed(body, "siiva{sv} or siiv(so)");
	Event ev;
	ev.sender = sender;
	ev.path = path;
	ev.eventClass = iface.substr(sizeof(EVENT_PREFIX) - 1);
	ev.member = member;
	ev.minor = g_variant_get_string(child(body, 0).get(), nullptr);
	if (auto index = ev.minor.find('/'); index != std::string::npos) ev.minor[index] = ':';
	ev.detail1 = g_variant_get_int32(child(body, 1).get());
	ev.detail2 = g_variant_get_int32(child(body, 2).get());
	auto value = unwrap(child(body, 3));
	if (is(value.get(), "(so)"))
		ev.any = asRef(value.get());
	else if (is(value.get(), "s"))
		ev.any = g_variant_get_string(value.get(), nullptr);
	else if (auto i = asInt(value.get()))
		ev.any = *i;
	return ev;
}
} // namespace decode
} // namespace mirror
