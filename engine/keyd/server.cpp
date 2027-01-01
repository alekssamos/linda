#include "server.hpp"
#include <cerrno>
#include <cstring>
#include <fcntl.h>
#include <poll.h>
#include <stdexcept>
#include <sys/eventfd.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>

// Linux 6.5 added SO_PEERPIDFD. Keep building against older libc headers.
#ifndef SO_PEERPIDFD
#ifdef __sparc__
#define SO_PEERPIDFD 0x0056
#else
#define SO_PEERPIDFD 77
#endif
#endif

namespace keyd {
Process Process::of(int socket) {
	int fd = -1;
	socklen_t size = sizeof(fd);
	if (getsockopt(socket, SOL_SOCKET, SO_PEERPIDFD, &fd, &size) == 0 && fd >= 0) {
		return {Fd(fd)};
	}
	if (errno == ESRCH || errno == EINVAL || errno == ENOENT) {
		return {{}, true};
	}
	static std::atomic<bool> warned{false};
	if (!warned.exchange(true)) {
		log("the kernel gives no pidfd, so callers are judged by their start time alone");
	}
	return {};
}
bool Process::ended() const {
	if (!pidfd) {
		return dead;
	}
	pollfd p{pidfd.get(), POLLIN, 0};
	int n;
	do {
		n = poll(&p, 1, 0);
	} while (n < 0 && errno == EINTR);
	return n != 0;
}

Notices::Notices() : wake(eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC)) {
	if (!wake) {
		throw std::runtime_error("eventfd");
	}
}
void Notices::post(Notice notice) {
	{
		std::lock_guard lock(mutex);
		queue.push_back(std::move(notice));
	}
	while (eventfd_write(fd(), 1) < 0 && errno == EINTR) {
	}
}
std::deque<Notice> Notices::drain() {
	eventfd_t counter;
	while (eventfd_read(fd(), &counter) < 0 && errno == EINTR) {
	}
	std::lock_guard lock(mutex);
	return std::exchange(queue, {});
}
Admitter::Admitter(Notices &notices, Decide decide)
	: worker([this, &notices, decide = std::move(decide)](std::stop_token stop) {
		  pthread_setname_np(pthread_self(), "admission");
		  while (!stop.stop_requested()) {
			  std::unique_lock lock(mutex);
			  if (!cv.wait(lock, stop, [this] { return !queue.empty(); })) {
				  return;
			  }
			  auto q = std::move(queue.front());
			  queue.pop_front();
			  lock.unlock();
			  Admission result =
				  *q.gone ? Refusal{Goodbye::NotInFront, "the caller has gone"} : decide(q.peer, *q.process);
			  notices.post(Admitted{q.conn, std::move(result)});
		  }
	  }) {
}
void Admitter::ask(Question question) {
	{
		std::lock_guard lock(mutex);
		queue.push_back(std::move(question));
	}
	cv.notify_one();
}
Fd listener(const std::string &path, bool systemd) {
	if (int inherited = systemd ? serviceFiles().listener : -1; inherited >= 0) {
		Fd fd(inherited);
		int type{};
		socklen_t len = sizeof(type);
		int flags = fcntl(inherited, F_GETFL);
		if (getsockopt(inherited, SOL_SOCKET, SO_TYPE, &type, &len) < 0 || type != SOCK_SEQPACKET ||
			flags < 0 || fcntl(inherited, F_SETFL, flags | O_NONBLOCK) < 0 ||
			fcntl(inherited, F_SETFD, FD_CLOEXEC) < 0) {
			return {};
		}
		return fd;
	}
	Fd fd(socket(AF_UNIX, SOCK_SEQPACKET | SOCK_NONBLOCK | SOCK_CLOEXEC, 0));
	sockaddr_un addr{};
	if (!fd || path.empty() || path.size() >= sizeof(addr.sun_path)) {
		return {};
	}
	addr.sun_family = AF_UNIX;
	memcpy(addr.sun_path, path.c_str(), path.size() + 1);
	struct stat st{};
	if (!lstat(path.c_str(), &st) && S_ISSOCK(st.st_mode) && unlink(path.c_str())) {
		return {};
	}
	if (bind(fd.get(), reinterpret_cast<sockaddr *>(&addr), sizeof(addr)) || chmod(path.c_str(), 0666) ||
		listen(fd.get(), 8)) {
		return {};
	}
	return fd;
}

