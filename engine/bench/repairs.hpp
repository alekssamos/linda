#pragma once

#include "bench.hpp"

namespace bench {
inline constexpr size_t REPAIR_WINDOW = 16;
struct RepairLimits {
	size_t perBatch = 10000;
	size_t locateDepth = 64;
};
struct LoopStats {
	size_t batches = 0, largestBatch = 0, signals = 0, undecodableSignals = 0;
	size_t repairsRun = 0, repairsSkippedObjectGone = 0, subtreeRootsGone = 0;
	size_t objectsFetchedByRepairs = 0;
	double repairWallSeconds = 0;
	Counts repairCallErrors;
	size_t repairTimeouts = 0, repairUndecodableReplies = 0;
	std::vector<std::string> repairFailures;
	size_t subtreeRootsNotAnswered = 0, walksTruncated = 0, retriesRun = 0;
	size_t repairsDeferredOverBudget = 0, locateChainsCut = 0;
	std::optional<std::vector<std::string>> signalLog;
	Paths signalled;
	std::set<std::pair<std::string, std::string>> stateSignals;
	void keep(const fetch::CallFailure& failure);
	Json json() const;
};

void runRepairs(
	const Client& client, Mirror& mirror, Repairs repairs, LoopStats& stats, RepairLimits limits = {});
} // namespace bench
