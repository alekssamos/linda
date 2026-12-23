#pragma once

#include "tree.hpp"
#include <unordered_map>

namespace mirror::fetch {
enum class Field { Children, Role, States, Name, Description, Interfaces, Attributes, Text };
struct Method {
	const char* label;
	const char* iface;
	const char* member;
	const char* signature;
};
Method method(Field field);

struct CallFailure {
	std::string app, path, interface, member;
	Failure kind;
};
struct WalkFields {
	bool data = true, attributes = true, text = true;
	static constexpr WalkFields all() { return {}; }
	static constexpr WalkFields item() { return {true, false, false}; }
	static constexpr WalkFields structure() { return {false, false, false}; }
	bool asksFor(Field field) const;
};
struct WalkLimits {
	size_t maxObjects;
	Milliseconds maxTime;
};
inline constexpr size_t MAX_FAILURES_KEPT = 64;
struct SupplementResult {
	Counts errors;
	std::vector<CallFailure> failures;
	size_t failuresNotKept = 0;
	std::unordered_map<std::string, std::map<Field, Failure>> failed;
	const Failure* failure(const std::string& path, Field field) const;
	void record(const Client& client, const std::string& path, Field field, Failure kind);
};
struct WalkResult : SupplementResult {
	Tree tree;
	WalkFields fields;
	bool truncated = false;
	size_t foreignChildren = 0;
	WalkResult(Tree tree, WalkFields fields) : tree(std::move(tree)), fields(fields) {}
};
using Known = std::function<const decode::CacheItem*(const std::string& path)>;
WalkResult walk(const Client& client, const std::string& root, size_t window, WalkFields fields,
	const Known& known, WalkLimits limits);
SupplementResult supplement(const Client& client, Tree& tree, size_t window, WalkFields fields);
std::vector<decode::CacheItem> getItems(const Client& client);
Variant getTreeArguments(const std::vector<const char*>& properties);
std::vector<decode::TreeEntry> getTree(
	const Client& client, const std::string& root, const std::vector<const char*>& properties);
} // namespace mirror::fetch
