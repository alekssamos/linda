#pragma once

#include "fetch.hpp"

#include <set>

namespace mirror {
// Deferred repairs and saved failures are keyed by both the operation and
// the application-local object path, ordered for reproducible replay.
enum class Operation { RefetchChildren, FetchSubtree, RefetchText, RefetchAttributes, Locate };
struct Repair {
	Operation operation;
	std::string path;
	auto operator<=>(const Repair&) const = default;
	const char* kind() const;
};
using Repairs = std::vector<Repair>;

struct Limits {
	size_t maxObjects = 500000;
	size_t maxPooled = 50000;
	uint64_t poolBatches = 4;
	size_t maxSignalKinds = 256;
	size_t maxRetriesPerBatch = 64;
	uint32_t maxTries = 3;
};

struct MaintenanceStats {
	Counts signals;
	size_t eventsForUnknownObjects = 0;
	size_t addAccessiblePooled = 0;
	size_t addAccessibleUpdatedExisting = 0;
	size_t addAccessiblePoolFull = 0;
	size_t pooledItemsDropped = 0;
	size_t pooledItemsSuperseded = 0;
	size_t removeHintsApplied = 0;
	size_t removeHintsForUnknownObjects = 0;
	size_t defunctApplied = 0;
	size_t childrenAddedAtIndex = 0;
	size_t childrenAddedWithPooledData = 0;
	size_t childrenAddIndexDidNotFit = 0;
	size_t childrenAddAlreadyPresent = 0;
	size_t childrenRemoved = 0;
	size_t childrenRemoveAfterMove = 0;
	size_t objectsDroppedWithSubtrees = 0;
	size_t childrenRemoveForUnknownChild = 0;
	size_t positionalAttributesRefetched = 0;
	size_t documentsWalkedOnLoad = 0;
	size_t reconcileAdded = 0;
	size_t reconcileRemoved = 0;
	size_t reconcileMoved = 0;
	size_t subtreeMoved = 0;
	size_t cyclesRefused = 0;
	size_t objectsRefusedMirrorFull = 0;
	size_t fieldsKeptAfterFailedCall = 0;
	size_t retriesScheduled = 0;
	size_t retriesGivenUp = 0;
	size_t retriesRevived = 0;
	size_t statesApplied = 0;
	size_t namesApplied = 0;
	size_t descriptionsApplied = 0;
	size_t rolesApplied = 0;
	size_t textPatched = 0;
	size_t textPatchRefused = 0;
	size_t textRefetchedNotPatched = 0;
	Counts repairsRequested;
};

// Owned by the benchmark's event thread. Only GetChildren and a completed
// walk establish membership. AddAccessible alone can describe phantom
// leaves, so newly seen items live in a bounded pool until admitted.
class Mirror {
public:
	Tree tree;
	MaintenanceStats stats;
	explicit Mirror(Tree tree, Limits limits = {});
	void startBatch();
	const decode::CacheItem* pooled(const std::string& path) const;
	size_t poolLen() const { return pool.size(); }
	bool isFull() const { return tree.nodes.size() >= limits.maxObjects; }
	void retryLater(const Repair& retry);
	Repairs dueRetries();
	size_t retriesPending() const { return retry.size(); }
	void applyAddAccessible(decode::CacheItem item);
	void applyRemoveAccessible(const decode::ObjRef& object);
	Repairs applyEvent(const decode::Event& event);
	Repairs reconcileChildren(const std::string& parent, const std::vector<decode::ObjRef>& live);
	Repairs admitSubtree(fetch::WalkResult walk);
	void forget(const std::string& path);
	void setText(const std::string& path, std::string text);
	void setAttributes(const std::string& path, Attributes attributes);
	Limits limits;

private:
	struct Pooled {
		decode::CacheItem item;
		uint64_t batch;
	};
	std::unordered_map<std::string, Pooled> pool;
	Paths textFetchedBefore, textFetched;
	uint64_t batch = 0;
	std::set<Repair> retry;
	std::unordered_map<std::string, std::map<Operation, uint32_t>> tries;
	std::unordered_map<std::string, std::set<Repair>> givenUp;

	void succeeded(const Repair& repair);
	void revive(const std::string& path, Repairs& out);
	void countSignal(const std::string& key);
	void request(Repairs& out, Repair repair);
	void dropSubtree(const std::string& path);
	void forgetRemoved(const std::vector<std::string>& paths);
	bool admit(const std::string& path, const std::string& parent, Repairs& out);
	void childrenChanged(const decode::Event& event, Repairs& out);
	void unlisted(const std::string& parent, int32_t by, Repairs& out);
	void textChanged(const decode::Event& event, Repairs& out);
	void refuseCycle(const std::string& parent, const std::string& listed, Repairs& out);
	void refreshPositions(const std::string& parent, Repairs& out);
	void repairFailedFields(const std::string& path, const fetch::WalkResult& walk);
};

// Deliberately cache-only baseline for the same signal stream.
struct NaiveMirror {
	Tree tree;
	void applyAddAccessible(const decode::CacheItem& item);
	void applyRemoveAccessible(const decode::ObjRef& object);
};

// Firefox's AT-SPI TextChanged offsets and lengths count UTF-16 code units.
bool patchText(
	std::string& text, std::string_view kind, int32_t offset, int32_t length, const std::string& changed);
} // namespace mirror
