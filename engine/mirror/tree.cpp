#include "tree.hpp"
#include <algorithm>
#include <limits>
#include <unordered_map>

namespace mirror {
Node Node::fromItem(const decode::CacheItem& item, const std::string& bus) {
	Node n;
	if (item.parent.bus == bus && !item.parent.isNull()) n.parent = item.parent.path;
	n.indexInParent = item.indexInParent;
	n.childCount = item.childCount;
	n.role = item.role;
	n.name = item.name;
	n.description = item.description;
	n.states = item.states;
	n.interfaces = item.interfaces;
	return n;
}

Node* Tree::get(const std::string& path) {
	auto it = nodes.find(path);
	return it == nodes.end() ? nullptr : &it->second;
}
const Node* Tree::get(const std::string& path) const {
	auto it = nodes.find(path);
	return it == nodes.end() ? nullptr : &it->second;
}

Tree Tree::fromItems(const std::string& bus, const std::vector<decode::CacheItem>& items) {
	Tree t(bus, ROOT_PATH);
	std::map<std::string, std::vector<const decode::CacheItem*>> byParent;
	for (const auto& item : items) {
		if (item.object.bus != bus) continue;
		auto& node = t.nodes[item.object.path];
		node = Node::fromItem(item, bus);
		if (node.parent) byParent[*node.parent].push_back(&item);
	}
	for (auto& [path, kids] : byParent) {
		auto* parent = t.get(path);
		if (!parent) continue;
		// GetItems is unordered. Negative indices go last, in reply order.
		std::ranges::stable_sort(kids, {},
			[](const auto* item) { return item->indexInParent < 0 ? INT32_MAX : item->indexInParent; });
		for (auto* child : kids)
			parent->children.push_back(child->object.path);
	}
	return t;
}

Tree Tree::fromTreeEntries(
	const std::string& bus, const std::string& root, const std::vector<decode::TreeEntry>& entries) {
	Tree t(bus, root);
	for (const auto& entry : entries) {
		if (entry.object.bus != bus) continue;
		Node node;
		if (entry.parent && entry.parent->bus == bus && !entry.parent->isNull() && entry.object.path != root)
			node.parent = entry.parent->path;
		node.childCount = entry.childCount.value_or(-1);
		node.name = entry.name;
		node.description = entry.description;
		node.attributes = entry.attributes;
		t.nodes[entry.object.path] = std::move(node);
	}
	for (const auto& entry : entries) {
		if (entry.object.bus != bus) continue;
		const auto& parent = t.nodes.at(entry.object.path).parent;
		if (parent) {
			if (auto* p = t.get(*parent)) p->children.push_back(entry.object.path);
		}
	}
	t.renumberAll();
	return t;
}

void Tree::renumber(const std::string& parent) {
	auto* p = get(parent);
	if (!p) return;
	for (size_t i = 0; i < p->children.size(); ++i)
		if (auto* node = get(p->children[i])) node->indexInParent = static_cast<int32_t>(i);
}
void Tree::renumberAll() {
	for (const auto& [path, node] : nodes)
		renumber(path);
}

namespace {
Paths visit(const Tree& tree, const std::string& path, bool requireParent) {
	Paths seen;
	std::vector<const std::string*> stack{&path};
	while (!stack.empty()) {
		auto* current = stack.back();
		stack.pop_back();
		auto* node = tree.get(*current);
		if (!node || !seen.insert(*current).second) continue;
		for (const auto& child : node->children) {
			if (requireParent) {
				auto* kid = tree.get(child);
				if (!kid || kid->parent != *current) continue;
			}
			stack.push_back(&child);
		}
	}
	return seen;
}
} // namespace
Paths Tree::reachable() const {
	return visit(*this, root, false);
}
Paths Tree::subtree(const std::string& path) const {
	return visit(*this, path, true);
}
std::vector<std::string> Tree::ancestors(const std::string& path) const {
	std::vector<std::string> result;
	Paths seen{path};
	auto* n = get(path);
	while (n && n->parent && seen.insert(*n->parent).second) {
		auto* parent = get(*n->parent);
		if (!parent) break;
		result.push_back(*n->parent);
		n = parent;
	}
	return result;
}
size_t Tree::pruneUnreachable() {
	auto keep = reachable();
	return std::erase_if(nodes, [&](const auto& pair) { return !keep.contains(pair.first); });
}

std::vector<std::string> Tree::removeSubtree(std::string path) {
	auto* node = get(path);
	if (!node) return {};
	if (node->parent) {
		if (auto* p = get(*node->parent)) {
			std::erase(p->children, path);
			renumber(*node->parent);
		}
	}
	std::vector<std::string> removed, stack{std::move(path)};
	while (!stack.empty()) {
		auto item = nodes.extract(stack.back());
		stack.pop_back();
		if (!item) continue;
		// A stale listing cannot take an object from its current parent.
		for (auto& child : item.mapped().children) {
			auto* kid = get(child);
			if (kid && kid->parent == item.key()) stack.push_back(std::move(child));
		}
		removed.push_back(std::move(item.key()));
	}
	return removed;
}

ObjectSetComparison Tree::sameObjects(const Tree& other) const {
	size_t missing = 0;
	for (const auto& [key, node] : nodes)
		if (!other.nodes.contains(key)) ++missing;
	auto extra = other.nodes.size() - (nodes.size() - missing);
	return {!missing && !extra, missing, extra};
}

size_t TreeDiff::total() const {
	size_t count = missing + extra + parentWrong + childOrderWrong + indexWrong + roleWrong + nameWrong +
				   descriptionWrong + statesWrong + interfacesWrong + attributesWrong + textWrong;
	for (const auto& [key, n] : absent)
		count += n;
	return count;
}

TreeDiff diff(const Tree& reference, const Tree& other, Compared f) {
	TreeDiff d;
	d.referenceObjects = reference.nodes.size();
	d.otherObjects = other.nodes.size();
	auto note = [&](const std::string& kind, const std::string& path) {
		auto& samples = d.samples[kind];
		if (samples.size() < 5) samples.push_back(path);
	};
	// Build positions once. Searching a long sibling list for every child
	// would make comparisons of tables and lists quadratic.
	std::unordered_map<std::string_view, int32_t> indices;
	for (const auto& [parent, node] : reference.nodes)
		for (size_t i = 0; i < node.children.size(); ++i) {
			auto* child = reference.get(node.children[i]);
			if (child && child->parent == parent) indices.emplace(node.children[i], static_cast<int32_t>(i));
		}
	for (const auto& [path, r] : reference.nodes) {
		auto* o = other.get(path);
		if (!o) {
			++d.missing;
			note("missing", path);
			continue;
		}
		if (r.parent != o->parent) {
			++d.parentWrong;
			note("parent_wrong", path);
		}
		if (r.children != o->children) {
			++d.childOrderWrong;
			note("child_order_wrong", path);
		}
		if (auto i = indices.find(path); i != indices.end() && o->indexInParent != i->second) {
			++d.indexWrong;
			note("index_wrong", path);
		}
		auto compare = [&](bool on, const char* field, const auto& a, const auto& b, size_t& count,
						   bool optional = false) {
			if (!on || (optional && !a && !b)) return false;
			if (!a || !b) {
				++d.absent[field];
				note(std::string(field) + "_absent", path);
				return false;
			}
			if (a == b) return false;
			++count;
			note(std::string(field) + "_wrong", path);
			return true;
		};
		compare(f.role, "role", r.role, o->role, d.roleWrong);
		compare(f.name, "name", r.name, o->name, d.nameWrong);
		compare(f.description, "description", r.description, o->description, d.descriptionWrong);
		compare(f.interfaces, "interfaces", r.interfaces, o->interfaces, d.interfacesWrong);
		compare(f.attributes, "attributes", r.attributes, o->attributes, d.attributesWrong);
		compare(f.text, "text", r.text, o->text, d.textWrong, true);
		if (compare(f.states, "states", r.states, o->states, d.statesWrong))
			for (uint32_t bit = 0; bit < 64; ++bit)
				if (hasState(*r.states, bit) != hasState(*o->states, bit))
					++d.stateBitsWrong[std::string(stateName(bit))];
	}
	for (const auto& [path, node] : other.nodes)
		if (!reference.nodes.contains(path)) {
			++d.extra;
			note("extra", path);
		}
	return d;
}
} // namespace mirror