void Server::stop() {
	stopped = true;
	notices.post(std::monostate{});
}
void Server::run() {
	notifier.send("READY=1");
	progress.turned(Clock::now(), {});
	while (!stopped) {
		turn();
	}
}
void Server::turn() {
	auto began = Clock::now();
	auto deadline = core.nextWake();
	auto sooner = [&](Time t) {
		if (!deadline || t < *deadline) {
			deadline = t;
		}
	};
	if (core.holding()) {
		sooner(began + LOOP_TICK);
	}
	if (auto next = notifier.nextFeed()) {
		sooner(*next);
	}

	// Snapshot connection identifiers, not iterators. Processing a notice or
	// device event can disconnect clients and invalidate the rest of the set.
	std::vector<pollfd> fds{{notices.fd(), POLLIN, 0}};
	auto sources = core.pollSet();
	for (auto &s : sources) {
		fds.push_back({s.fd, POLLIN, 0});
	}
	std::vector<ConnId> ids;
	for (auto &[id, c] : conns) {
		ids.push_back(id);
		fds.push_back({c.fd.get(), short(POLLIN | (c.backlog.empty() ? 0 : POLLOUT)), 0});
	}
	fds.push_back({socket.get(), POLLIN, 0});
	timespec ts{};
	if (deadline) {
		auto left = std::max(Duration::zero(), *deadline - began);
		auto sec = std::chrono::duration_cast<std::chrono::seconds>(left);
		ts.tv_sec = sec.count();
		ts.tv_nsec = std::chrono::duration_cast<std::chrono::nanoseconds>(left - sec).count();
	}
	int ready = ppoll(fds.data(), fds.size(), deadline ? &ts : nullptr, nullptr);
	if (ready < 0 && errno != EINTR) {
		throw std::runtime_error("poll failed");
	}
	auto now = Clock::now();
	if (deadline && now > std::max(began, *deadline) + WATCHDOG_FROZEN) {
		core.thawed(now);
	}
	progress.turned(now, core.oldestUndecided());
	if (ready > 0) {
		// VT and session changes must take precedence over input ready in the same turn.
		size_t i = 0;
		if (fds[i++].revents) {
			handleNotices(now);
			carryOut(now);
		}
		for (auto s : sources) {
			if (fds[i++].revents) {
				switch (s.kind) {
				case Source::Watch:
					core.watchReady(now);
					break;
				case Source::Virtual:
					core.virtualReady(now);
					break;
				case Source::Keyboard:
					core.keyboardReady(s.number, now);
					break;
				case Source::Controller:
					core.controllerReady(s.number, now);
					break;
				}
				carryOut(now);
			}
		}
		for (auto id : ids) {
			auto flags = fds[i++].revents;
			if (!flags) {
				continue;
			}
			if (flags & POLLOUT) {
				flush(id, now);
			}
			if (flags & (POLLIN | POLLERR | POLLHUP | POLLNVAL)) {
				receive(id, now);
			}
			carryOut(now);
		}
		if (fds.back().revents) {
			accept(now);
		}
	}
	core.tick(now);
	carryOut(now);
	progress.turned(Clock::now(), core.oldestUndecided());
	notifier.feed(now);
	wakeWhenTold(now);
}
void Server::wakeWhenTold(Time now) {
	if (waking && !notifier.longTimeout()) {
		waking = false;
		core.sleeping(false, now);
		carryOut(now);
	}
}
void Server::handleNotices(Time now) {
	for (auto &notice : notices.drain()) {
		if (auto f = std::get_if<Front>(&notice)) {
			core.frontChanged(std::move(*f), now);
		} else if (auto n = std::get_if<uint32_t>(&notice)) {
			core.consoleChanged(*n, now);
		} else if (auto a = std::get_if<Admitted>(&notice)) {
			core.admitted(a->id, std::move(a->result), now);
		} else if (auto s = std::get_if<Sleep>(&notice)) {
			progress.sleeping(s->asleep, now);
			waking = !s->asleep;
			if (s->asleep) {
				core.sleeping(true, now);
				carryOut(now);
			}
			notifier.sleeping(s->asleep, now);
			s->inhibitor.reset();
			wakeWhenTold(now);
		}
	}
}
void Server::accept(Time now) {
	for (size_t i = 0; i < ACCEPTS_PER_TURN; ++i) {
		Fd fd(accept4(socket.get(), nullptr, nullptr, SOCK_NONBLOCK | SOCK_CLOEXEC));
		if (!fd) {
			if (errno == EINTR || errno == ECONNABORTED) {
				continue;
			}
			return;
		}
		// The host's default can be many megabytes, which would hide a client that never reads:
		// OUTBOX_LIMIT only counts what the socket does not take.
		int sendBuffer = 65536;
		if (setsockopt(fd.get(), SOL_SOCKET, SO_SNDBUF, &sendBuffer, sizeof(sendBuffer))) {
			continue;
		}
		ucred cred{};
		socklen_t len = sizeof(cred);
		if (getsockopt(fd.get(), SOL_SOCKET, SO_PEERCRED, &cred, &len) || len != sizeof(cred) ||
			cred.pid <= 0) {
			continue;
		}
		auto id = nextConn++;
		conns.try_emplace(id, std::move(fd));
		core.connected(id, {uint32_t(cred.pid), cred.uid, cred.gid}, now);
		carryOut(now);
	}
}
void Server::receive(ConnId id, Time now) {
	uint8_t buf[MAX_MESSAGE + 1];
	for (int i = 0; i < 64; ++i) {
		auto it = conns.find(id);
		if (it == conns.end()) {
			return;
		}
		auto n = recv(it->second.fd.get(), buf, sizeof(buf), MSG_DONTWAIT);
		if (n > 0) {
			core.received(id, {buf, size_t(n)}, now);
			carryOut(now);
		} else if (n < 0 && errno == EAGAIN) {
			return;
		} else if (!n || errno != EINTR) {
			return gone(id, now);
		}
	}
}
void Server::gone(ConnId id, Time now) {
	if (conns.erase(id)) {
		core.disconnected(id, now);
	}
}
void Server::flush(ConnId id, Time now) {
	auto it = conns.find(id);
	if (it == conns.end()) {
		return;
	}
	auto &c = it->second;
	while (!c.backlog.empty()) {
		auto &p = c.backlog.front();
		auto n = send(c.fd.get(), p.data(), p.size(), MSG_NOSIGNAL | MSG_DONTWAIT);
		if (n == ssize_t(p.size())) {
			c.backlog.pop_front();
		} else if (n < 0 && errno == EAGAIN) {
			return;
		} else if (n >= 0 || errno != EINTR) {
			return gone(id, now);
		}
	}
}
void Server::carryOut(Time now) {
	for (int round = 0; round < 64; ++round) {
		auto output = core.takeOutput();
		if (output.empty()) {
			return;
		}
		for (auto &item : output) {
			auto id = item.conn;
			auto it = conns.find(id);
			if (it == conns.end()) {
				if (item.action == Output::Admit) {
					core.admitted(id, Refusal{Goodbye::NotInFront, "the caller has gone"}, now);
				}
				continue;
			}
			auto &c = it->second;
			if (item.action == Output::Send) {
				c.backlog.push_back(std::move(item.packet));
				if (c.backlog.size() > OUTBOX_LIMIT) {
					gone(id, now);
				} else {
					flush(id, now);
				}
			} else if (item.action == Output::Admit) {
				admit.ask({id, item.peer, c.process, c.gone});
			} else {
				flush(id, now);
				auto node = conns.extract(id);
				if (!node) {
					continue;
				}
				// Avoid ECONNRESET hiding a final GOODBYE behind unread requests.
				int fd = node.mapped().fd.get();
				shutdown(fd, SHUT_RD);
				uint8_t buf[MAX_MESSAGE + 1];
				for (size_t i = 0; i < OUTBOX_LIMIT; ++i) {
					if (recv(fd, buf, sizeof(buf), MSG_DONTWAIT) <= 0) {
						break;
					}
				}
			}
		}
	}
}
} // namespace keyd
