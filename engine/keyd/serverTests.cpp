#include "evdev.hpp"
#include "session.hpp"
#include "test.hpp"
#include <cstring>
#include <fcntl.h>
#include <filesystem>
#include <future>
#include <poll.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>

namespace keyd::test {
namespace {
struct Temp {
	std::string path;
	Temp() {
		auto base = std::filesystem::temp_directory_path();
		path = (base / "keyd-test-XXXXXX").string();
		check(mkdtemp(path.data()) != nullptr);
	}
	~Temp() { std::filesystem::remove_all(path); }
};
sockaddr_un address(const std::string &path) {
	sockaddr_un addr{};
	addr.sun_family = AF_UNIX;
	check(path.size() < sizeof(addr.sun_path));
	memcpy(addr.sun_path, path.c_str(), path.size() + 1);
	return addr;
}
Fd connectTo(const std::string &path, int kind) {
	auto addr = address(path);
	Fd fd(socket(AF_UNIX, kind | SOCK_NONBLOCK | SOCK_CLOEXEC, 0));
	check(fd && !connect(fd.get(), reinterpret_cast<sockaddr *>(&addr), sizeof(addr)));
	return fd;
}
struct Client {
	Fd fd;
	explicit Client(const std::string &path) : fd(connectTo(path, SOCK_SEQPACKET)) {}
	bool trySend(const Packet &p) {
		return ::send(fd.get(), p.data(), p.size(), MSG_NOSIGNAL) == ssize_t(p.size());
	}
	void send(const Packet &p) { check(trySend(p)); }
	std::optional<Packet> read() {
		Packet p(MAX_MESSAGE + 1);
		auto n = recv(fd.get(), p.data(), p.size(), 0);
		if (n < 0 && errno == EAGAIN) {
			return {};
		}
		check(n >= 0 && n <= ssize_t(MAX_MESSAGE));
		p.resize(n);
		return p;
	}
};
struct Rig {
	Temp dir;
	std::string path = dir.path + "/socket";
	MockDevices devices;
	Physical &kbd = devices.plug();
	Notices notices;
	Progress progress;
	Admitter admission;
	Server server;
	explicit Rig(
		Notifier notifier = {},
		Decide decide = [](Peer peer, const Process &p) -> Admission {
			check(peer.pid == uint32_t(getpid()) && peer.uid == getuid() && peer.gid == getgid() &&
				  !p.ended());
			return "2";
		})
		: admission(notices, decide),
		  server(devices, listener(path, false), notices, admission, progress, std::move(notifier)) {
		notices.post(front());
	}
	void turn() {
		notices.post(std::monostate{});
		server.turn();
	}
	Packet until(Client &c, uint8_t kind) {
		auto end = Clock::now() + 5s;
		for (;;) {
			while (auto p = c.read()) {
				check(!p->empty());
				if (p->front() == kind) {
					return *p;
				}
			}
			check(Clock::now() < end);
			turn();
			std::this_thread::sleep_for(1ms);
		}
	}
	void capture(Client &c) {
		c.send(hello());
		check(until(c, WELCOME) == welcome(0));
		c.send({START});
		check(until(c, DEVICE) == deviceStatus(10, DeviceStatus::Held, 0, kbd.name));
		check(kbd.grabbed);
	}
};
void socketMessages() {
	Rig rig;
	Client c(rig.path);
	rig.capture(c);
	Client other(rig.path);
	other.send(hello());
	check(rig.until(other, GOODBYE)[1] == uint8_t(Goodbye::Busy));
	check(rig.kbd.grabbed);
	rig.kbd.input(KEY_A, 1);
	check(rig.until(c, KEY) == encode({1, 10, KEY_A, KEY_PRESS, KEY_ASK}));
	c.send(verdict(1, 1));
	rig.turn();
	check(rig.devices.virt.down.none());
	rig.kbd.input(KEY_B, 1);
	check(rig.until(c, KEY) == encode({2, 10, KEY_B, KEY_PRESS, KEY_ASK}));
	check(rig.until(c, EXPIRED) == expired(2));
	check(rig.devices.virt.down[KEY_B]);
	rig.kbd.input(KEY_B, 0);
	rig.kbd.input(KEY_A, 0);
	rig.turn();
	check(rig.devices.virt.down.none());
	for (int i = 0; i < 20; ++i) {
		std::vector<Client> callers;
		for (size_t j = 0; j < ACCEPTS_PER_TURN; ++j) {
			callers.emplace_back(rig.path);
		}
		c.send(beat());
		rig.turn();
		check(rig.until(c, HEARTBEAT_ECHO) == echo(9));
		rig.turn();
	}
	c.send(Packet(MAX_MESSAGE + 1, 1));
	for (int i = 0; i < 30; ++i) {
		c.send(beat());
	}
	check(rig.until(c, GOODBYE)[1] == uint8_t(Goodbye::Malformed));
	check(!rig.kbd.opened && !rig.kbd.grabbed);
	auto closed = c.read();
	check(closed && closed->empty());
	Client again(rig.path);
	again.send(hello());
	rig.until(again, WELCOME);
	again.send({START});
	rig.until(again, DEVICE);
	check(rig.kbd.grabbed);
	again.fd.reset();
	rig.turn();
	check(!rig.kbd.grabbed && !rig.kbd.opened);
}
void overflow() {
	Rig rig;
	Client c(rig.path);
	rig.capture(c);
	for (int i = 0; i < 1000 && rig.kbd.grabbed; ++i) {
		for (int j = 0; j < 64; ++j) {
			if (!c.trySend(beat())) {
				break;
			}
		}
		rig.turn();
	}
	check(!rig.kbd.grabbed && !rig.kbd.opened && rig.devices.virt.down.none());
}
void cancelledAdmissions() {
	std::promise<void> during, resume;
	auto gate = resume.get_future().share();
	std::atomic<int> calls = 0;
	Rig rig({}, [&](Peer, const Process &) -> Admission {
		++calls;
		during.set_value();
		gate.wait();
		return Refusal{Goodbye::NotAuthorized, "denied"};
	});
	Client first(rig.path), second(rig.path);
	first.send(hello());
	rig.turn();
	rig.turn();
	check(during.get_future().wait_for(2s) == std::future_status::ready);
	second.send(hello());
	rig.turn();
	second.fd.reset();
	rig.turn();
	resume.set_value();
	check(rig.until(first, GOODBYE) == goodbye(Goodbye::NotAuthorized, "denied"));
	check(calls == 1);
}
void inheritedFiles() {
	Temp dir;
	auto path = dir.path + "/sock";
	auto child = fork();
	check(child >= 0);
	if (!child) {
		check(!setenv("LISTEN_PID", "0", 1));
		check(!setenv("LISTEN_FDS", "1", 1));
		check(!setenv("LISTEN_FDNAMES", "linda-pointer", 1));
		check(serviceFiles() == ServiceFiles{});
		check(!setenv("LISTEN_PID", std::to_string(getpid()).c_str(), 1));
		check(serviceFiles() == ServiceFiles{-1, 3});
		// With the pointer as the only inherited fd, listener must open its own socket.
		Fd unused(open("/dev/null", O_RDWR));
		check(unused && dup2(unused.get(), 3) == 3);
		Fd server = listener(path);
		check(server && server.get() != 3 && fcntl(3, F_GETFD) >= 0);
		check(!setenv("LISTEN_FDS", "2", 1));
		check(!setenv("LISTEN_FDNAMES", "linda.socket:linda-pointer", 1));
		check(serviceFiles() == ServiceFiles{3, 4});
		check(!setenv("LISTEN_FDNAMES", "linda-pointer:linda.socket", 1));
		check(serviceFiles() == ServiceFiles{4, 3});
		check(!setenv("LISTEN_FDNAMES", "linda-pointer:linda-pointer", 1));
		check(serviceFiles() == ServiceFiles{});
		check(!setenv("LISTEN_FDS", "1", 1));
		check(!unsetenv("LISTEN_FDNAMES"));
		check(serviceFiles() == ServiceFiles{3, -1});
		check(dup2(server.get(), 3) == 3);
		check(listener(path).get() == 3);
		_exit(0);
	}
	int status{};
	check(waitpid(child, &status, 0) == child && WIFEXITED(status) && !WEXITSTATUS(status));
}
void pidfd() {
	Temp dir;
	auto path = dir.path + "/sock";
	auto addr = address(path);
	Fd server = listener(path, false);
	check(bool(server));
	auto child = fork();
	check(child >= 0);
	if (!child) {
		int fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
		if (fd < 0 || connect(fd, reinterpret_cast<sockaddr *>(&addr), sizeof(addr))) {
			_exit(1);
		}
		char byte{};
		_exit(read(fd, &byte, 1) == 1 ? 0 : 1);
	}
	pollfd p{server.get(), POLLIN, 0};
	check(poll(&p, 1, 3000) == 1);
	Fd fd(accept4(server.get(), nullptr, nullptr, SOCK_CLOEXEC));
	auto process = Process::of(fd.get());
	check(!process.ended());
	check(send(fd.get(), "x", 1, MSG_NOSIGNAL) == 1);
	int status = 0;
	check(waitpid(child, &status, 0) == child && WIFEXITED(status) && !WEXITSTATUS(status));
	if (process.pidfd) {
		check(process.ended());
	}
}
struct Notifications {
	Temp dir;
	std::string path = dir.path + "/systemd";
	Fd fd{socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0)};
	Notifications() {
		auto addr = address(path);
		check(!bind(fd.get(), reinterpret_cast<sockaddr *>(&addr), sizeof(addr)));
	}
	std::vector<std::string> drain() {
		std::vector<std::string> messages;
		char buf[128];
		for (;;) {
			auto n = recv(fd.get(), buf, sizeof(buf), 0);
			if (n < 0 && errno == EAGAIN) {
				return messages;
			}
			check(n > 0);
			messages.emplace_back(buf, n);
		}
	}
	void fill() {
		// Exhaust the receiver's queue, not merely one sender's SO_SNDBUF.
		// Some kernels let the receiver hold far more than one sender can send.
		for (int i = 0; i < 1024; ++i) {
			auto sender = connectTo(path, SOCK_DGRAM);
			size_t sent = 0;
			while (send(sender.get(), "x", 1, MSG_NOSIGNAL) == 1) {
				++sent;
			}
			check(errno == EAGAIN);
			if (!sent) {
				return;
			}
		}
		check(false);
	}
};
void sleepAndResume() {
	Notifications systemd;
	Rig rig(Notifier(systemd.path, 2s));
	Client c(rig.path);
	rig.capture(c);
	auto messages = systemd.drain();
	check(std::ranges::count(messages, "WATCHDOG=1") >= 1);
	int pipe[2];
	check(!pipe2(pipe, O_NONBLOCK | O_CLOEXEC));
	Fd in(pipe[0]);
	rig.notices.post(Sleep{true, Fd(pipe[1])});
	rig.turn();
	check(!rig.kbd.grabbed);
	char byte{};
	check(read(in.get(), &byte, 1) == 0);
	check(rig.until(c, RELEASED) == released(Released::Background));
	check(std::ranges::count(systemd.drain(), "WATCHDOG_USEC=600000000") == 1);

	systemd.fill();
	rig.notices.post(Sleep{false});
	rig.turn();
	check(!rig.kbd.grabbed);
	systemd.drain();
	auto end = Clock::now() + 3s;
	while (!rig.kbd.grabbed && Clock::now() < end) {
		rig.turn();
		std::this_thread::sleep_for(2ms);
	}
	check(rig.kbd.grabbed);
	check(std::ranges::count(systemd.drain(), "WATCHDOG_USEC=2000000") == 1);
}
void notifications() {
	Notifications systemd;
	Rig rig(Notifier(systemd.path, {}));
	std::jthread loop([&] { rig.server.run(); });
	pollfd p{systemd.fd.get(), POLLIN, 0};
	check(poll(&p, 1, 3000) == 1);
	check(systemd.drain() == std::vector<std::string>{"READY=1"});
	rig.server.stop();
	loop.join();
}
void timeouts() {
	Progress progress;
	auto now = Clock::now();
	progress.turned(now, now);
	check(progress.stalled(now + STALL_LIMIT) == Stall::None);
	check(progress.stalled(now + STALL_LIMIT + 1ms) == Stall::Loop);
	progress.turned(now + STALL_LIMIT, now);
	check(progress.stalled(now + STALL_LIMIT + VERDICT_TIMEOUT + 1ms) == Stall::Pending);
	Rounds rounds(now);
	check(rounds.judge(progress, now + 3s) == Stall::None);
	check(rounds.judge(progress, now + 6s) == Stall::Loop);
	progress.sleeping(true, now + 6s);
	check(rounds.judge(progress, now + 9s) == Stall::None);
	progress.sleeping(false, now + 9s);
	check(rounds.judge(progress, now + 11s) == Stall::None);
	check(rounds.judge(progress, now + 14s) == Stall::Loop);
	check(rounds.judge(progress, now + 65s) == Stall::None);
}
std::atomic<int> revoked = 0, destroyed = 0;
std::atomic<bool> hang = true, ended = false;
void watchdog() {
	Grabs grabs(
		[](int fd) {
			if (fd == 77) {
				while (hang) {
					std::this_thread::sleep_for(1ms);
				}
			}
			++revoked;
		},
		[](int fd) {
			if (fd == 88 || fd == 89) {
				++destroyed;
			}
		});
	check(!grabs.holding());
	grabs.setHeldPointer(89);
	check(grabs.holding());
	grabs.setHeldPointer(-1);
	grabs.setVirtual(88);
	check(!grabs.holding());
	grabs.setVirtualHeld(true);
	check(grabs.holding());
	grabs.setVirtualHeld(false);
	check(!grabs.holding());
	for (size_t i = 0; i < MAX_GRABBED; ++i) {
		check(grabs.add(77 + i) == i);
	}
	check(!grabs.add(200));
	grabs.remove(1);
	grabs.setHeldPointer(89);
	check(grabs.holding());
	Progress progress;
	progress.turned(Clock::now() - 2s, {});
	auto worker = startWatchdog(progress, grabs, [] { ended = true; });
	auto end = Clock::now() + 3s;
	while (!ended && Clock::now() < end) {
		std::this_thread::sleep_for(1ms);
	}
	check(ended && destroyed == 2 && revoked == MAX_GRABBED - 2);
	hang = false;
}
void stalledLogging() {
	int fds[2];
	check(!socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, fds));
	Fd local(fds[0]), remote(fds[1]);
	Log output(local.get());
	output.line(std::string(666, 'x'));
	char buf[1024];
	check(read(remote.get(), buf, sizeof(buf)) == 512 && buf[511] == '\n');
	while (send(local.get(), buf, 512, MSG_DONTWAIT) > 0) {
	}
	check(errno == EAGAIN);
	Fd saved(dup(STDERR_FILENO));
	check(saved && dup2(local.get(), STDERR_FILENO) >= 0);
	{
		Fixture t;
		t.capture();
		t.input(KEY_ESC, 1);
		t.input(KEY_BACKSPACE, 1);
		t.input(KEY_ENTER, 1);
		t.free();
		watchdog();
	}
	check(dup2(saved.get(), STDERR_FILENO) >= 0);
}
} // namespace
void serverTests() {
	inheritedFiles();
	pidfd();
	socketMessages();
	overflow();
	cancelledAdmissions();
	sleepAndResume();
	notifications();
	timeouts();
	stalledLogging();
}
} // namespace keyd::test
