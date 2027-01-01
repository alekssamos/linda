#include "watchdog.hpp"
#include <charconv>
#include <cstring>
#include <sys/socket.h>
#include <sys/un.h>

namespace keyd {
void Progress::turned(Time now, std::optional<Time> undecided) {
	last = stamp(now);
	oldest = undecided ? stamp(*undecided) : NONE;
}
void Progress::sleeping(bool sleep, Time now) {
	if (!sleep) {
		woke = stamp(now);
	}
	asleep = sleep;
}
bool Progress::announced(Time now) const {
	auto t = woke.load();
	return asleep || (t != NONE && now <= Time(Duration(t)) + SLEEP_GRACE);
}
Stall Progress::stalled(Time now, std::optional<Time> fresh) const {
	auto floor = fresh.value_or(Time::min());
	if (now > std::max(floor, Time(Duration(last.load()))) + STALL_LIMIT) {
		return Stall::Loop;
	}
	auto first = oldest.load();
	if (first != NONE && now > std::max(floor, Time(Duration(first))) + STALL_LIMIT + VERDICT_TIMEOUT) {
		return Stall::Pending;
	}
	return Stall::None;
}
Stall Rounds::judge(const Progress &progress, Time now) {
	if (now > last + WATCHDOG_FROZEN) {
		if (progress.announced(now)) {
			fresh = now;
		} else if (!forgiven || now >= *forgiven + FREEZE_FORGIVEN_EVERY) {
			forgiven = fresh = now;
		}
	}
	last = now;
	return progress.stalled(now, fresh);
}
std::jthread startWatchdog(const Progress &progress, Guard &guard, void (*end)()) {
	return std::jthread([&progress, &guard, end](std::stop_token stop) {
		pthread_setname_np(pthread_self(), "watchdog");
		Rounds rounds(Clock::now());
		while (!stop.stop_requested()) {
			std::this_thread::sleep_for(WATCHDOG_CHECK);
			auto stall = rounds.judge(progress, Clock::now());
			if (stall != Stall::None && guard.holding()) {
				guard.releaseAll();
				log(stall == Stall::Loop ? "watchdog: the loop stalled, ending"
										 : "watchdog: the verdict queue stalled, ending");
				end();
				return;
			}
		}
	});
}
Notifier Notifier::fromEnv() {
	auto path = getenv("NOTIFY_SOCKET");
	if (!path) {
		return {};
	}
	auto pid = getenv("WATCHDOG_PID"), usec = getenv("WATCHDOG_USEC");
	std::optional<Duration> timeout;
	if (usec && (!pid || pid == std::to_string(getpid()))) {
		int64_t n = 0;
		auto [end, ec] = std::from_chars(usec, usec + strlen(usec), n);
		if (ec == std::errc{} && !*end && n > 0 &&
			n <= std::chrono::duration_cast<std::chrono::microseconds>(Duration::max()).count() / 2) {
			timeout = std::chrono::microseconds(n);
		}
	}
	return Notifier(path, timeout);
}
Notifier::Notifier(std::string_view path, std::optional<Duration> limit) {
	sockaddr_un addr{};
	addr.sun_family = AF_UNIX;
	if (path.empty() || path.size() >= sizeof(addr.sun_path)) {
		return;
	}
	memcpy(addr.sun_path, path.data(), path.size());
	bool abstract = path.front() == '@';
	if (abstract) {
		addr.sun_path[0] = 0;
	}
	Fd fd(::socket(AF_UNIX, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0));
	if (!fd || connect(fd.get(), reinterpret_cast<sockaddr *>(&addr),
					   offsetof(sockaddr_un, sun_path) + path.size() + !abstract) < 0) {
		log("cannot reach systemd notification socket");
		return;
	}
	socket = std::move(fd);
	timeout = limit;
	if (timeout) {
		next = Clock::now();
	}
}
bool Notifier::send(std::string_view state) const {
	return socket && ::send(socket.get(), state.data(), state.size(), MSG_NOSIGNAL | MSG_DONTWAIT) ==
						 ssize_t(state.size());
}
void Notifier::sleeping(bool asleep, Time now) {
	if (!timeout) {
		return;
	}
	unsaid = asleep ? SLEEP_WATCHDOG : *timeout;
	extended = true;
	sayTimeout();
	next = now + *timeout / 4;
}
void Notifier::sayTimeout() {
	if (!unsaid) {
		return;
	}
	auto usec = std::chrono::duration_cast<std::chrono::microseconds>(*unsaid);
	if (send("WATCHDOG_USEC=" + std::to_string(usec.count()))) {
		extended = unsaid != timeout;
		unsaid.reset();
	}
}
void Notifier::feed(Time now) {
	if (next && now >= *next) {
		sayTimeout();
		send("WATCHDOG=1");
		next = now + *timeout / 4;
	}
}
} // namespace keyd
