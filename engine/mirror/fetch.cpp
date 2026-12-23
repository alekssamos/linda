#include "fetch.hpp"
#include "internal.hpp"

#include <deque>
#include <list>

namespace mirror::fetch {
using namespace detail;

Method method(Field f) {
	switch (f) {
		case Field::Children:
			return {"GetChildren", IFACE_ACCESSIBLE, "GetChildren", "a(so)"};
		case Field::Role:
			return {"GetRole", IFACE_ACCESSIBLE, "GetRole", "u"};
		case Field::States:
			return {"GetState", IFACE_ACCESSIBLE, "GetState", "au"};
		case Field::Name:
			return {"Get(Name)", IFACE_PROPERTIES, "Get", "v holding s"};
		case Field::Description:
			return {"Get(Description)", IFACE_PROPERTIES, "Get", "v holding s"};
		case Field::Interfaces:
			return {"GetInterfaces", IFACE_ACCESSIBLE, "GetInterfaces", "as"};
		case Field::Attributes:
			return {"GetAttributes", IFACE_ACCESSIBLE, "GetAttributes", "a{ss}"};
		case Field::Text:
			return {"Text.GetText", IFACE_TEXT, "GetText", "s"};
	}
	throw std::logic_error("unknown field");
}
bool WalkFields::asksFor(Field f) const {
	if (f == Field::Children) return true;
	if (f == Field::Attributes) return attributes;
	if (f == Field::Text) return text;
	return data;
}
const Failure* SupplementResult::failure(const std::string& path, Field field) const {
	auto it = failed.find(path);
	if (it == failed.end()) return nullptr;
	auto failure = it->second.find(field);
	return failure == it->second.end() ? nullptr : &failure->second;
}
void SupplementResult::record(const Client& client, const std::string& path, Field field, Failure kind) {
	if (kind.kind != FailureKind::NotMade && kind.kind != FailureKind::OverLimit) {
		auto m = method(field);
		++errors[m.label];
		if (failures.size() < MAX_FAILURES_KEPT)
			failures.push_back({client.appBus, path, m.iface, m.member, kind});
		else
			++failuresNotKept;
	}
	failed[path][field] = std::move(kind);
}

namespace {
struct Call {
	std::string path;
	Field field;
};
using Queue = std::deque<Call>;
using Clock = std::chrono::steady_clock;
GVariant* arguments(Field f) {
	switch (f) {
		case Field::Name:
			return g_variant_new("(ss)", IFACE_ACCESSIBLE, "Name");
		case Field::Description:
			return g_variant_new("(ss)", IFACE_ACCESSIBLE, "Description");
		case Field::Text:
			return g_variant_new("(ii)", 0, -1);
		default:
			return nullptr;
	}
}

// At most window requests are live. Each reply can schedule more work.
// On deadline, remember *all* outstanding fields as unknown and drain the
// cancelled callbacks before the private context and walk are destroyed.
template <typename Handler>
void pipeline(const Client& client, size_t window, Queue& queue, std::optional<Clock::time_point> deadline,
	Handler onReply) {
	window = std::max<size_t>(1, window);
	Context context;
	Cancellation cancel;
	std::list<Call> pending;
	std::exception_ptr error;
	bool stopped = false;
	auto expired = [&] { return deadline && Clock::now() >= *deadline; };
	try {
		while (!error && !expired()) {
			while (pending.size() < window && !queue.empty() && !expired()) {
				auto it = pending.insert(pending.end(), std::move(queue.front()));
				queue.pop_front();
				auto m = method(it->field);
				auto timeout = client.method;
				if (deadline)
					timeout = std::clamp(std::chrono::ceil<Milliseconds>(*deadline - Clock::now()),
						Milliseconds{1}, std::max(client.method, Milliseconds{1}));
				try {
					client.callAsync(
						it->path, m.iface, m.member, arguments(it->field),
						[&, it](Reply reply) {
							auto call = std::move(*it);
							pending.erase(it);
							try {
								if (stopped || expired())
									queue.push_back(std::move(call));
								else if (!error)
									onReply(call, std::move(reply));
							} catch (...) {
								error = std::current_exception();
							}
						},
						cancel.token, timeout);
				} catch (...) {
					pending.erase(it);
					throw;
				}
			}
			if (pending.empty()) break;
			context.iterate();
		}
	} catch (...) {
		error = std::current_exception();
	}
	stopped = true;
	if (!pending.empty()) cancel.cancel();
	while (!pending.empty())
		context.iterate();
	if (error) std::rethrow_exception(error);
}

void decodeData(Node& node, Field field, GVariant* body) {
	switch (field) {
		case Field::Role:
			node.role = decode::role(body);
			break;
		case Field::States:
			node.states = decode::states(body);
			break;
		case Field::Name:
			node.name = decode::stringProperty(body);
			break;
		case Field::Description:
			node.description = decode::stringProperty(body);
			break;
		case Field::Interfaces:
			node.interfaces = decode::interfaces(body);
			break;
		case Field::Attributes:
			node.attributes = decode::attributes(body);
			break;
		case Field::Text:
			node.text = decode::string(body);
			break;
		case Field::Children:
			throw std::logic_error("children are structural");
	}
}
} // namespace

WalkResult walk(const Client& client, const std::string& root, size_t window, WalkFields fields,
	const Known& known, WalkLimits limits) {
	auto now = Clock::now();
	auto room = std::chrono::duration_cast<Milliseconds>(Clock::time_point::max() - now);
	auto deadline = now + std::clamp(limits.maxTime, Milliseconds::zero(), room);
	WalkResult res(Tree(client.appBus, root), fields);
	auto& tree = res.tree;
	Queue queue;
	auto start = [&](const std::string& path, std::optional<std::string> parent, int32_t index) {
		auto& node = tree.nodes[path];
		if (auto* item = known ? known(path) : nullptr) {
			node = Node::fromItem(*item, tree.bus);
			if (item->childCount != 0) queue.push_back({path, Field::Children});
			if (fields.attributes) queue.push_back({path, Field::Attributes});
			if (fields.text && (item->interfaces & INTERFACE_TEXT_BIT)) queue.push_back({path, Field::Text});
		} else {
			for (auto field : {Field::Children, Field::Role, Field::States, Field::Name, Field::Description,
					 Field::Interfaces, Field::Attributes})
				if (fields.asksFor(field)) queue.push_back({path, field});
		}
		node.parent = std::move(parent);
		node.indexInParent = index;
	};
	start(root, {}, -1);
	auto failed = [&](const Call& call, Failure failure) {
		res.record(client, call.path, call.field, std::move(failure));
		if (call.field == Field::Interfaces && fields.text)
			res.record(client, call.path, Field::Text,
				{FailureKind::NotMade, {}, "the interfaces are unknown", {}, {}});
	};
	pipeline(client, window, queue, deadline, [&](const Call& call, Reply reply) {
		if (!reply) return failed(call, std::move(reply.failure));
		auto& [path, field] = call;
		auto& node = tree.nodes.at(path);
		try {
			if (field != Field::Children) {
				decodeData(node, field, reply.body.get());
				if (field == Field::Interfaces && fields.text && (*node.interfaces & INTERFACE_TEXT_BIT))
					queue.push_back({path, Field::Text});
				return;
			}
			Paths here;
			std::vector<std::string> children;
			for (auto& child : decode::children(reply.body.get())) {
				if (child.isNull()) continue;
				if (child.bus != tree.bus) {
					++res.foreignChildren;
					continue;
				}
				if (tree.nodes.contains(child.path) || !here.insert(child.path).second) continue;
				children.push_back(std::move(child.path));
			}
			if (tree.nodes.size() > limits.maxObjects ||
				children.size() > limits.maxObjects - tree.nodes.size() ||
				!std::in_range<int32_t>(children.size())) {
				res.truncated = true;
				res.record(client, path, field, {FailureKind::OverLimit, {}, {}, {}, {}});
				return;
			}
			for (size_t i = 0; i < children.size(); ++i)
				start(children[i], path, static_cast<int32_t>(i));
			node.childCount = static_cast<int32_t>(children.size());
			node.children = std::move(children);
		} catch (const Error& e) {
			auto failure = e.failure;
			failure.expected = method(field).signature;
			failed(call, std::move(failure));
		}
	});
	if (!queue.empty()) res.truncated = true;
	Failure timedOut{FailureKind::NotMade, {}, "the walk ran out of time", {}, {}};
	for (const auto& [path, field] : queue) {
		res.record(client, path, field, timedOut);
		if (field == Field::Interfaces && fields.text) res.record(client, path, Field::Text, timedOut);
	}
	return res;
}

SupplementResult supplement(const Client& client, Tree& tree, size_t window, WalkFields fields) {
	Queue queue;
	for (const auto& [path, node] : tree.nodes) {
		if (fields.attributes) queue.push_back({path, Field::Attributes});
		if (fields.text && (node.interfaces.value_or(0) & INTERFACE_TEXT_BIT))
			queue.push_back({path, Field::Text});
	}
	SupplementResult result;
	pipeline(client, window, queue, {}, [&](const Call& call, Reply reply) {
		if (!reply) return result.record(client, call.path, call.field, std::move(reply.failure));
		try {
			decodeData(tree.nodes.at(call.path), call.field, reply.body.get());
		} catch (const Error& e) {
			result.record(client, call.path, call.field, e.failure);
		}
	});
	return result;
}

std::vector<decode::CacheItem> getItems(const Client& client) {
	return decodedRequest(client, CACHE_PATH, IFACE_CACHE, "GetItems", decode::items);
}
Variant getTreeArguments(const std::vector<const char*>& properties) {
	int32_t zeros[5]{};
	auto array = [&](size_t n) {
		return g_variant_new_fixed_array(G_VARIANT_TYPE_INT32, zeros, n, sizeof(int32_t));
	};
	auto args = g_variant_new("((@aiia{ss}i@aiiasib)@as)", array(2), 1, nullptr, 1, array(5), 1, nullptr, 1,
		false, g_variant_new_strv(properties.data(), static_cast<gssize>(properties.size())));
	return Variant(g_variant_ref_sink(args), g_variant_unref);
}
std::vector<decode::TreeEntry> getTree(
	const Client& client, const std::string& root, const std::vector<const char*>& properties) {
	auto args = getTreeArguments(properties);
	return decodedRequest(client, root, IFACE_COLLECTION, "GetTree", decode::tree, args.get());
}
} // namespace mirror::fetch
