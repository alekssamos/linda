#pragma once

#include "maintain.hpp"

#include <nlohmann/json.hpp>
#include <chrono>
#include <map>
#include <thread>

namespace bench {
using namespace mirror;
using namespace std::chrono_literals;
using Clock = std::chrono::steady_clock;
using Json = nlohmann::json;

inline constexpr fetch::WalkLimits WALK_LIMITS{1000000, 600s};

template <typename T> Json maybe(const std::optional<T>& value) {
	return value ? Json(*value) : Json(nullptr);
}
inline double elapsed(Clock::time_point start) {
	return std::chrono::duration<double>(Clock::now() - start).count();
}
const char* transport(const Client& c);
void writeJson(const std::string& path, const Json& value);
uint64_t unixTime();
bool insideRig();

struct Args {
	std::map<std::string, std::string> values;
	explicit Args(int argc, char** argv);
	const std::string& get(const std::string& key) const;
	std::string value(const std::string& key, const std::string& fallback) const;
	uint64_t number(const std::string& key, uint64_t fallback) const;
	Milliseconds duration(const std::string& key, Milliseconds fallback) const;
	Milliseconds timeout() const;
	Json waitInfo() const;
};

struct PeerToPeer {
	bool addressOffered = false;
	std::optional<double> connectSeconds;
	std::optional<std::string> fellBack;
	Json json() const;
};
struct Target {
	discovery::Timeouts timeouts;
	discovery::BusAddress address;
	Connection bus;
	std::string appBus;
	discovery::Peer owner;
	uint32_t pid;
	explicit Target(const Args& args);
	Client busClient() const;
	std::optional<Client> peerClient(const std::string& address, PeerToPeer& result) const;
	Json info(const std::string& title) const;
};

std::string comm(uint32_t pid);
std::vector<uint32_t> processTree(uint32_t pid);
double treeCpu(uint32_t pid);

class Meter {
	uint32_t pid;
	Clock::time_point wall;
	double client;
	std::map<uint32_t, double> tree;
	std::map<uint32_t, uint64_t> threads;
	Counters counters;

public:
	Meter(uint32_t pid, Counters counters);
	Json stop(Counters current) const;
};

Json failures(const std::vector<fetch::CallFailure>& values);
Json differences(const TreeDiff& diff);
Json objectComparison(const ObjectSetComparison& comparison);
Json dumpTree(const Tree& tree);
Json rules(const MaintenanceStats& stats);
void wait(const Args& args);
void runFetch(const Args& args);
void runMirror(const Args& args);
} // namespace bench
