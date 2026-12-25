#pragma once
#include "common.hpp"
#include "keys.hpp"

namespace keyd {
struct InputEvent {
	uint16_t kind, code;
	int32_t value;
	bool operator==(const InputEvent &) const = default;
};
using Events = std::vector<InputEvent>;
using Range = std::pair<int, int>;
struct Found {
	uint32_t number;
	std::string node, name;
	Assessment assessment;
};

enum class Grab { Held, Busy, Gone, Error };
struct Device {
	virtual ~Device() = default;
	virtual int fd() const = 0;
	virtual bool read(Events &events) = 0;
};
struct Keyboard : Device {
	virtual std::optional<KeySet> keysDown() const = 0;
	virtual Grab grab() = 0;
	virtual bool ungrab() = 0;
	virtual std::optional<uint16_t> leds() const = 0;
	virtual bool setLeds(uint16_t leds) = 0;
};
struct Controller : Device {
	virtual std::optional<Range> axisRange(uint16_t code) const = 0;
};
struct VirtualOutput {
	virtual ~VirtualOutput() = default;
	virtual std::optional<bool> appeared() = 0;
	virtual bool emitFrame(std::span<const InputEvent> events) = 0;
};
struct VirtualKeyboard : VirtualOutput {
	virtual int fd() const = 0;
	virtual bool emit(uint16_t code, int value) = 0;
	virtual bool readLeds(std::optional<uint16_t> &change) = 0;
	virtual bool setOwnLeds(uint16_t leds) = 0;
};
struct Guard {
	virtual ~Guard() = default;
	virtual bool holding() const = 0;
	virtual void releaseAll() = 0;
};
struct Devices {
	virtual ~Devices() = default;
	virtual std::optional<std::vector<Found>> scan(bool controllers) = 0;
	virtual std::unique_ptr<Keyboard> open(const Found &found) = 0;
	virtual std::unique_ptr<Controller> openController(const Found &found) = 0;
	virtual std::unique_ptr<VirtualKeyboard> createVirtual() = 0;
	virtual std::unique_ptr<VirtualOutput> createPointer() = 0;
	virtual bool watch(bool on) = 0;
	virtual int watchFd() const = 0;
	virtual bool watchDrain() = 0;
};

// Distinguish the client's lock state from our own writes, echoed by uinput.
// Only suppress the next matching change of that light, in order, within this read.
class Lights {
	uint16_t state = 0;
	std::vector<std::pair<uint16_t, bool>> echoes;
	bool changed = false;
	void flip(uint16_t code, bool on) {
		if (on) {
			state |= 1u << code;
		} else {
			state &= ~(1u << code);
		}
	}

  public:
	uint16_t current() const { return state; }
	Events own(uint16_t leds, std::span<const uint16_t> codes) {
		Events result;
		for (auto code : codes) {
			if (code >= 16 || !((leds ^ state) & (1u << code))) {
				continue;
			}
			bool on = leds & (1u << code);
			flip(code, on);
			echoes.emplace_back(code, on);
			result.push_back({EV_LED, code, on});
		}
		return result;
	}
	void event(uint16_t code, bool on) {
		if (code >= 16) {
			return;
		}
		auto it = std::ranges::find_if(echoes, [=](auto e) { return e.first == code; });
		if (it != echoes.end() && it->second == on) {
			echoes.erase(it);
		} else {
			changed = true;
		}
		flip(code, on);
	}
	std::optional<uint16_t> read() {
		echoes.clear();
		if (std::exchange(changed, false)) {
			return state;
		}
		return {};
	}
};
} // namespace keyd
