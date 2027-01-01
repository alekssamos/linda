#pragma once
#include "core.hpp"
#include <cassert>
#include <sys/eventfd.h>

// Synthetic devices only. Each mock exposes a pollable descriptor so the real
// server loop can be driven without opening a device or talking to logind.
namespace keyd::test {
struct Wake {
	Fd fd{eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK)};
	Wake() { assert(fd); }
	void poke() { assert(eventfd_write(fd.get(), 1) == 0); }
	void drain() {
		eventfd_t n;
		while (!eventfd_read(fd.get(), &n)) {
		}
	}
};
struct Physical {
	Wake wake;
	Assessment assessment{true};
	std::string name = "test keyboard";
	bool controller = false;
	bool opened = false, grabbed = false, gone = false, busy = false, failUngrab = false, failKeys = false;
	size_t grabs = 0;
	uint16_t leds = 0;
	std::optional<uint16_t> atGrab;
	KeySet down;
	Events queue;
	Range volume{0, 4095};
	std::map<uint16_t, Range> axes;
	void push(InputEvent event) {
		if (event.kind == EV_KEY && event.code < KEY_CNT && event.value != KEY_REPEAT) {
			down[event.code] = event.value;
		}
		if (opened && !gone) {
			queue.push_back(event);
		}
	}
	void report(std::initializer_list<InputEvent> events) {
		for (auto e : events) {
			push(e);
		}
		finish();
	}
	void finish() {
		push({EV_SYN, SYN_REPORT, 0});
		if (opened && !gone) {
			wake.poke();
		}
	}
	void input(uint16_t code, int value) { report({{EV_KEY, code, value}}); }
	void overflow() {
		queue.clear();
		report({{EV_SYN, SYN_DROPPED, 0}});
	}
	bool read(Events &events) {
		wake.drain();
		if (gone) {
			return false;
		}
		for (auto e : queue) {
			if (!controller && e.kind == EV_ABS && e.code == ABS_VOLUME) {
				e.value = scaleVolume(e.value, volume.first, volume.second);
			}
			events.push_back(e);
		}
		queue.clear();
		return true;
	}
};
struct MockKeyboard final : Keyboard {
	Physical &d;
	explicit MockKeyboard(Physical &p) : d(p) {
		assert(!d.opened);
		d.opened = true;
	}
	~MockKeyboard() override {
		d.opened = d.grabbed = false;
		d.queue.clear();
	}
	int fd() const override { return d.wake.fd.get(); }
	bool read(Events &events) override { return d.read(events); }
	std::optional<KeySet> keysDown() const override {
		if (d.gone || d.failKeys) {
			return {};
		}
		std::erase_if(d.queue, [](auto &e) { return e.kind == EV_KEY; });
		return d.down;
	}
	Grab grab() override {
		if (d.gone) {
			return Grab::Gone;
		}
		if (d.busy) {
			return Grab::Busy;
		}
		d.grabbed = true;
		++d.grabs;
		if (auto code = std::exchange(d.atGrab, {})) {
			d.push({EV_KEY, *code, 1});
		}
		return Grab::Held;
	}
	bool ungrab() override {
		if (d.failUngrab) {
			return false;
		}
		d.grabbed = false;
		return true;
	}
	std::optional<uint16_t> leds() const override { return d.leds; }
	bool setLeds(uint16_t state) override {
		d.leds = state;
		return true;
	}
};
struct MockController final : Controller {
	Physical &d;
	explicit MockController(Physical &p) : d(p) {
		assert(!d.opened);
		d.opened = true;
	}
	~MockController() override {
		d.opened = false;
		d.queue.clear();
	}
	int fd() const override { return d.wake.fd.get(); }
	bool read(Events &events) override { return d.read(events); }
	std::optional<Range> axisRange(uint16_t code) const override {
		if (d.axes.contains(code)) {
			return d.axes.at(code);
		}
		return {};
	}
};
struct Virtual {
	Wake wake;
	bool exists = false, failCreate = false, neverAppears = false, failEmit = false, failRead = false;
	size_t made = 0;
	std::optional<std::pair<uint16_t, int>> failOnce;
	KeySet down;
	std::vector<std::pair<uint16_t, int>> emitted;
	std::vector<Events> frames;
	uint16_t leds = 0;
	std::vector<uint16_t> own;
	std::vector<std::pair<uint16_t, bool>> handed;
	void writeLight(uint16_t code, bool on) {
		if (bool(leds & (1u << code)) != on) {
			leds ^= 1u << code;
			handed.emplace_back(code, on);
		}
		wake.poke();
	}
	void desktop(uint16_t state) {
		for (auto code : LEDS) {
			writeLight(code, state & (1u << code));
		}
	}
};
struct MockVirtual final : VirtualKeyboard {
	Virtual &v;
	Lights lights;
	explicit MockVirtual(Virtual &device) : v(device) {
		assert(!v.exists);
		v.exists = true;
		++v.made;
	}
	~MockVirtual() override {
		for (uint16_t c = 0; c < KEY_CNT; ++c) {
			if (v.down[c]) {
				v.emitted.emplace_back(c, 0);
			}
		}
		v.down.reset();
		v.exists = false;
		v.handed.clear();
		v.leds = 0;
	}
	int fd() const override { return v.wake.fd.get(); }
	std::optional<bool> appeared() override { return !v.neverAppears; }
	bool emit(uint16_t code, int value) override {
		if (v.failEmit) {
			return false;
		}
		if (v.failOnce == std::make_pair(code, value)) {
			v.failOnce.reset();
			return false;
		}
		v.emitted.emplace_back(code, value);
		v.down[code] = value;
		return true;
	}
	bool emitFrame(std::span<const InputEvent> frame) override {
		if (v.failEmit) {
			return false;
		}
		for (auto e : frame) {
			if (e.kind == EV_KEY && !emit(e.code, e.value)) {
				return false;
			}
		}
		v.frames.emplace_back(frame.begin(), frame.end());
		return true;
	}
	void takeLeds() {
		v.wake.drain();
		for (auto [code, on] : v.handed) {
			lights.event(code, on);
		}
		v.handed.clear();
	}
	bool readLeds(std::optional<uint16_t> &change) override {
		if (v.failRead) {
			return false;
		}
		takeLeds();
		change = lights.read();
		return true;
	}
	bool setOwnLeds(uint16_t state) override {
		takeLeds();
		if (v.failEmit) {
			return false;
		}
		v.own.push_back(state);
		for (auto e : lights.own(state, LEDS)) {
			v.writeLight(e.code, e.value);
		}
		return true;
	}
};
struct MockDevices final : Devices {
	std::map<uint32_t, Physical> devices;
	Virtual virt, pointer;
	Wake wake;
	bool watching = false, changed = false, failOpen = false, failScan = false;
	Physical &plug(uint32_t n = 10) {
		auto [it, ok] = devices.try_emplace(n);
		assert(ok);
		changed = true;
		if (watching) {
			wake.poke();
		}
		return it->second;
	}
	void unplug(uint32_t n) {
		auto &d = devices.at(n);
		d.gone = true;
		d.grabbed = false;
		changed = true;
		d.wake.poke();
		if (watching) {
			wake.poke();
		}
	}
	std::optional<std::vector<Found>> scan(bool controllers) override {
		if (failScan) {
			return {};
		}
		if (!controllers) {
			changed = false;
		}
		std::vector<Found> result;
		for (auto &[n, d] : devices) {
			if (!d.gone && d.controller == controllers) {
				result.push_back({n, {}, d.name, d.assessment});
			}
		}
		return result;
	}
	std::unique_ptr<Keyboard> open(const Found &found) override {
		if (failOpen) {
			return {};
		}
		return std::make_unique<MockKeyboard>(devices.at(found.number));
	}
	std::unique_ptr<Controller> openController(const Found &found) override {
		if (failOpen) {
			return {};
		}
		return std::make_unique<MockController>(devices.at(found.number));
	}
	std::unique_ptr<VirtualKeyboard> createVirtual() override {
		if (virt.failCreate) {
			return {};
		}
		return std::make_unique<MockVirtual>(virt);
	}
	std::unique_ptr<VirtualOutput> createPointer() override {
		if (pointer.failCreate) {
			return {};
		}
		return std::make_unique<MockVirtual>(pointer);
	}
	bool watch(bool on) override {
		watching = on;
		return true;
	}
	int watchFd() const override { return watching ? wake.fd.get() : -1; }
	bool watchDrain() override {
		wake.drain();
		return std::exchange(changed, false);
	}
};
} // namespace keyd::test
