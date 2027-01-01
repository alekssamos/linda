#pragma once
#include "device.hpp"
#include <thread>

namespace keyd {
enum class Stall { None, Loop, Pending };
class Progress {
	using Stamp = Clock::rep;
	static constexpr Stamp NONE = std::numeric_limits<Stamp>::min();
	static Stamp stamp(Time t) { return t.time_since_epoch().count(); }
	std::atomic<Stamp> last{stamp(Clock::now())}, oldest{NONE}, woke{NONE};
	std::atomic<bool> asleep{false};

  public:
	void turned(Time now, std::optional<Time> undecided);
	void sleeping(bool sleep, Time now);
	bool announced(Time now) const;
	Stall stalled(Time now, std::optional<Time> fresh = {}) const;
};
class Rounds {
	Time last;
	std::optional<Time> fresh, forgiven;

  public:
	explicit Rounds(Time now) : last(now) {}
	Stall judge(const Progress &progress, Time now);
};
std::jthread startWatchdog(const Progress &progress, Guard &guard, void (*end)());

class Notifier {
	Fd socket;
	std::optional<Duration> timeout, unsaid;
	std::optional<Time> next;
	bool extended = false;
	void sayTimeout();

  public:
	Notifier() = default;
	Notifier(std::string_view path, std::optional<Duration> timeout);
	static Notifier fromEnv();
	bool send(std::string_view state) const;
	void sleeping(bool asleep, Time now);
	bool longTimeout() const { return extended; }
	void feed(Time now);
	std::optional<Time> nextFeed() const { return next; }
};
} // namespace keyd
