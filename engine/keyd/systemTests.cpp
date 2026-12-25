#include "evdev.hpp"
#include "session.hpp"
#include "test.hpp"
#include <climits>
#include <fcntl.h>
#include <future>
#include <sys/socket.h>

namespace keyd::test {
namespace {
void wireFormat() {
	constexpr uint64_t marker = 0x0807060504030201;
	check(encode({marker, 0x0c0b0a09, 0x0e0d, 15, 16}) ==
		  Packet{KEY, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16});
	check(welcome(31) == Packet{WELCOME, 1, 0, 31, 0, 0, 0, 100, 0, 244, 1, 208, 7, 232, 3});
	check(typed(0x04030201, marker, TYPED_LOST) == Packet{TYPED, 1, 2, 3, 4, 1, 2, 3, 4, 5, 6, 7, 8, 7});
	check(pointed(0x04030201, POINTED_LOST) == Packet{0x8c, 1, 2, 3, 4, 6});
	const Packet move{0x09, 1, 2, 3, 4, 5, 6, 255, 255}, button{0x0a, 1, 2, 3, 4, 3, 1};
	check(locks(LOCK_CAPS | LOCK_SCROLL) == Packet{LOCKS, 6, 0});
	check(deviceStatus(3, DeviceStatus::Gone, 0, "USB") == Packet{DEVICE, 3, 0, 0, 0, 4, 0, 'U', 'S', 'B'});
	check(goodbye(Goodbye::Malformed, std::string(251, 'a') + "ą").size() == 255);
	check(goodbye(Goodbye::Version, std::string(300, 'a')).size() == MAX_MESSAGE);
	check(hello(FEATURE_WAIT) == Packet{1, 1, 0, 2, 0, 0, 0});
	for (auto p : {move, button, hello(UINT32_MAX), Packet{START}, Packet{STOP}, verdict(marker, 2), beat(),
				   type(KEY_A, true), latePass(1, 2), Packet{SET_CONTROLLER, CONTROLLER_BUTTONS, 95}}) {
		auto req = decode(p, FEATURES_KNOWN);
		check(req.error.empty() && req.kind == p[0]);
		if (req.kind == POINTER_MOVE) {
			check(req.tag == 0x04030201 && req.x == 0x0605 && req.y == POINTER_MAX);
		}
		if (req.kind == POINTER_BUTTON) {
			check(req.tag == 0x04030201 && req.button == POINTER_MIDDLE && req.value == 1);
		}
		if (req.kind == HELLO) {
			check(req.features == UINT32_MAX && req.version == 1);
		}
		if (req.kind == VERDICT) {
			check(req.seq == marker && req.value == VERDICT_WAIT);
		}
		if (req.kind == LATE_PASS) {
			check(req.seq == 1 && req.waiting == 2);
		}
		if (req.kind == TYPE) {
			check(req.mode == TYPE_INJECT && req.tag == 1 && req.code == KEY_A && req.value);
		}
		if (req.kind == SET_CONTROLLER) {
			check(req.deadzone == 95);
		}
		for (size_t len = 0; len < p.size(); ++len) {
			check(!decode(Bytes(p).first(len), FEATURES_KNOWN).error.empty());
		}
		p.push_back(0);
		check(!decode(p, FEATURES_KNOWN).error.empty());
	}
	for (auto p : {Packet(257, 1), Packet{0}, Packet{WELCOME}, verdict(1, 3), type(0, true),
				   type(KEY_A, true, 2), type(BTN_0, true), Packet{TYPE, 1, 2, 3, 4, 5, 0, 2, 0},
				   Packet{POINTER_BUTTON, 1, 2, 3, 4, 0, 1}, Packet{POINTER_BUTTON, 1, 2, 3, 4, 4, 0},
				   Packet{POINTER_BUTTON, 1, 2, 3, 4, 1, 2}, Packet{SET_CONTROLLER, 3, 1}, Packet{SET_CONTROLLER, 2, 96}}) {
		check(!decode(p, FEATURES_KNOWN).error.empty());
	}
	for (uint32_t f = 0; f <= FEATURES_KNOWN; ++f) {
		check(decode(move, f).error.empty() == bool(f & FEATURE_POINTER));
		check(decode(button, f).error.empty() == bool(f & FEATURE_POINTER));
		check(decode(type(KEY_A, true), f).error.empty() == bool(f & FEATURE_TYPING));
		check(decode(latePass(1, 2), f).error.empty() == bool(f & FEATURE_LATE_PASS));
		check(decode(Packet{SET_CONTROLLER, 1, 5}, f).error.empty() == bool(f & FEATURE_CONTROLLER));
	}
}
void capabilities() {
	Description base;
	base.types = 1u << EV_KEY;
	for (int c = 1; c <= 31; ++c) {
		base.keys.set(c);
	}
	check(assess(base).keyboard);
	auto d = base;
	d.keys.reset(1);
	check(!assess(d).keyboard && !assess(d).ignored);
	d = base;
	d.otherSeat = true;
	check(assess(d).ignored == Ignored::OtherSeat);
	d = base;
	d.parentless = true;
	check(assess(d).ignored == Ignored::Virtual);
	d.ours = true;
	check(!assess(d).ignored);
	d = base;
	d.types |= 1u << EV_SW;
	check(assess(d).ignored == Ignored::Switches);
	for (uint16_t c = 0; c <= KEY_MAX; ++c) {
		d = base;
		d.keys.set(c);
		check(assess(d).keyboard == (isVirtualKey(c) || c == BTN_0));
		check(!isController(d));
		d.keys.reset().set(c);
		check(isController(d) == gameButton(c));
		if (typeable(c)) {
			check(isVirtualKey(c));
		}
	}
	for (int c = 0; c < 64; ++c) {
		d = base;
		d.abs = uint64_t{1} << c;
		check(assess(d).keyboard == (c == ABS_VOLUME || (c >= ABS_MISC && c <= ABS_RESERVED)));
		d.abs = 0;
		d.rel = uint64_t{1} << c;
		check(assess(d).keyboard == (c == REL_HWHEEL || c == REL_HWHEEL_HI_RES));
	}
	for (size_t width : {32, 64}) {
		auto parsed = parseBits("  1 80000001\n", width);
		check(parsed && parsed->count() == 3 && (*parsed)[width] && (*parsed)[31] && (*parsed)[0]);
		check(!parseBits("1 wrong", width));
	}
	check(scaleVolume(0, INT_MIN, INT_MAX) == 32768);
	check(!scaleVolume(5, 20, 20) && !scaleVolume(-20, -1, 50));
	check(scaleVolume(130, 20, 120) == VOLUME_MAX);
	check(deflection(INT_MAX, INT_MIN, INT_MAX, false) == 100);
	check(deflection(INT_MIN, INT_MIN, INT_MAX, false) == 100);
	check(!deflection(20, 20, 20, true));
	for (int n = 0; n <= 95; ++n) {
		check(releasePercent(n) == std::max(0, std::min(n - 5, n * 3 / 4)));
	}
}
void keyboardProbe() {
	// A synthetic libevdev device has capabilities but no backing input fd.
	auto probe = newProbe();
	check(probe && libevdev_get_fd(probe.get()) == -1);
	auto enable = [&](unsigned type, unsigned code, const void *data = nullptr) {
		check(libevdev_enable_event_code(probe.get(), type, code, data) == 0);
	};
	Description raw;
	raw.types = 1u << EV_KEY;
	for (unsigned code = 1; code <= 31; ++code) {
		raw.keys.set(code);
	}
	check(assess(raw).keyboard && !keyboardCaps(*probe, raw));
	for (unsigned code = 1; code <= 31; ++code) {
		enable(EV_KEY, code);
	}
	auto plain = keyboardCaps(*probe, raw);
	check(plain && !plain->leds && plain->volume == Range{});

	enable(EV_LED, LED_CAPSL);
	enable(EV_LED, LED_NUML);
	enable(EV_LED, LED_MAIL);
	enable(EV_REL, REL_HWHEEL_HI_RES);
	enable(EV_KEY, BTN_0);
	input_absinfo volume{};
	volume.minimum = -40;
	volume.maximum = 120;
	enable(EV_ABS, ABS_VOLUME, &volume);
	check(!keyboardCaps(*probe, raw));
	raw.types |= (1u << EV_LED) | (1u << EV_REL) | (1u << EV_ABS);
	raw.keys.set(BTN_0);
	raw.rel = uint64_t{1} << REL_HWHEEL_HI_RES;
	raw.abs = uint64_t{1} << ABS_VOLUME;
	auto media = keyboardCaps(*probe, raw);
	check(assess(raw).keyboard && media && media->leds == (LOCK_CAPS | LOCK_NUM) &&
		  media->volume == Range{-40, 120});
	auto changed = raw;
	changed.keys.set(KEY_MAX);
	check(!keyboardCaps(*probe, changed));
	changed = raw;
	changed.abs = 0;
	check(!keyboardCaps(*probe, changed));
	changed = raw;
	changed.rel |= uint64_t{1} << 63;
	check(!keyboardCaps(*probe, changed));
	enable(EV_REL, REL_X);
	check(!keyboardCaps(*probe, raw));
	check(libevdev_disable_event_code(probe.get(), EV_REL, REL_X) == 0);
	enable(EV_SW, SW_LID);
	check(!keyboardCaps(*probe, raw));

	// An unrelated descriptor must fail setup without being closed or drained.
	int pipe[2];
	check(!pipe2(pipe, O_CLOEXEC | O_NONBLOCK));
	Fd in(pipe[0]), out(pipe[1]);
	check(write(out.get(), "x", 1) == 1);
	auto invalid = newProbe();
	check(invalid && libevdev_set_fd(invalid.get(), in.get()) < 0);
	invalid.reset();
	char byte{};
	check(read(in.get(), &byte, 1) == 1 && byte == 'x');
}
void lightsAndFrames() {
	Lights lights;
	check(lights.own(LOCK_CAPS, LEDS) == Events{{EV_LED, LED_CAPSL, 1}});
	check(lights.own(LOCK_CAPS, LEDS).empty());
	lights.event(LED_CAPSL, true);
	check(!lights.read());
	lights.own(LOCK_NUM, LEDS);
	lights.event(LED_NUML, true);
	lights.event(LED_CAPSL, false);
	lights.event(LED_CAPSL, true);
	check(lights.read() == (LOCK_NUM | LOCK_CAPS));
	lights.event(16, true);
	check(!lights.read());
	lights.own(0, LEDS);
	lights.read();
	lights.event(LED_NUML, false);
	check(lights.read() == 0);

	int pipe[2];
	check(!pipe2(pipe, O_CLOEXEC | O_NONBLOCK));
	Fd in(pipe[0]), out(pipe[1]);
	Events expected = {{EV_KEY, KEY_A, 1}, {EV_ABS, ABS_VOLUME, 65535}, {EV_REL, REL_HWHEEL, -7}};
	check(writeFrame(out.get(), expected));
	expected.push_back({EV_SYN, SYN_REPORT, 0});
	Events got;
	check(readEvents(in.get(), got) && got == expected);
	check(write(out.get(), "x", 1) == 1);
	check(!readEvents(in.get(), got));
}
struct FakeLogin final : Login {
	Session user{"2", PEER.uid, "seat0", true, false, "user"};
	Session other{"3", PEER.uid, "seat0", false, false, "user"};
	Front active = test::front();
	std::optional<std::string> pidPath = "user", display = "user", current = "user";
	bool allowed = true, asked = false;
	int seen = -1;
	std::function<void()> duringQuery, duringPolicy;
	std::optional<std::string> sessionOf(uint32_t) override {
		if (duringQuery) {
			duringQuery();
		}
		return pidPath;
	}
	std::optional<std::string> displayOf(uint32_t) override { return display; }
	Session session(const std::string &path) override { return path == "user" ? user : other; }
	Front front() override { return active; }
	std::optional<std::string> frontPath() override { return current; }
	bool authorized(Peer peer, uint64_t start, int fd) override {
		check(peer.pid == PEER.pid && start == 777);
		asked = true;
		seen = fd;
		if (duringPolicy) {
			duringPolicy();
		}
		return allowed;
	}
};
std::optional<std::string> proc(uint32_t pid, std::string_view name) {
	check(pid == PEER.pid);
	if (name == "stat") {
		return "4242 (name ) (bad) S 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 777 19";
	}
	if (name == "cgroup") {
		return "0::/user.slice/session-3.scope";
	}
	if (name == "comm") {
		return "program\n";
	}
	return "binary argument";
}
void authorization() {
	check(parseConsole("tty7\n") == 7 && parseConsole(" tty11 ") == 11);
	for (auto s : {"", "tty", "tty-2", "tty9x", "pts/1"}) {
		check(!parseConsole(s));
	}
	check(!startTime("") && !startTime("10 (hi) 1 2 3"));
	check(startTime(*proc(PEER.pid, "stat")) == 777);
	check(groups("1:other:/a/b\n2:name=systemd:/a/c\n0::/a/d\n").unit == "d");
	check(groups("2:cpu:/a/b\n1:name=systemd:/a/c").unit == "c");
	check(!groups("0::/app-flatpak-a.slice/bar.scope").sandbox);
	check(printable("one\ntwo\tthree") == "one?two?three");
	check(printable("Żółć") == "Żółć" && printable("\xc2") == "?");
	for (int fault = 0; fault <= 18; ++fault) {
		FakeLogin login;
		Process process;
		bool replaced = false;
		ReadProc read = proc;
		switch (fault) {
		case 0:
			break;
		case 1:
			login.user.active = false;
			break;
		case 2:
			login.user.uid++;
			break;
		case 3:
			login.user.remote = true;
			break;
		case 4:
			login.user.kind = "greeter";
			break;
		case 5:
			login.user.seat = "seat1";
			break;
		case 6:
			login.active = {};
			break;
		case 7:
			login.pidPath = "other";
			break;
		case 8:
			login.allowed = false;
			break;
		case 9:
			process.dead = true;
			break;
		case 10:
			login.pidPath.reset();
			break;
		case 11:
			login.pidPath.reset();
			login.display = "other";
			break;
		case 12:
			login.pidPath.reset();
			login.display.reset();
			break;
		case 13:
			login.pidPath.reset();
			login.display.reset();
			login.current.reset();
			break;
		case 14:
		case 15:
		case 16:
			read = [fault](uint32_t pid, std::string_view name) -> std::optional<std::string> {
				if (name != "cgroup") {
					return proc(pid, name);
				}
				if (fault == 16) {
					return {};
				}
				return fault == 14 ? "0::/a/app-flatpak-program.scope" : "1:cpu:/snap.b.scope";
			};
			break;
		case 17:
			read = [&](uint32_t pid, std::string_view name) -> std::optional<std::string> {
				if (name == "stat" && std::exchange(replaced, true)) {
					return {};
				}
				return proc(pid, name);
			};
			break;
		case 18:
			login.active.uid++;
			break;
		}
		auto answer = admit(login, PEER, process, read);
		bool ok = fault == 0 || fault == 10 || fault == 11 || fault == 12;
		check(login.asked == (ok || fault == 8 || fault == 17));
		check(std::holds_alternative<std::string>(answer) == ok);
		if (!ok) {
			auto reason = std::get<Refusal>(answer).reason;
			check(reason == ((fault == 8 || fault == 14 || fault == 15) ? Goodbye::NotAuthorized
																		: Goodbye::NotInFront));
		}
	}
	for (int phase = 0; phase <= 3; ++phase) {
		FakeLogin login;
		Wake done;
		Process p{Fd(dup(done.fd.get()))};
		auto finish = [&] { done.poke(); };
		if (phase == 1) {
			finish();
		}
		if (phase == 2) {
			login.duringQuery = finish;
		}
		if (phase == 3) {
			login.duringPolicy = finish;
		}
		auto answer = admit(login, PEER, p, proc);
		check(std::holds_alternative<std::string>(answer) == (phase == 0));
		check(login.asked == (phase == 0 || phase == 3));
		if (login.asked) {
			check(login.seen == p.pidfd.get());
		}
	}
}
void boundedCommandLine() {
	auto gate = std::make_shared<std::promise<void>>();
	auto waiting = gate->get_future().share();
	auto read = boundedRead([waiting](uint32_t pid, std::string_view name) {
		if (name == "cmdline") {
			waiting.wait();
		}
		return proc(pid, name);
	});
	auto before = Clock::now();
	check(!read(PEER.pid, "cmdline"));
	check(!read(PEER.pid, "cmdline"));
	check(read(PEER.pid, "comm").has_value());
	check(Clock::now() < before + 2s);
	gate->set_value();
	auto end = Clock::now() + 2s;
	while (!read(PEER.pid, "cmdline")) {
		check(Clock::now() < end);
		std::this_thread::sleep_for(1ms);
	}
}
} // namespace
void systemTests() {
	wireFormat();
	capabilities();
	keyboardProbe();
	lightsAndFrames();
	authorization();
	boundedCommandLine();
}
} // namespace keyd::test
