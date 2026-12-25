#include "test.hpp"

namespace keyd::test {
namespace {
void admission() {
	{
		Fixture t;
		t.core.connected(1, {42, 2000, 100}, t.now);
		t.expectBye(Goodbye::NotInFront);
		t.core.frontChanged({Front::Nobody}, t.now);
		t.core.connected(1, PEER, t.now);
		t.expectBye(Goodbye::NotInFront);
		t.core.frontChanged({}, t.now);
		t.core.connected(1, PEER, t.now);
		t.send(hello());
		t.expect({});
		t.core.frontChanged(front(), t.now);
		auto asked = t.core.takeOutput();
		check(asked.size() == 1 && asked[0].action == Output::Admit);
		t.step(ADMISSION_TIMEOUT);
		t.expectBye(Goodbye::NoAnswer);
		t.core.admitted(1, "2", t.now);
		t.expect({});
	}
	{
		Fixture t;
		for (ConnId id = 1; id <= MAX_CALLERS; ++id) {
			t.core.connected(id, PEER, t.now);
			t.send(hello(), id);
			t.core.disconnected(id, t.now);
		}
		t.core.connected(8, PEER, t.now);
		t.expectBye(Goodbye::TooMany, 8);
		t.core.admitted(1, "2", t.now);
		t.core.connected(9, PEER, t.now);
		check(t.core.nextWake() == t.now + HELLO_TIMEOUT);
		t.step(HELLO_TIMEOUT);
		t.expectBye(Goodbye::Silent, 9);
	}
	for (auto p : {Packet{START}, Packet{HELLO, 2, 0, 0, 0, 0, 0}, Packet{STOP, 1}, Packet{0}, Packet{}}) {
		Fixture t;
		t.core.connected(1, PEER, t.now);
		t.send(p);
		t.expectBye(p.size() == 7 ? Goodbye::Version : Goodbye::Malformed);
	}
	{
		Fixture t;
		t.capture(UINT32_MAX);
		t.core.connected(2, PEER, t.now);
		t.send(hello(), 2);
		t.expectBye(Goodbye::Busy, 2);
		check(t.kbd.grabbed);
		t.core.frontChanged(front("3"), t.now);
		t.expect({released(Released::Background)});
		t.free();
		t.core.connected(2, PEER, t.now);
		t.send(hello(), 2);
		t.core.admitted(2, "3", t.now);
		auto sent = t.packets();
		check(sent.size() == 2 && sent[0][1] == uint8_t(Goodbye::Replaced) && sent[1] == welcome(0));
		t.send({START}, 2);
		t.packets();
		t.input(KEY_A, 1);
		t.expect({encode({1, 10, KEY_A, KEY_PRESS, KEY_ASK})});
	}
}
void captureLifetime() {
	for (int fail = 0; fail < 3; ++fail) {
		Fixture t;
		t.virt.failCreate = fail == 0;
		t.virt.neverAppears = fail == 1;
		t.virt.failEmit = fail == 2;
		t.admit(FEATURE_VIRTUAL_SEEN);
		t.send({START});
		if (fail == 1) {
			t.pass(VIRTUAL_APPEAR_TIMEOUT);
		}
		t.expect({released(Released::VirtualKeyboard)});
		t.free();
		t.virt.failEmit = t.virt.failCreate = t.virt.neverAppears = false;
		t.send({START});
		t.step(VIRTUAL_SETTLE - 1ms);
		t.free();
		t.step(1ms);
		check(t.kbd.grabbed);
	}
	for (int reason = 0; reason < 7; ++reason) {
		Fixture t;
		t.capture();
		t.input(KEY_LEFTSHIFT, 1);
		t.send(verdict(1, 0));
		t.input(KEY_A, 1);
		t.packets();
		switch (reason) {
		case 0:
			t.send({STOP});
			t.expect({released(Released::Stopped)});
			break;
		case 1:
			t.core.frontChanged({}, t.now);
			t.expect({released(Released::SessionUnknown)});
			break;
		case 2:
			t.core.disconnected(1, t.now);
			t.expect({});
			break;
		case 3:
			t.step(HEARTBEAT_TIMEOUT);
			t.expectBye(Goodbye::Silent);
			break;
		case 4:
			t.send(hello());
			t.expectBye(Goodbye::Malformed);
			break;
		case 5:
			t.core.sleeping(true, t.now);
			t.expect({released(Released::Background)});
			break;
		case 6:
			t.core.consoleChanged(4, t.now);
			t.expect({released(Released::Background)});
			break;
		}
		t.free();
		for (auto &[code, value] : t.virt.emitted) {
			if (value) {
				check(code == KEY_LEFTSHIFT || code == KEY_A);
			}
		}
		check(t.virt.emitted.size() == 4);
		if (reason == 6) {
			t.core.consoleChanged(7, t.now);
			t.free();
		}
		if (reason == 1 || reason == 6) {
			t.kbd.down.reset();
			t.core.frontChanged(front(), t.now);
			check(t.kbd.grabbed);
		}
		if (reason == 5) {
			t.step(30s);
			t.kbd.down.reset();
			t.core.sleeping(false, t.now);
			check(t.kbd.grabbed);
		}
	}
	Fixture t;
	t.core.consoleChanged(7, t.now);
	t.core.frontChanged(front("2", 1000, 0), t.now);
	t.capture();
	t.core.consoleChanged(4, t.now);
	t.free();
	t.core.frontChanged(front("2", 1000, 0), t.now);
	t.free();
	t.core.consoleChanged(7, t.now);
	check(t.kbd.grabbed);
}
void discovery() {
	for (bool fail : {false, true}) {
		Fixture t;
		t.kbd.atGrab = KEY_A;
		t.kbd.failUngrab = fail;
		t.admit();
		t.send({START});
		t.step(VIRTUAL_SETTLE);
		t.free();
		check(t.kbd.grabs == 1 && t.kbd.opened != fail);
		t.kbd.failUngrab = false;
		t.kbd.input(KEY_A, 0);
		t.step(KEYS_UP_RETRY);
		check(t.kbd.grabbed && t.kbd.grabs == 2);
		t.emitted({});
	}
	Fixture t;
	t.kbd.input(KEY_A, 1);
	t.admit();
	t.send({START});
	t.step(VIRTUAL_SETTLE);
	t.expect({deviceStatus(10, DeviceStatus::Waiting, 0, t.kbd.name)});
	t.kbd.busy = true;
	t.input(KEY_A, 0);
	t.expect({deviceStatus(10, DeviceStatus::Busy, 0, t.kbd.name)});
	t.kbd.busy = false;
	t.pass(BUSY_RETRY);
	check(t.kbd.grabbed);
	t.packets();
	auto &ignored = t.devices.plug(11);
	ignored.assessment = {false, Ignored::Pointer};
	auto &second = t.devices.plug(12);
	t.core.watchReady(t.now);
	t.expect({deviceStatus(11, DeviceStatus::Ignored, uint8_t(Ignored::Pointer), ignored.name),
			  deviceStatus(12, DeviceStatus::Held, 0, second.name)});
	check(!ignored.opened && second.grabbed);
	t.devices.watchDrain();
	t.devices.plug(13);
	t.pass(RESCAN_INTERVAL);
	check(t.devices.devices.at(13).grabbed);
}
void orderAndDeadlines() {
	for (bool keep : {false, true}) {
		Fixture t;
		t.capture(FEATURE_WAIT);
		t.input(KEY_A, 1);
		t.input(KEY_A, 2);
		t.input(KEY_A, 0);
		t.input(KEY_B, 1);
		t.input(KEY_B, 0);
		t.expect({encode({1, 10, KEY_A, 1, KEY_ASK}), encode({2, 10, KEY_A, 2, 0}),
				  encode({3, 10, KEY_A, 0, 0}), encode({4, 10, KEY_B, 1, KEY_ASK}),
				  encode({5, 10, KEY_B, 0, 0})});
		t.send(verdict(4, 0));
		t.send(verdict(1, VERDICT_WAIT));
		t.step(VERDICT_TIMEOUT);
		t.send(verdict(1, VERDICT_WAIT));
		check(t.core.oldestUndecided() == t.now - VERDICT_TIMEOUT);
		check(t.core.nextWake() == t.now - VERDICT_TIMEOUT + VERDICT_WAIT_TIMEOUT);
		t.emitted({});
		if (keep) {
			t.send(verdict(1, 1));
			t.emitted({{KEY_B, 1}, {KEY_B, 0}});
			t.expect({});
		} else {
			t.step(VERDICT_WAIT_TIMEOUT - VERDICT_TIMEOUT);
			t.expect({expired(1)});
			t.emitted({{KEY_A, 1}, {KEY_A, 0}, {KEY_B, 1}, {KEY_B, 0}});
		}
		t.send(verdict(1, !keep));
		t.expect({});
		check(!t.core.oldestUndecided());
	}
	for (auto p : {verdict(0, 0), verdict(2, 1), verdict(1, VERDICT_WAIT), type(KEY_A, true), latePass(1, 1),
				   Packet{SET_CONTROLLER, 1, 10}}) {
		Fixture t;
		t.capture();
		t.input(KEY_A, 1);
		t.send(p);
		t.expectBye(Goodbye::Malformed);
		t.free();
	}
	for (bool wait : {false, true}) {
		Fixture t;
		t.capture(FEATURE_WAIT);
		uint64_t seq = 1;
		for (int i = 0; i < (wait ? 2 : 10); ++i, seq += 2) {
			t.input(KEY_A, 1);
			t.input(KEY_A, 0);
			if (wait) {
				t.send(verdict(seq, VERDICT_WAIT));
			}
			t.send(beat());
			t.step(wait ? VERDICT_WAIT_TIMEOUT : VERDICT_TIMEOUT);
		}
		t.expectBye(Goodbye::Unanswered);
		t.free();
	}
	Fixture t;
	t.capture();
	t.input(KEY_T, 1);
	t.now += 2s;
	check(t.core.thawed(t.now));
	t.step(VERDICT_TIMEOUT - 1ms);
	t.emitted({});
	check(!t.core.thawed(t.now));
	t.step(1ms);
	t.emitted({{KEY_T, 1}});
	t.core.sleeping(true, t.now);
	check(t.core.thawed(t.now));
	t.core.sleeping(false, t.now);
	check(t.core.thawed(t.now + SLEEP_GRACE));
	check(t.core.thawed(t.now + FREEZE_FORGIVEN_EVERY));
}
// Known limitation from the original helper. Early release uses physical
// modifier codes. If the desktop maps Menu to Control, releasing Menu while
// C awaits a verdict can still turn Ctrl+C into a plain C in the application.
void releases() {
	for (auto c : {KEY_A, KEY_LEFTALT, KEY_CAPSLOCK, KEY_INSERT}) {
		Fixture t;
		t.capture(FEATURE_WAIT);
		t.input(c, 1);
		t.send(verdict(1, 0));
		t.input(KEY_T, 1);
		t.send(verdict(2, VERDICT_WAIT));
		t.input(c, 0);
		check(t.virt.down[c] == (c == KEY_LEFTALT || c == KEY_CAPSLOCK));
		t.input(c, 1);
		t.input(c, 0);
		t.send(verdict(4, 0));
		t.send(verdict(2, 1));
		t.emitted({{c, 1}, {c, 0}, {c, 1}, {c, 0}});
	}
	Fixture t;
	t.devices.plug(11);
	t.capture();
	t.input(KEY_A, 1);
	t.input(KEY_A, 1, 11);
	t.send(verdict(1, 0));
	t.send(verdict(2, 0));
	t.input(KEY_A, 0);
	t.emitted({{KEY_A, 1}});
	t.devices.unplug(11);
	t.core.keyboardReady(11, t.now);
	t.emitted({{KEY_A, 1}, {KEY_A, 0}});
	auto p = t.packets();
	check(p[p.size() - 2] == encode({4, 11, KEY_A, 0, KEY_SYNTHETIC}) &&
		  p.back()[5] == uint8_t(DeviceStatus::Gone));
}
void resync() {
	for (auto code : {KEY_LEFTSHIFT, KEY_RIGHTCTRL, KEY_LEFTALT, KEY_LEFTMETA, KEY_CAPSLOCK, KEY_INSERT,
					  KEY_KP0, KEY_A}) {
		for (bool num : {false, true}) {
			for (bool used : {false, true}) {
				Fixture t;
				t.kbd.leds = num ? LOCK_NUM : 0;
				t.capture();
				t.kbd.down.set(code);
				t.lost();
				bool found = modifies(code) && !(num && code == KEY_KP0);
				if (found) {
					t.expect({encode({1, 10, uint16_t(code), 1, KEY_SYNTHETIC | KEY_ASK})});
					t.send(verdict(1, 0));
				} else {
					t.expect({});
				}
				check(t.virt.down[code] == (code == KEY_CAPSLOCK));
				if (used) {
					t.input(KEY_T, 1);
					t.send(verdict(found ? 2 : 1, 0));
					check(t.virt.down[code] == (found && code != KEY_INSERT && code != KEY_KP0));
					t.input(KEY_T, 0);
				}
				t.input(code, 0);
				check(t.virt.down.none());
				if (!used && code != KEY_CAPSLOCK) {
					t.emitted({});
				}
				t.input(code, 1);
				t.step(VERDICT_TIMEOUT);
				check(t.virt.down[code]);
			}
		}
	}
	Fixture t;
	t.capture();
	t.input(KEY_A, 1);
	t.send(verdict(1, 0));
	t.packets();
	t.kbd.down.reset(KEY_A).set(KEY_RIGHTCTRL).set(KEY_LEFTSHIFT);
	t.lost();
	t.expect({encode({2, 10, KEY_A, 0, KEY_SYNTHETIC}),
			  encode({3, 10, KEY_LEFTSHIFT, 1, KEY_ASK | KEY_SYNTHETIC}),
			  encode({4, 10, KEY_RIGHTCTRL, 1, KEY_ASK | KEY_SYNTHETIC})});
	t.input(KEY_T, 1);
	t.step(VERDICT_TIMEOUT);
	t.expect({encode({5, 10, KEY_T, 1, KEY_ASK}), expired(3), expired(4), expired(5)});
	t.emitted({{KEY_A, 1}, {KEY_A, 0}, {KEY_LEFTSHIFT, 1}, {KEY_RIGHTCTRL, 1}, {KEY_T, 1}});
	t.kbd.failKeys = true;
	t.lost();
	t.free();
}
// Exhaust every order, split point, device assignment and missing interval
// of the emergency chord. Count unseen presses recovered via EVIOCGKEY.
void emergencyChord() {
	for (auto enter : {KEY_ENTER, KEY_KPENTER}) {
		std::array<uint16_t, 3> codes = {KEY_ESC, KEY_BACKSPACE, uint16_t(enter)};
		do {
			for (int mask = 0; mask < 8; ++mask) {
				for (int loss = 0; loss <= 3; ++loss) {
					Fixture t;
					t.devices.plug(11);
					t.capture(FEATURE_WAIT);
					for (int j = 0; j < 3; ++j) {
						int n = 10 + ((mask >> j) & 1);
						auto &d = t.devices.devices.at(n);
						d.input(codes[j], 1);
						if (j < loss) {
							d.overflow();
						}
						t.core.keyboardReady(n, t.now);
						if (j < 2) {
							check(t.kbd.grabbed);
						}
					}
					auto out = t.packets();
					check(!out.empty() && out.back() == released(Released::Emergency));
					t.free();
					t.emitted({});
					t.send(beat());
					t.free();
				}
			}
		} while (std::next_permutation(codes.begin(), codes.end()));
	}
	Fixture t;
	t.capture();
	t.kbd.input(KEY_ESC, 1);
	t.kbd.input(KEY_BACKSPACE, 1);
	t.kbd.input(KEY_ENTER, 1);
	t.kbd.input(KEY_T, 1);
	t.kbd.input(KEY_T, 0);
	t.core.keyboardReady(10, t.now);
	t.free();
	t.emitted({{KEY_T, 1}, {KEY_T, 0}});
	t.expect({encode({1, 10, KEY_ESC, 1, KEY_ASK}), encode({2, 10, KEY_BACKSPACE, 1, KEY_ASK}),
			  encode({3, 10, KEY_T, 1, 0}), encode({4, 10, KEY_T, 0, 0}), released(Released::Emergency)});
}
void typing() {
	for (uint8_t mode : {TYPE_DECIDE, TYPE_INJECT}) {
		Fixture t;
		t.admit(FEATURE_TYPING | FEATURE_WAIT);
		t.send(type(KEY_A, true, mode));
		t.expect({typed(1, 0, TYPED_REFUSED_STATE)});
		t.send({START});
		t.step(VIRTUAL_SETTLE);
		t.packets();
		t.send(type(KEY_A, false, mode));
		t.expect({typed(1, 0, TYPED_NOT_DOWN)});
		t.send(type(KEY_A, true, mode));
		if (mode == TYPE_DECIDE) {
			t.expect({encode({1, TYPED_DEVICE, KEY_A, 1, KEY_ASK | KEY_TYPED})});
			t.send(verdict(1, VERDICT_WAIT));
			t.step(VERDICT_TIMEOUT);
			t.emitted({});
			t.send(verdict(1, 0));
		}
		t.expect({typed(1, mode == TYPE_DECIDE ? 1 : 0, TYPED_OUT)});
		t.send(type(KEY_A, true, mode));
		t.expect({typed(1, 0, TYPED_REFUSED_KEY)});
		t.send(type(KEY_A, false, mode));
		if (mode == TYPE_DECIDE) {
			t.expect({encode({2, TYPED_DEVICE, KEY_A, 0, KEY_TYPED}), typed(1, 2, TYPED_OUT)});
		} else {
			t.expect({typed(1, 0, TYPED_OUT)});
		}
		t.emitted({{KEY_A, 1}, {KEY_A, 0}});
		t.input(KEY_B, 1);
		t.send(type(KEY_T, true, mode));
		t.send(type(KEY_T, false, mode));
		t.send({STOP});
		auto p = t.packets();
		check(p.size() >= 4 && p[p.size() - 2].back() == TYPED_LOST && p[p.size() - 3].back() == TYPED_LOST);
		t.free();
		t.emitted({{KEY_A, 1}, {KEY_A, 0}, {KEY_B, 1}, {KEY_B, 0}});
	}
	Fixture t;
	t.capture(FEATURE_TYPING);
	for (uint16_t code = 0; code <= KEY_MAX; ++code) {
		if (isVirtualKey(code)) {
			t.send(type(code, true));
			t.expect({typed(1, 0, typeable(code) ? TYPED_OUT : TYPED_REFUSED_KEY)});
			if (typeable(code)) {
				t.send(type(code, false));
				t.expect({typed(1, 0, TYPED_OUT)});
				t.step(20ms);
			}
		}
	}
	t.input(KEY_ESC, 1);
	t.input(KEY_BACKSPACE, 1);
	t.send(type(KEY_ENTER, true));
	t.step(VERDICT_TIMEOUT);
	check(t.kbd.grabbed && t.virt.down[KEY_ENTER]);
}
void typingLimits() {
	Fixture t;
	t.capture(FEATURE_TYPING);
	for (unsigned i = 0; i < TYPED_BURST / 2; i++) {
		t.send(type(KEY_A, true));
		t.send(type(KEY_A, false));
		t.expect({typed(1, 0, TYPED_OUT), typed(1, 0, TYPED_OUT)});
	}
	t.send(type(KEY_A, true));
	t.expect({typed(1, 0, TYPED_REFUSED_FULL)});
	t.step(10ms);
	t.send(type(KEY_A, true));
	t.send(type(KEY_A, false));
	t.expect({typed(1, 0, TYPED_OUT), typed(1, 0, TYPED_OUT)});
	t.pass(2s);
	t.input(KEY_A, 1);
	t.packets();
	for (size_t i = 0; i < TYPED_WAITING_LIMIT; ++i) {
		t.send(type(TYPEABLE[i], true));
	}
	t.expect({});
	t.send(type(TYPEABLE[TYPED_WAITING_LIMIT], true));
	t.expect({typed(1, 0, TYPED_REFUSED_FULL)});
	t.send(type(TYPEABLE[0], false));
	t.send(verdict(1, 1));
	auto p = t.packets();
	check(p.size() == TYPED_WAITING_LIMIT + 1 && p.back() == typed(1, 0, TYPED_OUT));
	t.send({STOP});
	t.free();
}
Packet moveTo(uint16_t x, uint16_t y) {
	return {POINTER_MOVE, 15, 0, 0, 0, uint8_t(x), uint8_t(x >> 8), uint8_t(y), uint8_t(y >> 8)};
}
Packet click(uint8_t button, bool press) {
	return {POINTER_BUTTON, 16, 0, 0, 0, button, uint8_t(press)};
}
void pointerAdmission() {
	for (auto request : {moveTo(1, 2), click(POINTER_LEFT, true)}) {
		Fixture t;
		t.capture(FEATURE_TYPING);
		check(!t.devices.pointer.made);
		t.send(request);
		t.expectBye(Goodbye::Malformed);
		t.free();
	}
	{
		// A refused or stale admission must not create even a temporary device.
		Fixture t;
		t.core.connected(1, PEER, t.now);
		t.send(hello(FEATURE_POINTER));
		t.core.frontChanged(front("3"), t.now);
		t.core.admitted(1, "2", t.now);
		t.expect({welcome(0)});
		check(!t.devices.pointer.made);
	}
	{
		// Missing optional descriptor: the keyboard and all its features still work.
		Fixture t;
		t.devices.pointer.failCreate = true;
		t.core.connected(1, PEER, t.now);
		t.send(hello(FEATURE_TYPING | FEATURE_POINTER));
		t.core.admitted(1, "2", t.now);
		t.expect({welcome(FEATURE_TYPING)});
		t.send({START});
		t.step(VIRTUAL_SETTLE);
		check(t.kbd.grabbed);
		t.packets();
		t.send(type(KEY_A, true));
		t.expect({typed(1, 0, TYPED_OUT)});
	}
	{
		Fixture t;
		t.devices.pointer.neverAppears = true;
		t.admit(FEATURE_POINTER);
		t.send(moveTo(2, 1));
		t.expect({pointed(15, POINTED_REFUSED_STATE)});
		t.send({START});
		t.step(VIRTUAL_SETTLE);
		check(t.kbd.grabbed);
		t.packets();
		t.send(click(POINTER_LEFT, true));
		t.expect({pointed(16, POINTED_REFUSED_STATE)});
		t.pass(VIRTUAL_APPEAR_TIMEOUT);
		t.send(moveTo(2, 1));
		t.expect({pointed(15, POINTED_LOST)});
		check(!t.devices.pointer.exists && t.kbd.grabbed);
	}
}
void pointerFrames() {
	Fixture t;
	t.capture(FEATURE_POINTER);
	auto &p = t.devices.pointer;
	check(p.exists && p.made == 1 && p.frames.empty());
	t.send(moveTo(0, 0));
	t.send(moveTo(65535, 32767));
	t.send(moveTo(65535, 32767));
	t.expect({pointed(15, POINTED_OUT), pointed(15, POINTED_OUT), pointed(15, POINTED_OUT)});
	check(p.frames == std::vector<Events>{
						  {{EV_ABS, ABS_X, 1}},
						  {{EV_ABS, ABS_X, 0}, {EV_ABS, ABS_Y, 0}},
						  {{EV_ABS, ABS_X, 65535}, {EV_ABS, ABS_Y, 32767}},
						  {{EV_ABS, ABS_X, 65534}},
						  {{EV_ABS, ABS_X, 65535}, {EV_ABS, ABS_Y, 32767}},
					  });
	for (auto button : {POINTER_LEFT, POINTER_RIGHT, POINTER_MIDDLE}) {
		t.send(click(button, false));
		t.send(click(button, true));
		t.send(click(button, true));
		t.send(click(button, false));
		t.expect({pointed(16, POINTED_NOT_DOWN), pointed(16, POINTED_OUT),
				  pointed(16, POINTED_REFUSED_BUTTON), pointed(16, POINTED_OUT)});
	}
	check(p.emitted == std::vector<std::pair<uint16_t, int>>{
						   {BTN_LEFT, 1}, {BTN_LEFT, 0}, {BTN_RIGHT, 1},
						   {BTN_RIGHT, 0}, {BTN_MIDDLE, 1}, {BTN_MIDDLE, 0}});
	check(t.virt.frames.empty() && p.down.none());
}
void pointerLimits() {
	Fixture t;
	t.capture(FEATURE_POINTER | FEATURE_TYPING);
	t.send(click(POINTER_RIGHT, true));
	t.expect({pointed(16, POINTED_OUT)});
	for (uint32_t i = 1; i < POINTER_BURST; ++i) {
		t.send(moveTo(i, 0));
		t.expect({pointed(15, POINTED_OUT)});
	}
	t.send(moveTo(1, 1));
	t.send(click(POINTER_LEFT, true));
	t.send(click(POINTER_RIGHT, false));
	t.expect({pointed(15, POINTED_REFUSED_FULL), pointed(16, POINTED_REFUSED_FULL), pointed(16, POINTED_OUT)});
	check(t.devices.pointer.down.none());
	t.send(type(KEY_A, true));
	t.expect({typed(1, 0, TYPED_OUT)});
	t.step(20ms);
	t.send(click(POINTER_LEFT, true));
	t.expect({pointed(16, POINTED_OUT)});
	t.input(KEY_LEFTALT, 1);
	t.send(verdict(1, 0));
	t.input(KEY_SYSRQ, 1);
	t.send(verdict(2, 0));
	t.packets();
	t.send(click(POINTER_MIDDLE, true));
	t.send(click(POINTER_LEFT, false));
	t.expect({pointed(16, POINTED_REFUSED_BUTTON), pointed(16, POINTED_OUT)});
	check(t.devices.pointer.down.none());
}
void pointerLoss() {
	for (int cause = 0; cause < 9; ++cause) {
		Fixture t;
		t.capture(FEATURE_POINTER);
		auto &p = t.devices.pointer;
		t.send(click(POINTER_LEFT, true));
		t.send(click(POINTER_RIGHT, true));
		check(p.down[BTN_LEFT] && p.down[BTN_RIGHT]);
		switch (cause) {
		case 0:
			t.send({STOP});
			break;
		case 1:
			t.core.disconnected(1, t.now);
			break;
		case 2:
			t.core.frontChanged(front("3"), t.now);
			break;
		case 3:
			t.core.consoleChanged(8, t.now);
			break;
		case 4:
			t.core.sleeping(true, t.now);
			break;
		case 5:
			t.step(HEARTBEAT_TIMEOUT);
			break;
		case 6:
			t.report({{EV_KEY, KEY_ESC, 1}, {EV_KEY, KEY_BACKSPACE, 1}, {EV_KEY, KEY_ENTER, 1}});
			break;
		case 7:
			t.virt.failRead = true;
			t.core.virtualReady(t.now);
			break;
		case 8:
			t.send({POINTER_BUTTON});
			break;
		}
		t.free();
		check(p.down.none() && p.emitted.size() == 4);
		check(!p.exists == (cause == 1 || cause == 5 || cause == 8));
		if (p.exists) {
			t.packets();
			t.send(click(POINTER_LEFT, false));
			t.send(click(POINTER_RIGHT, true));
			t.send(moveTo(1, 1));
			t.expect({pointed(16, POINTED_NOT_DOWN), pointed(16, POINTED_REFUSED_STATE),
					  pointed(15, POINTED_REFUSED_STATE)});
		}
	}
	// Neither a failed move nor a failed release can leave a drag or produce a late click.
	for (auto request : {moveTo(1, 1), click(POINTER_LEFT, false)}) {
		Fixture t;
		t.capture(FEATURE_POINTER);
		t.send(click(POINTER_LEFT, true));
		t.devices.pointer.failEmit = true;
		t.send(request);
		t.send(click(POINTER_RIGHT, true));
		t.expect({pointed(16, POINTED_OUT), pointed(request[1], POINTED_LOST), pointed(16, POINTED_LOST)});
		check(!t.devices.pointer.exists && t.devices.pointer.down.none());
		check(t.kbd.grabbed && t.virt.exists);
	}
}
void sysrq() {
	for (auto alt : {KEY_LEFTALT, KEY_RIGHTALT}) {
		for (uint8_t mode : {TYPE_DECIDE, TYPE_INJECT}) {
			for (bool synthetic : {false, true}) {
				Fixture t;
				t.capture(FEATURE_TYPING);
				if (synthetic) {
					t.kbd.down.set(alt);
					t.lost();
				} else {
					t.input(alt, 1);
				}
				t.send(type(KEY_SYSRQ, true, mode));
				t.packets();
				t.send(verdict(1, 0));
				if (mode == TYPE_DECIDE) {
					t.send(verdict(2, 0));
				}
				t.expect({typed(1, mode == TYPE_DECIDE ? 2 : 0, TYPED_REFUSED_KEY)});
				t.send(type(KEY_SYSRQ, true, mode));
				t.expect({typed(1, 0, TYPED_REFUSED_KEY)});
				check(!t.virt.down[KEY_SYSRQ]);
			}
			Fixture t;
			t.capture(FEATURE_TYPING);
			t.input(KEY_SYSRQ, 1);
			t.send(verdict(1, 0));
			t.packets();
			t.send(type(alt, true, mode));
			t.expect({typed(1, 0, TYPED_REFUSED_KEY)});
			t.input(KEY_SYSRQ, 0);
			t.input(alt, 1);
			t.send(verdict(3, 0));
			t.input(KEY_SYSRQ, 1);
			t.send(verdict(4, 0));
			t.input(KEY_SYSRQ, 0);
			t.packets();
			t.send(type(KEY_T, true, mode));
			t.expect({typed(1, 0, TYPED_REFUSED_KEY)});
			t.virt.failOnce.emplace(alt, 0);
			t.input(alt, 0);
			t.free();
			check(!t.virt.exists);
		}
	}
}
void latePasses() {
	for (bool keep : {false, true}) {
		for (bool lift : {false, true}) {
			for (bool typedKey : {false, true}) {
				Fixture t;
				t.capture(FEATURE_LATE_PASS | FEATURE_TYPING);
				t.input(KEY_LEFTALT, 1);
				t.send(verdict(1, 1));
				if (typedKey) {
					t.send(type(KEY_T, true, TYPE_DECIDE));
				} else {
					t.input(KEY_T, 1);
				}
				if (lift) {
					t.input(KEY_LEFTALT, 0);
				}
				t.send(latePass(1, 2));
				t.emitted({});
				t.send(verdict(2, keep));
				check(t.virt.down[KEY_LEFTALT] == !lift);
				check(t.virt.down[KEY_T] == !keep);
				check(!t.virt.emitted.empty() && t.virt.emitted.front().first == KEY_LEFTALT);
				t.send({STOP});
				t.free();
			}
		}
	}
	for (auto code : {KEY_CAPSLOCK, KEY_A, KEY_LEFTALT}) {
		Fixture t;
		t.capture(FEATURE_LATE_PASS);
		t.input(code, 1);
		t.send(verdict(1, 1));
		t.input(KEY_T, 1);
		t.send(latePass(1, 2));
		if (code == KEY_LEFTALT) {
			t.send(latePass(1, 2));
		}
		t.expectBye(Goodbye::Malformed);
		t.free();
	}
	Fixture t;
	t.capture(FEATURE_LATE_PASS);
	t.input(KEY_LEFTALT, 1);
	t.send(verdict(1, 1));
	for (size_t i = 0; i < LATE_PASS_RECALL; ++i) {
		t.input(KEY_LEFTALT, 2);
	}
	t.input(KEY_A, 1);
	t.send(latePass(1, LATE_PASS_RECALL + 2));
	t.send(verdict(LATE_PASS_RECALL + 2, 0));
	t.emitted({{KEY_A, 1}});
}
void probesAndLights() {
	for (auto state : {0, 1, 2, 3, 7, 31}) {
		for (bool drain : {false, true}) {
			Fixture t;
			t.admit(FEATURE_VIRTUAL_SEEN);
			t.send({START});
			check(t.virt.leds == 31);
			t.virt.desktop(state);
			if (drain) {
				t.core.virtualReady(t.now);
			}
			t.step(VIRTUAL_SETTLE);
			auto p = t.packets();
			bool seen = state != 31;
			check(std::ranges::count(p, Packet{VIRTUAL, seen ? VIRTUAL_SEEN : VIRTUAL_UNSEEN}) == 1);
			check(t.virt.leds == (seen ? state : 0) && t.kbd.leds == t.virt.leds);
			t.virt.desktop(LOCK_SCROLL);
			t.core.virtualReady(t.now);
			t.expect({locks(LOCK_SCROLL)});
			check(t.kbd.leds == LOCK_SCROLL);
			t.core.frontChanged(front("3"), t.now);
			t.virt.desktop(LOCK_CAPS);
			t.core.virtualReady(t.now);
			t.core.frontChanged(front(), t.now);
			auto later = t.packets();
			for (auto &msg : later) {
				check(msg.front() != LOCKS && msg.front() != VIRTUAL);
			}
		}
	}
	Fixture t;
	t.admit(FEATURE_VIRTUAL_SEEN);
	t.send({START});
	t.core.frontChanged(front("3"), t.now);
	t.virt.desktop(LOCK_NUM);
	t.core.virtualReady(t.now);
	t.core.frontChanged(front(), t.now);
	t.step(VIRTUAL_SETTLE);
	auto p = t.packets();
	check(std::ranges::count(p, Packet{VIRTUAL, VIRTUAL_OLD}) == 1);
	t.virt.failRead = true;
	t.core.virtualReady(t.now);
	t.expect({released(Released::VirtualKeyboard)});
	t.free();
}
void consumerControls() {
	Fixture t;
	t.devices.plug(11);
	t.capture();
	t.input(KEY_A, 1);
	t.report({{EV_REL, REL_HWHEEL, 1},
			  {EV_REL, REL_HWHEEL_HI_RES, 120},
			  {EV_ABS, ABS_VOLUME, 4095},
			  {EV_KEY, BTN_0, 1}});
	t.report({{EV_ABS, ABS_MISC, 10}, {EV_REL, REL_X, 1}, {EV_KEY, BTN_LEFT, 1}});
	t.expect({encode({1, 10, KEY_A, 1, KEY_ASK})});
	check(t.virt.frames.empty());
	t.send(verdict(1, 1));
	check(t.virt.frames == std::vector<Events>{{{EV_REL, REL_HWHEEL, 1},
												{EV_REL, REL_HWHEEL_HI_RES, 120},
												{EV_ABS, ABS_VOLUME, VOLUME_MAX},
												{EV_KEY, BTN_0, 1}}});
	t.input(BTN_0, 1, 11);
	t.input(BTN_0, 0);
	check(t.virt.down[BTN_0]);
	t.devices.unplug(11);
	t.core.keyboardReady(11, t.now);
	t.emitted({{BTN_0, 1}, {BTN_0, 0}});
	t.input(BTN_0, 1);
	t.lost();
	check(t.virt.down[BTN_0]);
	t.kbd.down.reset(BTN_0);
	t.lost();
	check(!t.virt.down[BTN_0]);
	t.kbd.report({{EV_REL, REL_HWHEEL, 2}, {EV_KEY, BTN_0, 1}});
	t.send({STOP});
	t.free();
	check(t.virt.frames.back() == Events{{EV_KEY, BTN_0, 0}});
}
void controller() {
	for (uint8_t mode : {CONTROLLER_BUTTONS, CONTROLLER_BUTTONS_AND_STICKS}) {
		for (int zone : {0, 5, 25, 85, 90, 95}) {
			Fixture t;
			auto &pad = t.devices.plug(11);
			pad.controller = true;
			pad.axes[ABS_X] = {-32768, 32767};
			pad.axes[ABS_Z] = {0, 255};
			t.admit(FEATURE_CONTROLLER);
			t.send({SET_CONTROLLER, mode, uint8_t(zone)});
			check(pad.opened && !pad.grabbed && !t.kbd.opened && t.devices.watching);
			auto report = [&](uint16_t kind, uint16_t code, int value) {
				pad.report({{kind, code, value}});
				t.core.controllerReady(11, t.now);
			};
			report(EV_KEY, BTN_GAMEPAD, 1);
			report(EV_KEY, BTN_GAMEPAD, 2);
			report(EV_KEY, BTN_GAMEPAD, 0);
			report(EV_ABS, ABS_HAT0X, -1);
			report(EV_ABS, ABS_HAT0X, -1);
			report(EV_ABS, ABS_HAT0X, 1);
			auto buttons = t.packets();
			check(buttons == std::vector<Packet>(3, {CONTROLLER_INPUT, CONTROLLER_KIND_BUTTON}));
			report(EV_ABS, ABS_X, 32767);
			report(EV_ABS, ABS_X, 32767);
			report(EV_ABS, ABS_X, 0);
			report(EV_ABS, ABS_X, -32768);
			report(EV_ABS, ABS_Z, 255);
			auto axes = t.packets();
			check(axes == std::vector<Packet>(mode == CONTROLLER_BUTTONS ? 0 : 3,
											  {CONTROLLER_INPUT, CONTROLLER_KIND_AXIS}));
			t.core.consoleChanged(4, t.now);
			check(!pad.opened && !t.devices.watching);
		}
	}
}
} // namespace
void coreTests() {
	admission();
	captureLifetime();
	discovery();
	orderAndDeadlines();
	releases();
	resync();
	emergencyChord();
	typing();
	typingLimits();
	pointerAdmission();
	pointerFrames();
	pointerLimits();
	pointerLoss();
	sysrq();
	latePasses();
	probesAndLights();
	consumerControls();
	controller();
}
} // namespace keyd::test
