#pragma once

#include "mirror.hpp"
#include "tables.hpp"

#include <algorithm>
#include <array>
#include <charconv>
#include <compare>
#include <cstdint>
#include <list>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace vbuf {
using std::optional;
using std::string;
using std::string_view;
using std::vector;
using Strings = vector<string>;
using Paths = std::unordered_set<string>;
using Ids = std::unordered_set<int32_t>;
using Words = std::u16string;
using mirror::Attributes;
using mirror::hasState;
using mirror::States;
using mirror::decode::ObjRef;

enum class Field {
	Children,
	Role,
	States,
	Name,
	Description,
	Interfaces,
	Attributes,
	Text,
	TableRows,
	TableColumns,
	CellSpan,
	ColumnHeaders,
	RowHeaders,
	Value,
	Relations,
	LinkUri,
	Locale,
	TextLanguage,
	Actions,
	ActionName,
	Size,
	Tree
};
constexpr uint32_t bit(Field f) {
	return 1u << static_cast<unsigned>(f);
}
constexpr uint32_t BASE_BITS = bit(Field::Text) - 1;
inline string_view roleName(uint32_t role) {
	return role < std::size(ROLE_NAMES) ? ROLE_NAMES[role] : "";
}
inline uint32_t nvdaRole(uint32_t role) {
	return role < std::size(NVDA_ROLES) ? NVDA_ROLES[role] : ROLE_UNKNOWN;
}
template <typename T, typename... U> bool oneOf(const T& value, const U&... options) {
	return ((value == options) || ...);
}
inline bool nameRole(uint32_t role) {
	return oneOf(role, ROLE_LINK, ROLE_BUTTON, ROLE_TOGGLEBUTTON, ROLE_MENUITEM, ROLE_HEADING, ROLE_TAB,
		ROLE_MENUBUTTON);
}
inline bool isDocUrl(string_view key) {
	return oneOf(key, "DocURL", "URI");
}
// Chromium may report the process locale even when the page marks a different language.
inline string_view pageLanguage(string_view locale) {
	if (oneOf(locale, "C", "POSIX", "x", "X") || locale.find_first_of("._@") != string_view::npos ||
		locale.starts_with("x-") || locale.starts_with("X-")) {
		return {};
	}
	return locale;
}

struct Context {
	optional<int32_t> tableId;
	bool inLink = false, ignoreUnlabelledGraphics = false, noReuse = false;
};

// The heap prioritizes early content for progressive rendering. Beyond this
// prefix, reuse the parent's key to avoid quadratic memory on deep chains.
// The renderer follows the actual child lists, independently of these keys.
struct Key {
	static constexpr size_t MAX_PREFIX = 128;
	std::shared_ptr<const vector<uint32_t>> data;
	const vector<uint32_t>& get() const {
		static const vector<uint32_t> empty;
		return data ? *data : empty;
	}
	Key child(uint32_t n) const {
		if (get().size() >= MAX_PREFIX) return *this;
		auto v = std::make_shared<vector<uint32_t>>();
		v->reserve(get().size() + 1);
		v->insert(v->end(), get().begin(), get().end());
		v->push_back(n);
		return {std::move(v)};
	}
	auto operator<=>(const Key& other) const { return get() <=> other.get(); }
	bool operator==(const Key& other) const { return get() == other.get(); }
};

struct Object {
	optional<string> parent;
	Strings children;
	uint32_t role = 0;
	States states{};
	string name, description;
	uint32_t interfaces = 0;
	Attributes attributes;
	optional<string> text;
	optional<std::pair<int32_t, int32_t>> table;
	optional<std::array<int32_t, 4>> cell;
	Strings columnHeaders, rowHeaders;
	optional<double> value;
	bool labelVisible = false;
	optional<string> linkUri, locale;
	optional<int32_t> nActions;
	optional<string> action;
	Strings errorTargets;
	bool hasDetails = false;
	Key key;
	uint32_t queued = 0, done = 0;
	bool gone = false, rendered = false, childReuse = false, escalate = false;
	Context childCtx;
	bool partialInterfaces = false, awaitingTree = false;

	string_view language() const { return locale ? pageLanguage(*locale) : string_view{}; }
	optional<string_view> attr(string_view key) const {
		for (auto& [k, v] : attributes)
			if (k == key) return v;
		return {};
	}
	bool complete() const { return !(queued & ~done) && (done & BASE_BITS) == BASE_BITS; }
	bool known(Field f) const { return done & bit(f); }
	// In Chromium the text of these children already occurs in the parent text.
	// Firefox also uses static objects for missing images, which must be kept.
	bool isTextLeaf() const { return roleName(role) == "static" && children.empty() && attr("tag") != "img"; }
	bool mayBeTextLeaf() const { return children.empty() && !attr("tag"); }
};
using Objects = std::unordered_map<string, Object>;
template <typename Map, typename K> auto lookup(Map& map, const K& key) {
	auto it = map.find(key);
	return it == map.end() ? nullptr : &it->second;
}

// WebKitGTK exposes UUIDs instead of numeric AT-SPI paths. Scope their IDs to
// documents, retaining only a bounded LRU for paths looked up outside a render.
class NamedPaths {
	struct Entry {
		string path;
		size_t references = 0;
		std::list<int32_t>::iterator position;
	};
	std::mutex mutex;
	std::unordered_map<string, int32_t> ids;
	std::unordered_map<int32_t, Entry> entries;
	std::unordered_map<uint64_t, Ids> documents;
	std::list<int32_t> unscoped;
	int32_t next = -2;
	size_t limit;

	int32_t allocate();
	void drop(int32_t id);

  public:
	explicit NamedPaths(size_t limit = 4096) : limit(std::max<size_t>(1, limit)) {}
	int32_t id(const string& path, optional<uint64_t> doc = {});
	optional<string> path(int32_t id);
	void cloneDoc(uint64_t from, uint64_t to);
	void pruneDoc(uint64_t doc, const Ids& keep = {});
	void detachDocPaths(uint64_t doc, const Strings& paths, const Ids& keep);
	void clear();
};

extern NamedPaths named;
bool isNamedPath(string_view path);
optional<int32_t> idOf(const string& path, optional<uint64_t> doc = {}, Ids* used = nullptr);

} // namespace vbuf
