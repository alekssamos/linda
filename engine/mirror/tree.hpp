#pragma once

#include "mirror.hpp"
#include <map>
#include <unordered_set>

namespace mirror {
// Empty optionals mean that the field was not requested or its call
// failed. Never confuse that with a known empty value.
struct Node {
	std::optional<std::string> parent;
	std::vector<std::string> children;
	// Only a complete fetch clears this. childCount retains the reported
	// size plus additions and removals seen since the last complete list.
	bool childrenUnknown = false;
	int32_t indexInParent = 0;
	int32_t childCount = 0;
	std::optional<uint32_t> role;
	std::optional<std::string> name;
	std::optional<std::string> description;
	std::optional<States> states;
	std::optional<uint32_t> interfaces;
	std::optional<Attributes> attributes;
	std::optional<std::string> text;
	static Node fromItem(const decode::CacheItem& item, const std::string& bus);
	bool operator==(const Node&) const = default;
};

struct ObjectSetComparison {
	bool equal = true;
	size_t missing = 0, extra = 0;
};

using Paths = std::unordered_set<std::string>;
struct Tree {
	std::string bus, root;
	std::map<std::string, Node> nodes;

	Tree() = default;
	Tree(std::string bus, std::string root) : bus(std::move(bus)), root(std::move(root)) {}
	static Tree fromItems(const std::string& bus, const std::vector<decode::CacheItem>& items);
	static Tree fromTreeEntries(
		const std::string& bus, const std::string& root, const std::vector<decode::TreeEntry>& entries);
	Node* get(const std::string& path);
	const Node* get(const std::string& path) const;
	void renumber(const std::string& parent);
	void renumberAll();
	Paths reachable() const;
	Paths subtree(const std::string& path) const;
	std::vector<std::string> ancestors(const std::string& path) const;
	size_t pruneUnreachable();
	std::vector<std::string> removeSubtree(std::string path);
	ObjectSetComparison sameObjects(const Tree& other) const;
};

using Counts = std::map<std::string, size_t>;
struct TreeDiff {
	size_t referenceObjects = 0, otherObjects = 0, missing = 0, extra = 0;
	size_t parentWrong = 0, childOrderWrong = 0, indexWrong = 0, roleWrong = 0, nameWrong = 0;
	size_t descriptionWrong = 0, statesWrong = 0, interfacesWrong = 0, attributesWrong = 0, textWrong = 0;
	Counts absent, stateBitsWrong;
	std::map<std::string, std::vector<std::string>> samples;
	size_t total() const;
};

struct Compared {
	bool role = true, name = true, description = true, states = true, interfaces = true, attributes = true,
		 text = true;
	static constexpr Compared all() { return {}; }
	static constexpr Compared item() { return {true, true, true, true, true, false, false}; }
	static constexpr Compared tree() { return {false, true, true, false, false, true, false}; }
};

TreeDiff diff(const Tree& reference, const Tree& other, Compared fields);
} // namespace mirror
