#include "session.hpp"
#include <charconv>
#include <fcntl.h>
#include <future>
#include <poll.h>
#include <sstream>

namespace keyd {
namespace {
template <typename T> std::optional<T> decimal(std::string_view text) {
	T n{};
	auto [end, ec] = std::from_chars(text.data(), text.data() + text.size(), n);
	if (ec != std::errc{} || end != text.data() + text.size()) {
		return {};
	}
	return n;
}
std::optional<std::string> firstWord(const std::optional<std::string> &command) {
	if (!command) {
		return {};
	}
	auto arg = command->substr(0, command->find('\0'));
	std::istringstream input(arg);
	std::string word;
	if (input >> word) {
		return word;
	}
	return {};
}
std::string shown(const std::optional<std::string> &item) {
	if (!item) {
		return "unknown";
	}
	auto s = printable(*item);
	std::string out = "\"";
	for (auto c : s) {
		if (c == '"' || c == '\\') {
			out += '\\';
		}
		out += c;
	}
	return out + '"';
}
void describe(uint32_t pid, const std::optional<std::string> &comm, const std::optional<std::string> &program,
			  const Group &group) {
	// Called on the single admission worker, after checking the process again.
	thread_local Time since = Clock::now();
	thread_local size_t count = 0, suppressed = 0;
	auto now = Clock::now();
	if (now >= since + REFUSAL_LOG_SPAN) {
		since = now;
		count = 0;
	}
	if (count >= REFUSALS_LOGGED) {
		++suppressed;
		return;
	}
	++count;
	auto description = "process " + std::to_string(pid) + " is " + shown(comm) + ", run as " +
					   shown(program) + ", in " + shown(group.unit);
	if (suppressed) {
		description += " (" + std::to_string(suppressed) + " more allowed before were not logged)";
		suppressed = 0;
	}
	log(description);
}
} // namespace
std::optional<uint32_t> parseConsole(std::string_view text) {
	auto first = text.find_first_not_of(" \t\r\n");
	if (first == text.npos) {
		return {};
	}
	text = text.substr(first, text.find_last_not_of(" \t\r\n") - first + 1);
	if (!text.starts_with("tty")) {
		return {};
	}
	return decimal<uint32_t>(text.substr(3));
}
std::optional<uint64_t> startTime(std::string_view stat) {
	// comm may itself contain spaces and closing parentheses.
	auto end = stat.rfind(')');
	if (end == stat.npos) {
		return {};
	}
	std::istringstream input(std::string{stat.substr(end + 1)});
	std::string field;
	for (int i = 3; i <= 22; ++i) {
		if (!(input >> field)) {
			return {};
		}
	}
	return decimal<uint64_t>(field);
}
Group groups(std::string_view text) {
	Group group;
	int best = 3;
	while (!text.empty()) {
		auto line = text.substr(0, text.find('\n'));
		text.remove_prefix(std::min(text.size(), line.size() + 1));
		auto colon = line.find(':');
		if (colon == line.npos) {
			continue;
		}
		line.remove_prefix(colon + 1);
		colon = line.find(':');
		if (colon == line.npos) {
			continue;
		}
		auto controllers = line.substr(0, colon);
		auto path = line.substr(colon + 1);
		auto last = path.substr(path.rfind('/') + 1);
		if (last.empty()) {
			continue;
		}
		if (!group.sandbox && (last.starts_with("app-flatpak-") || last.starts_with("snap."))) {
			group.sandbox = last;
		}
		int rank = controllers.empty() ? 0 : controllers == "name=systemd" ? 1 : 2;
		if (rank < best) {
			group.unit = last;
			best = rank;
		}
	}
	return group;
}
Admission admit(Login &login, Peer peer, const Process &process, const ReadProc &read) {
	auto no = [](std::string why) { return Refusal{Goodbye::NotInFront, std::move(why)}; };
	auto name = "process " + std::to_string(peer.pid);
	auto ended = no(name + " ended while it was being admitted");
	auto start = [&]() -> std::optional<uint64_t> {
		auto stat = read(peer.pid, "stat");
		return stat ? startTime(*stat) : std::nullopt;
	};
	if (process.ended()) {
		return no(name + " has ended");
	}
	auto began = start();
	if (!began) {
		return no(name + " has ended");
	}
	auto groupText = read(peer.pid, "cgroup");
	if (!groupText) {
		return no("cannot read the control group of " + name);
	}
	auto group = groups(*groupText);
	if (group.sandbox) {
		return Refusal{Goodbye::NotAuthorized,
					   name + " is in " + shown(group.sandbox) + ", a sandboxed program's scope"};
	}

	// A process attached to a session must be judged by that session. Only
	// processes outside sessions (e.g. user services) can use the fallback.
	std::optional<Session> chosen;
	Front active;
	if (auto path = login.sessionOf(peer.pid)) {
		chosen = login.session(*path);
		active = login.front();
	} else {
		auto display = login.displayOf(peer.uid);
		if (display) {
			chosen = login.session(*display);
			active = login.front();
		}
		if (!chosen || !chosen->active || active.state != Front::Session || chosen->id != active.id) {
			if (auto front = login.frontPath()) {
				auto candidate = login.session(*front);
				if (candidate.uid == peer.uid) {
					chosen = std::move(candidate);
				}
			}
			if (!chosen) {
				return no(name + " is in no session, and its user has no graphical one");
			}
			if (!display) {
				active = login.front();
			}
		}
	}
	auto &s = *chosen;
	if (s.uid != peer.uid) {
		return no("session " + s.id + " belongs to a different user");
	}
	if (s.seat != "seat0" || s.remote) {
		return no("session " + s.id + " is not a local session of seat0");
	}
	if (s.kind != "user") {
		return no("session " + s.id + " is of class " + s.kind + ", and only user sessions are served");
	}
	if (!s.active || active.state != Front::Session || s.id != active.id || active.uid != peer.uid) {
		return no("session " + s.id + " is not in front");
	}
	if (process.ended()) {
		return ended;
	}
	if (!login.authorized(peer, *began, process.pidfd.get())) {
		return Refusal{Goodbye::NotAuthorized, std::string("polkit does not allow ") + POLKIT_ACTION};
	}
	auto comm = read(peer.pid, "comm");
	if (comm) {
		while (comm->ends_with('\n')) {
			comm->pop_back();
		}
	}
	auto program = firstWord(read(peer.pid, "cmdline"));
	if (start() != began || process.ended()) {
		return ended;
	}
	describe(peer.pid, comm, program, group);
	return s.id;
}
ReadProc boundedRead(ReadProc read) {
	return [read = std::move(read)](uint32_t pid, std::string_view name) -> std::optional<std::string> {
		if (name != "cmdline") {
			return read(pid, name);
		}
		// A user can stall a read of their argument pages. Allow only one such
		// outstanding read and never make access depend on reading the arguments.
		static std::atomic<bool> blocked = false;
		if (blocked.exchange(true)) {
			return {};
		}
		std::promise<std::optional<std::string>> promise;
		auto answer = promise.get_future();
		try {
			std::thread([pid, read, p = std::move(promise)]() mutable {
				auto result = read(pid, "cmdline");
				blocked = false;
				p.set_value(std::move(result));
			}).detach();
		} catch (const std::system_error &) {
			blocked = false;
			return {};
		}
		if (answer.wait_for(100ms) != std::future_status::ready) {
			return {};
		}
		return answer.get();
	};
}
void watchConsole(Notices &notices) {
	pthread_setname_np(pthread_self(), "console");
	Fd fd(open("/sys/class/tty/tty0/active", O_CLOEXEC | O_RDONLY));
	if (!fd) {
		log("cannot follow the console in front");
		return;
	}
	std::optional<uint32_t> last;
	for (;;) {
		char buf[32];
		auto n = pread(fd.get(), buf, sizeof(buf), 0);
		if (n < 0 && errno == EINTR) {
			continue;
		}
		if (n <= 0) {
			break;
		}
		auto current = parseConsole({buf, size_t(n)});
		if (current && current != last) {
			last = current;
			notices.post(*current);
		}
		pollfd p{fd.get(), POLLPRI | POLLERR, 0};
		if (poll(&p, 1, -1) < 0 && errno != EINTR) {
			break;
		}
	}
	log("could not continue following the console in front");
}
} // namespace keyd
