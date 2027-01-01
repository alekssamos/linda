#pragma once

#include "stream.h"

#include <condition_variable>
#include <memory>
#include <mutex>
#include <string_view>

#include <pipewire/pipewire.h>

namespace linda::audio {

uint64_t monoNs() noexcept;
uint64_t toNs(uint64_t ms) noexcept;

struct Device {
	uint32_t id;
	std::string name;
	std::string description;
};

class Devices {
public:
	void add(uint32_t id, const spa_dict& props);
	void remove(uint32_t id);
	std::vector<Device> items;
};

class Link;

// The loop thread owns all PipeWire objects. Python requests changes by
// writing an eventfd. Neither mutex is held while calling into PipeWire.
class Engine {
public:
	static Engine& instance();
	int init();
	void shutdown();
	void signal() noexcept;
	Stream* open(Format format, const char* target);
	void close(Stream* stream);
	void keepAwake(uint64_t ms);
	std::vector<Device> devices(uint64_t waitMs);
	void setLimits(uint64_t max, uint64_t idleMs);
	void blockLoop(uint64_t ms);

	std::atomic<float> gain{1};
	std::atomic<uint64_t> delivered{}, poolSize{}, attachedCount{};
	std::atomic<bool> restoreVolume{}, connected{};

private:
	Engine() = default;
	~Engine();
	int start();
	void service() noexcept;
	void reconcile(uint64_t now);
	void armTimer(uint64_t deadline, uint64_t now) noexcept;
	void connect();
	void disconnect();
	void markAbsent();
	uint64_t updateActivity(uint64_t now);
	void evict(uint64_t now);
	void forget(Stream* stream);

	// After successful initialization, explicit shutdown is permanent.
	std::once_flag once;
	std::atomic<int> status{-EAGAIN};
	bool testHooks = false;
	std::atomic<uint64_t> blockMs{}, keepAwakeUntil{};
	int wakeFd = -1;
	pw_thread_loop* threadLoop = nullptr;

	// The collection owns every open or pooled handle. Each Link pins a
	// separate reference until its callbacks have stopped after eviction.
	struct Idle {
		Stream* stream;
		uint64_t since;
	};
	std::mutex streamsMutex;
	std::vector<std::shared_ptr<Stream>> streams;
	std::vector<Idle> pool;
	uint64_t poolMax = 8, poolIdleNs = 60 * second;

	std::mutex sinksMutex;
	std::condition_variable settled;
	Devices sinks;
	bool absent = false, complete = false;
	int roundtrip = -1;

	// Only accessed under the PipeWire thread loop lock.
	pw_context* context = nullptr;
	pw_core* core = nullptr;
	pw_registry* registry = nullptr;
	spa_hook coreHook{}, registryHook{};
	pw_core_events coreEvents{};
	pw_registry_events registryEvents{};
	bool lost = false;
	uint64_t nextConnect = 0;
	spa_source* timer = nullptr;
	std::vector<std::unique_ptr<Link>> links;
};

} // namespace linda::audio
