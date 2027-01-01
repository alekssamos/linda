#include "repairs.hpp"

#include <algorithm>
#include <deque>
#include <set>

namespace bench {
using enum Operation;
using fetch::Field;

void LoopStats::keep(const fetch::CallFailure& failure) {
	if (failure.kind.kind == FailureKind::Timeout) ++repairTimeouts;
	if (repairFailures.size() < 32)
		repairFailures.push_back(failure.interface + "." + failure.member + " on " + failure.path + " of " +
								 failure.app + ": " + failure.kind.describe());
}
Json LoopStats::json() const {
	return {{"batches", batches}, {"largest_batch", largestBatch}, {"signals", signals},
		{"undecodable_signals", undecodableSignals}, {"repairs_run", repairsRun},
		{"repairs_skipped_object_gone", repairsSkippedObjectGone}, {"subtree_roots_gone", subtreeRootsGone},
		{"objects_fetched_by_repairs", objectsFetchedByRepairs}, {"repair_wall_s", repairWallSeconds},
		{"repair_call_errors", repairCallErrors}, {"repair_timeouts", repairTimeouts},
		{"repair_undecodable_replies", repairUndecodableReplies}, {"repair_failures", repairFailures},
		{"subtree_roots_not_answered", subtreeRootsNotAnswered}, {"walks_truncated", walksTruncated},
		{"retries_run", retriesRun}, {"repairs_deferred_over_budget", repairsDeferredOverBudget},
		{"locate_chains_cut", locateChainsCut}};
}

namespace {
fetch::Method operation(Operation operation) {
	switch (operation) {
		case RefetchChildren:
			return fetch::method(Field::Children);
		case RefetchText:
			return fetch::method(Field::Text);
		case RefetchAttributes:
			return fetch::method(Field::Attributes);
		case Locate:
			return {"Get(Parent)", IFACE_PROPERTIES, "Get", "v holding (so)"};
		case FetchSubtree:
			break;
	}
	throw std::logic_error("subtree repairs are walks");
}
GVariant* arguments(Operation operation) {
	if (operation == RefetchText) return g_variant_new("(ii)", 0, -1);
	if (operation == Locate) return g_variant_new("(ss)", IFACE_ACCESSIBLE, "Parent");
	return nullptr;
}

Repairs refetch(const Client& client, Mirror& mirror, const std::string& path, LoopStats& stats) {
	auto result = fetch::walk(
		client, path, REPAIR_WINDOW, fetch::WalkFields::all(),
		[&](const auto& p) { return mirror.pooled(p); }, WALK_LIMITS);
	for (const auto& [method, n] : result.errors)
		stats.repairCallErrors[method] += n;
	for (const auto& failure : result.failures)
		stats.keep(failure);
	if (result.truncated) ++stats.walksTruncated;
	auto* root = result.failure(path, Field::Children);
	if (root && root->isGone()) {
		++stats.subtreeRootsGone;
		mirror.forget(path);
		return {};
	}
	if (root) ++stats.subtreeRootsNotAnswered;
	stats.objectsFetchedByRepairs += result.tree.nodes.size();
	return mirror.admitSubtree(std::move(result));
}
} // namespace

void runRepairs(
	const Client& client, Mirror& mirror, Repairs repairs, LoopStats& stats, RepairLimits limits) {
	std::set<Repair> seen;
	std::deque<Repair> queue;
	auto enqueue = [&](Repairs more) {
		for (auto& repair : more)
			if (seen.insert(repair).second) queue.push_back(std::move(repair));
	};
	enqueue(std::move(repairs));
	std::map<std::string, size_t> climbed;
	size_t run = 0;
	auto start = Clock::now();
	while (!queue.empty()) {
		auto repair = std::move(queue.front());
		queue.pop_front();
		const auto& path = repair.path;
		bool held = mirror.tree.get(path);
		if (held == (repair.operation == Locate)) {
			if (!held) ++stats.repairsSkippedObjectGone;
			continue;
		}
		if (run == limits.perBatch) {
			++stats.repairsDeferredOverBudget;
			mirror.retryLater(repair);
			continue;
		}
		++run;
		++stats.repairsRun;
		if (stats.signalLog) stats.signalLog->push_back(std::string("repair ") + repair.kind() + " " + path);
		if (repair.operation == FetchSubtree) {
			enqueue(refetch(client, mirror, path, stats));
			continue;
		}
		auto method = operation(repair.operation);
		auto reply = client.call(path, method.iface, method.member, arguments(repair.operation));
		if (!reply) {
			++stats.repairCallErrors[method.label];
			stats.keep({client.appBus, path, method.iface, method.member, reply.failure});
			if (repair.operation == RefetchChildren && reply.isGone())
				mirror.forget(path);
			else if (reply.failure.worthRetrying())
				mirror.retryLater(repair);
			continue;
		}
		try {
			auto* body = reply.body.get();
			switch (repair.operation) {
				case RefetchChildren:
					enqueue(mirror.reconcileChildren(path, decode::children(body)));
					break;
				case RefetchText:
					mirror.setText(path, decode::string(body));
					break;
				case RefetchAttributes:
					mirror.setAttributes(path, decode::attributes(body));
					break;
				case Locate: {
					auto parent = decode::refProperty(body);
					if (parent.bus != client.appBus || parent.isNull()) break;
					auto up = climbed[path] + 1;
					if (auto* p = mirror.tree.get(parent.path)) {
						if (std::ranges::find(p->children, path) == p->children.end())
							enqueue({{RefetchChildren, parent.path}});
					} else if (up > limits.locateDepth)
						++stats.locateChainsCut;
					else {
						climbed[parent.path] = up;
						enqueue({{Locate, parent.path}});
					}
					break;
				}
				case FetchSubtree:
					break;
			}
		} catch (const Error& e) {
			++stats.repairCallErrors[method.label];
			++stats.repairUndecodableReplies;
			auto failure = e.failure;
			failure.expected = method.signature;
			stats.keep({client.appBus, path, method.iface, method.member, failure});
		}
	}
	stats.repairWallSeconds += elapsed(start);
}
} // namespace bench
