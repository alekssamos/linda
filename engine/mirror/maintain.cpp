#include "maintain.hpp"

#include <algorithm>
#include <limits>

namespace mirror {
using enum Operation;
using fetch::Field;

namespace {
void counted(Node& node, int32_t by) {
	node.childCount = node.childrenUnknown ? static_cast<int32_t>(std::clamp<int64_t>(
												 static_cast<int64_t>(node.childCount) + by, 0, INT32_MAX))
										   : static_cast<int32_t>(node.children.size());
}

// Resolve a UTF-16 boundary in UTF-8 bytes. Reject offsets that split a
// surrogate pair, so an invalid event cannot damage previously held text.
std::optional<size_t> boundary(std::string_view text, size_t units) {
	size_t at = 0;
	while (units && at < text.size()) {
		auto c = g_utf8_get_char_validated(text.data() + at, static_cast<gssize>(text.size() - at));
		if (c == static_cast<gunichar>(-1) || c == static_cast<gunichar>(-2)) return {};
		size_t width = c > 0xffff ? 2 : 1;
		if (width > units) return {};
		units -= width;
		at += static_cast<size_t>(g_unichar_to_utf8(c, nullptr));
	}
	if (units) return {};
	return at;
}
} // namespace

bool patchText(
	std::string& text, std::string_view kind, int32_t offset, int32_t length, const std::string& changed) {
	if (offset < 0 || length < 0 ||
		!g_utf8_validate(changed.data(), static_cast<gssize>(changed.size()), nullptr))
		return false;
	auto position = boundary(text, static_cast<size_t>(offset));
	if (!position) return false;
	if (kind == "insert") {
		text.insert(*position, changed);
		return true;
	}
	if (kind != "delete") return false;
	auto tail = std::string_view(text).substr(*position);
	auto size = boundary(tail, static_cast<size_t>(length));
	if (!size || (!changed.empty() && tail.substr(0, *size) != changed)) return false;
	text.erase(*position, *size);
	return true;
}

const char* Repair::kind() const {
	switch (operation) {
		case RefetchChildren:
			return "refetch_children";
		case FetchSubtree:
			return "fetch_subtree";
		case RefetchText:
			return "refetch_text";
		case RefetchAttributes:
			return "refetch_attributes";
		case Locate:
			return "locate";
	}
	throw std::logic_error("unknown repair");
}

Mirror::Mirror(Tree t, Limits limits) : tree(std::move(t)), limits(limits) {
	for (const auto& [path, node] : tree.nodes)
		if (node.text) textFetched.insert(path);
}
void Mirror::startBatch() {
	++batch;
	textFetchedBefore = std::exchange(textFetched, {});
	stats.pooledItemsDropped += std::erase_if(pool, [&](const auto& item) {
		return tree.nodes.contains(item.first) || batch - item.second.batch > limits.poolBatches;
	});
}
const decode::CacheItem* Mirror::pooled(const std::string& path) const {
	auto it = pool.find(path);
	return it == pool.end() ? nullptr : &it->second.item;
}
void Mirror::retryLater(const Repair& r) {
	if (r.operation == Locate || !tree.nodes.contains(r.path)) return;
	auto& count = tries[r.path][r.operation];
	if (count >= limits.maxTries) {
		++stats.retriesGivenUp;
		givenUp[r.path].insert(r);
		return;
	}
	++count;
	++stats.retriesScheduled;
	retry.insert(r);
}
Repairs Mirror::dueRetries() {
	Repairs out;
	while (out.size() < limits.maxRetriesPerBatch && !retry.empty()) {
		auto r = retry.extract(retry.begin());
		if (tree.nodes.contains(r.value().path)) out.push_back(std::move(r.value()));
	}
	return out;
}
void Mirror::succeeded(const Repair& r) {
	if (auto i = tries.find(r.path); i != tries.end()) {
		i->second.erase(r.operation);
		if (i->second.empty()) tries.erase(i);
	}
	if (auto i = givenUp.find(r.path); i != givenUp.end()) {
		i->second.erase(r);
		if (i->second.empty()) givenUp.erase(i);
	}
	retry.erase(r);
}
void Mirror::revive(const std::string& path, Repairs& out) {
	tries.erase(path);
	if (auto node = givenUp.extract(path)) {
		for (const auto& r : node.mapped()) {
			++stats.retriesRevived;
			request(out, r);
		}
	}
}
void Mirror::countSignal(const std::string& key) {
	auto& signals = stats.signals;
	++signals[signals.size() < limits.maxSignalKinds || signals.contains(key) ? key : "other"];
}
void Mirror::request(Repairs& out, Repair repair) {
	++stats.repairsRequested[repair.kind()];
	out.push_back(std::move(repair));
}
void Mirror::applyAddAccessible(decode::CacheItem item) {
	countSignal("Cache.AddAccessible");
	if (item.object.bus != tree.bus) return;
	auto path = item.object.path;
	if (auto* node = tree.get(path)) {
		node->role = item.role;
		node->name = std::move(item.name);
		node->description = std::move(item.description);
		node->states = item.states;
		node->interfaces = item.interfaces;
		++stats.addAccessibleUpdatedExisting;
		pool.erase(path);
		return;
	}
	if (pool.size() >= limits.maxPooled && !pool.contains(path)) {
		++stats.addAccessiblePoolFull;
		return;
	}
	++stats.addAccessiblePooled;
	pool.insert_or_assign(std::move(path), Pooled{std::move(item), batch});
}
void Mirror::applyRemoveAccessible(const decode::ObjRef& object) {
	countSignal("Cache.RemoveAccessible");
	if (object.bus == tree.bus) pool.erase(object.path);
	if (object.bus != tree.bus || !tree.nodes.contains(object.path)) {
		++stats.removeHintsForUnknownObjects;
		return;
	}
	++stats.removeHintsApplied;
	dropSubtree(object.path);
}
void Mirror::dropSubtree(const std::string& path) {
	forgetRemoved(tree.removeSubtree(path));
}
void Mirror::forgetRemoved(const std::vector<std::string>& paths) {
	stats.objectsDroppedWithSubtrees += paths.size();
	for (const auto& path : paths) {
		pool.erase(path);
		textFetched.erase(path);
		textFetchedBefore.erase(path);
		tries.erase(path);
		givenUp.erase(path);
	}
	if (!retry.empty()) {
		Paths gone(paths.begin(), paths.end());
		std::erase_if(retry, [&](const auto& r) { return gone.contains(r.path); });
	}
}
bool Mirror::admit(const std::string& path, const std::string& parent, Repairs& out) {
	if (isFull()) {
		++stats.objectsRefusedMirrorFull;
		return false;
	}
	Node n;
	if (auto* item = pooled(path)) {
		++stats.childrenAddedWithPooledData;
		n = Node::fromItem(*item, tree.bus);
	}
	n.parent = parent;
	n.childrenUnknown = true;
	tree.nodes[path] = std::move(n);
	request(out, {FetchSubtree, path});
	return true;
}
Repairs Mirror::applyEvent(const decode::Event& e) {
	Repairs out;
	if (e.sender != tree.bus) return out;
	countSignal(e.eventClass + "." + e.member + ":" + std::string(e.minorKind()));
	bool changes = !(e.member == "PropertyChange" && e.minor == "accessible-parent");
	if (changes && pool.erase(e.path)) ++stats.pooledItemsSuperseded;
	auto* n = tree.get(e.path);
	if (!n) {
		++stats.eventsForUnknownObjects;
		request(out, {Locate, e.path});
		return out;
	}
	if (changes) revive(e.path, out);
	if (e.eventClass == "Object" && e.member == "ChildrenChanged")
		childrenChanged(e, out);
	else if (e.eventClass == "Object" && e.member == "StateChanged") {
		if (auto bit = stateFromName(e.minor)) {
			if (*bit == STATE_DEFUNCT && e.detail1) {
				++stats.defunctApplied;
				dropSubtree(e.path);
			} else {
				if (!n->states) n->states = States{};
				setState(*n->states, *bit, e.detail1 != 0);
				++stats.statesApplied;
				request(out, {RefetchAttributes, e.path});
			}
		}
	} else if (e.eventClass == "Object" && e.member == "PropertyChange") {
		auto* s = std::get_if<std::string>(&e.any);
		auto* role = std::get_if<int64_t>(&e.any);
		if (e.minor == "accessible-name" && s) {
			n->name = *s;
			++stats.namesApplied;
		} else if (e.minor == "accessible-description" && s) {
			n->description = *s;
			++stats.descriptionsApplied;
		} else if (e.minor == "accessible-role" && role) {
			if (std::in_range<uint32_t>(*role))
				n->role = static_cast<uint32_t>(*role);
			else
				n->role.reset();
			++stats.rolesApplied;
		}
		if (e.minor == "accessible-name" || e.minor == "accessible-description" ||
			e.minor == "accessible-role")
			request(out, {RefetchAttributes, e.path});
	} else if (e.eventClass == "Object" && e.member == "TextChanged")
		textChanged(e, out);
	else if (e.eventClass == "Document" && (e.member == "LoadComplete" || e.member == "Reload")) {
		++stats.documentsWalkedOnLoad;
		request(out, {FetchSubtree, e.path});
	}
	return out;
}

void Mirror::childrenChanged(const decode::Event& e, Repairs& out) {
	const auto& parent = e.path;
	auto* object = std::get_if<decode::ObjRef>(&e.any);
	if (!object || object->bus != tree.bus || object->isNull()) {
		request(out, {RefetchChildren, parent});
		return;
	}
	const auto& child = object->path;
	auto* n = tree.get(child);
	auto& p = tree.nodes.at(parent);
	if (e.minorKind() == "add") {
		if (n) {
			++stats.childrenAddAlreadyPresent;
			if (n->parent != parent) request(out, {RefetchChildren, parent});
			return;
		}
		if (e.detail1 < 0 || static_cast<size_t>(e.detail1) > p.children.size()) {
			++stats.childrenAddIndexDidNotFit;
			request(out, {RefetchChildren, parent});
			return;
		}
		++stats.childrenAddedAtIndex;
		if (!admit(child, parent, out)) {
			p.childrenUnknown = true;
			return;
		}
		p.children.insert(p.children.begin() + e.detail1, child);
		counted(p, 1);
		tree.renumber(parent);
		refreshPositions(parent, out);
	} else if (e.minorKind() == "remove") {
		if (!n)
			++stats.childrenRemoveForUnknownChild;
		else if (n->parent == parent) {
			++stats.childrenRemoved;
			dropSubtree(child);
			unlisted(parent, -1, out);
		} else {
			++stats.childrenRemoveAfterMove;
			if (std::erase(p.children, child)) unlisted(parent, 0, out);
		}
		pool.erase(child);
	}
}

void Mirror::unlisted(const std::string& parent, int32_t by, Repairs& out) {
	if (auto* node = tree.get(parent)) {
		counted(*node, by);
		tree.renumber(parent);
		refreshPositions(parent, out);
	}
}
void Mirror::textChanged(const decode::Event& e, Repairs& out) {
	if (textFetchedBefore.contains(e.path)) {
		++stats.textRefetchedNotPatched;
		request(out, {RefetchText, e.path});
		return;
	}
	auto& n = tree.nodes.at(e.path);
	if (!n.text) return;
	auto* changed = std::get_if<std::string>(&e.any);
	if (changed && patchText(*n.text, e.minorKind(), e.detail1, e.detail2, *changed))
		++stats.textPatched;
	else {
		++stats.textPatchRefused;
		request(out, {RefetchText, e.path});
	}
}
void Mirror::refuseCycle(const std::string& parent, const std::string& listed, Repairs& out) {
	++stats.cyclesRefused;
	if (parent == listed) return;
	if (auto* node = tree.get(listed); node && node->parent) request(out, {RefetchChildren, *node->parent});
	retryLater({RefetchChildren, parent});
}

Repairs Mirror::reconcileChildren(const std::string& parent, const std::vector<decode::ObjRef>& live) {
	Repairs out;
	auto* p = tree.get(parent);
	if (!p) return out;
	Paths listed, added;
	auto ancestors = tree.ancestors(parent);
	Paths above(ancestors.begin(), ancestors.end());
	above.insert(parent);
	auto old = p->children;
	std::vector<std::string> kept, cycles;
	std::set<std::string> left;
	for (const auto& ref : live) {
		const auto& child = ref.path;
		if (ref.bus != tree.bus || ref.isNull() || !listed.insert(child).second) continue;
		if (above.contains(child)) {
			cycles.push_back(child);
			continue;
		}
		auto* n = tree.get(child);
		if (!n)
			added.insert(child);
		else if (n->parent != parent) {
			++stats.reconcileMoved;
			if (n->parent) {
				if (auto* op = tree.get(*n->parent)) {
					std::erase(op->children, child);
					counted(*op, -1);
					tree.renumber(*n->parent);
					left.insert(*n->parent);
				}
			}
			n->parent = parent;
		}
		kept.push_back(child);
	}
	for (const auto& child : old) {
		if (listed.contains(child)) continue;
		if (auto* n = tree.get(child); n && n->parent == parent) {
			++stats.reconcileRemoved;
			dropSubtree(child);
		}
	}
	auto refused = std::erase_if(kept, [&](const std::string& child) {
		if (!added.contains(child)) return false;
		if (!admit(child, parent, out)) return true;
		++stats.reconcileAdded;
		return false;
	});
	p = tree.get(parent);
	if (!p) return out;
	p->children = std::move(kept);
	p->childrenUnknown = refused || !cycles.empty();
	p->childCount = static_cast<int32_t>(p->childrenUnknown ? listed.size() : p->children.size());
	tree.renumber(parent);
	if (old != p->children) refreshPositions(parent, out);
	for (const auto& op : left)
		if (op != parent && tree.get(op)) refreshPositions(op, out);
	if (cycles.empty()) succeeded({RefetchChildren, parent});
	for (const auto& child : cycles)
		refuseCycle(parent, child, out);
	return out;
}

void Mirror::refreshPositions(const std::string& parent, Repairs& out) {
	auto has = [&](const std::string& path, std::initializer_list<std::string_view> keys) {
		auto* n = tree.get(path);
		return n && n->attributes && std::ranges::any_of(*n->attributes, [&](const auto& pair) {
			return std::ranges::find(keys, pair.first) != keys.end();
		});
	};
	std::set<std::string> paths;
	if (has(parent, {"child-item-count"})) paths.insert(parent);
	if (auto* p = tree.get(parent))
		for (const auto& child : p->children)
			if (has(child, {"posinset", "setsize"})) paths.insert(child);
	auto ancestors = tree.ancestors(parent);
	ancestors.insert(ancestors.begin(), parent);
	for (const auto& path : ancestors) {
		auto* node = tree.get(path);
		if (!node || (node->role != ROLE_TABLE && node->role != ROLE_TREE_TABLE)) continue;
		for (const auto& descendant : tree.subtree(path))
			if (has(descendant, {"table-cell-index", "child-item-count", "posinset"}))
				paths.insert(descendant);
		break;
	}
	for (const auto& path : paths) {
		++stats.positionalAttributesRefetched;
		request(out, {RefetchAttributes, path});
	}
}

namespace {
// Preserve held fields when their calls failed. A successful call that
// established the absence of a field must be allowed to clear it.
Node merge(const Node& old, const Node& fresh, const fetch::WalkResult& walk, const std::string& path,
	MaintenanceStats& stats) {
	Node result = fresh;
	auto pick = [&](Field f, auto Node::* member) {
		const auto* failed = walk.failure(path, f);
		if (fresh.*member || (walk.fields.asksFor(f) && !failed)) return;
		if (failed && old.*member) ++stats.fieldsKeptAfterFailedCall;
		result.*member = old.*member;
	};
	pick(Field::Role, &Node::role);
	pick(Field::States, &Node::states);
	pick(Field::Name, &Node::name);
	pick(Field::Description, &Node::description);
	pick(Field::Interfaces, &Node::interfaces);
	pick(Field::Attributes, &Node::attributes);
	pick(Field::Text, &Node::text);
	if (walk.failure(path, Field::Children)) result.childCount = old.childCount;
	return result;
}
} // namespace

// Merge a fresh walk without letting a missing reply erase live objects.
// First decide where each child belongs. Then check capacity before
// changing links, so a failed admission cannot leave half a tree.
Repairs Mirror::admitSubtree(fetch::WalkResult walk) {
	Repairs out;
	const auto& sub = walk.tree;
	const auto& root = sub.root;
	auto* heldRoot = tree.get(root);
	if (!heldRoot) return out;
	auto rootParent = heldRoot->parent;
	auto rootIndex = heldRoot->indexInParent;
	auto ancestors = tree.ancestors(root);
	Paths above(ancestors.begin(), ancestors.end());
	auto listed = [&](const std::string& path) {
		return sub.get(path) && !walk.failure(path, Field::Children);
	};
	std::unordered_map<std::string, std::string> walked;
	std::vector<std::pair<std::string, std::string>> refused;
	std::vector<std::string> stack{root};
	while (!stack.empty()) {
		auto path = std::move(stack.back());
		stack.pop_back();
		if (!listed(path)) continue;
		for (const auto& child : sub.nodes.at(path).children) {
			if (above.contains(child) || child == root)
				refused.emplace_back(path, child);
			else if (walked.emplace(child, path).second)
				stack.push_back(child);
		}
	}

	// A fresh listing takes precedence over a stale one under another
	// parent. Follow old children only when we lack a fresh list.
	std::vector<std::pair<std::string, std::vector<std::string>>> lists;
	std::map<std::string, std::string> parentOf;
	Paths reached{root};
	stack.push_back(root);
	while (!stack.empty()) {
		auto path = std::move(stack.back());
		stack.pop_back();
		bool fresh = listed(path);
		auto* node = fresh ? sub.get(path) : tree.get(path);
		std::vector<std::string> children;
		if (node) {
			for (const auto& child : node->children) {
				auto where = walked.find(child);
				if (where != walked.end() && where->second != path) continue;
				if (fresh && where == walked.end()) continue;
				if (!fresh) {
					auto* held = tree.get(child);
					if (!held || held->parent != path) continue;
				}
				if (!reached.insert(child).second) continue;
				parentOf.emplace(child, path);
				stack.push_back(child);
				children.push_back(child);
			}
		}
		lists.emplace_back(std::move(path), std::move(children));
	}
	auto before = tree.subtree(root);
	std::vector<std::string> moved;
	for (const auto& [child, parent] : parentOf) {
		if (auto* node = tree.get(child); node && node->parent != parent) {
			moved.push_back(child);
			if (!before.contains(child)) before.merge(tree.subtree(child));
		}
	}
	std::vector<std::string> gone;
	for (const auto& path : before)
		if (!reached.contains(path)) gone.push_back(path);
	size_t arriving = std::ranges::count_if(reached, [&](const auto& path) { return !tree.get(path); });
	size_t retained = tree.nodes.size() - gone.size();
	if (retained > limits.maxObjects || arriving > limits.maxObjects - retained) {
		stats.objectsRefusedMirrorFull += arriving;
		heldRoot->childrenUnknown = true;
		return out;
	}
	std::set<std::string> left;
	for (const auto& child : moved) {
		++stats.subtreeMoved;
		const auto& oldParent = tree.nodes.at(child).parent;
		if (!oldParent) continue;
		if (auto* n = tree.get(*oldParent)) {
			std::erase(n->children, child);
			counted(*n, -1);
			tree.renumber(*oldParent);
			left.insert(*oldParent);
		}
	}
	for (const auto& path : gone)
		tree.nodes.erase(path);
	forgetRemoved(gone);

	for (auto& [path, list] : lists) {
		auto* fresh = path == root || walked.contains(path) ? sub.get(path) : nullptr;
		auto* held = tree.get(path);
		if (!held && !fresh) continue;
		bool unknown = !listed(path) && (!held || held->childrenUnknown);
		bool recount = listed(path) || (held && !held->childrenUnknown && held->children != list);
		auto node = held && fresh ? merge(*held, *fresh, walk, path, stats) : (fresh ? *fresh : *held);
		if (recount) node.childCount = static_cast<int32_t>(list.size());
		node.children = std::move(list);
		node.childrenUnknown = unknown;
		if (path == root) {
			node.parent = rootParent;
			node.indexInParent = rootIndex;
		} else
			node.parent = parentOf.at(path);
		if (fresh) {
			pool.erase(path);
			if (walk.fields.text && !walk.failure(path, Field::Text) && node.text) textFetched.insert(path);
		}
		tree.nodes.insert_or_assign(path, std::move(node));
	}
	for (const auto& [path, list] : lists)
		tree.renumber(path);
	for (const auto& parent : left)
		if (!reached.contains(parent) && tree.get(parent)) refreshPositions(parent, out);
	for (const auto& [parent, child] : refused) {
		if (!reached.contains(parent)) continue;
		if (auto* n = tree.get(parent)) n->childrenUnknown = true;
		refuseCycle(parent, child, out);
	}
	for (const auto& [path, list] : lists)
		if (path == root || walked.contains(path)) repairFailedFields(path, walk);
	return out;
}

void Mirror::repairFailedFields(const std::string& path, const fetch::WalkResult& walk) {
	auto found = walk.failed.find(path);
	if (found == walk.failed.end()) {
		succeeded({FetchSubtree, path});
		if (walk.fields.attributes) succeeded({RefetchAttributes, path});
		if (walk.fields.text) succeeded({RefetchText, path});
		return;
	}
	bool attributes = false, text = false;
	for (const auto& [field, failure] : found->second) {
		if (!failure.worthRetrying()) continue;
		if (field == Field::Attributes)
			attributes = true;
		else if (field == Field::Text)
			text = true;
		else
			return retryLater({FetchSubtree, path});
	}
	if (attributes)
		retryLater({RefetchAttributes, path});
	else if (text)
		retryLater({RefetchText, path});
}

void Mirror::forget(const std::string& path) {
	pool.erase(path);
	dropSubtree(path);
}
void Mirror::setText(const std::string& path, std::string text) {
	if (auto* n = tree.get(path)) {
		n->text = std::move(text);
		textFetched.insert(path);
		succeeded({RefetchText, path});
	}
}
void Mirror::setAttributes(const std::string& path, Attributes attributes) {
	if (auto* n = tree.get(path)) {
		n->attributes = std::move(attributes);
		succeeded({RefetchAttributes, path});
	}
}

void NaiveMirror::applyAddAccessible(const decode::CacheItem& item) {
	if (item.object.bus != tree.bus) return;
	const auto& path = item.object.path;
	Node node = Node::fromItem(item, tree.bus);
	if (node.parent) {
		auto* parent = tree.get(*node.parent);
		if (parent && std::ranges::find(parent->children, path) == parent->children.end()) {
			auto& children = parent->children;
			auto pos = std::min(static_cast<size_t>(item.indexInParent), children.size());
			children.insert(children.begin() + static_cast<std::ptrdiff_t>(pos), path);
		}
	}
	if (auto* old = tree.get(path)) node.children = std::move(old->children);
	tree.nodes.insert_or_assign(path, std::move(node));
}
void NaiveMirror::applyRemoveAccessible(const decode::ObjRef& object) {
	if (object.bus == tree.bus) tree.removeSubtree(object.path);
}

} // namespace mirror
