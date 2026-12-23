#pragma once
#include "protocol.hpp"
#include <algorithm>
#include <array>
#include <bitset>
#include <cstdlib>
#include <linux/input.h>

namespace keyd {
using KeySet = std::bitset<KEY_CNT>;
constexpr uint16_t LEDS[] = {LED_NUML, LED_CAPSL, LED_SCROLLL, LED_COMPOSE, LED_KANA};
constexpr uint16_t MODIFIERS[] = {KEY_LEFTCTRL, KEY_LEFTSHIFT, KEY_RIGHTSHIFT, KEY_LEFTALT, KEY_RIGHTCTRL,
								  KEY_RIGHTALT, KEY_LEFTMETA,  KEY_RIGHTMETA,  KEY_CAPSLOCK};
constexpr uint16_t READER_MODIFIERS[] = {KEY_INSERT, KEY_KP0};
constexpr bool modifies(uint16_t code) {
	return std::ranges::find(MODIFIERS, code) != std::end(MODIFIERS) ||
		   std::ranges::find(READER_MODIFIERS, code) != std::end(READER_MODIFIERS);
}

// Exclude all the button ranges. A virtual keyboard with pointing-device buttons
// can be classified as a mouse or joystick by userspace.
constexpr bool isVirtualKey(uint16_t code) {
	return (code >= 1 && code <= 0xff) || (code >= 0x160 && code <= 0x21f) ||
		   (code >= 0x224 && code <= 0x2bf) || (code >= 0x2e8 && code <= KEY_MAX);
}
constexpr bool isConsumerControl(uint16_t kind, uint16_t code) {
	return (kind == EV_REL && (code == REL_HWHEEL || code == REL_HWHEEL_HI_RES)) ||
		   (kind == EV_ABS && code == ABS_VOLUME) || (kind == EV_KEY && code == BTN_0);
}
constexpr int VOLUME_MAX = 65535;
constexpr int scaleVolume(int64_t value, int64_t lo, int64_t hi) {
	if (hi <= lo) {
		return 0;
	}
	auto span = hi - lo;
	return ((std::clamp(value, lo, hi) - lo) * 2 * VOLUME_MAX + span) / (2 * span);
}

// Keep in sync with keyMap.py via test_keydTypedKeys.py. Never type a power or sleep key.
constexpr std::array<uint16_t, 139> TYPEABLE = {
	1,	 2,	  3,   4,	5,	 6,	  7,   8,	9,	 10,  11,  12,	13,	 14,  15,  16,	17,	 18,  19,  20,
	21,	 22,  23,  24,	25,	 26,  27,  28,	29,	 30,  31,  32,	33,	 34,  35,  36,	37,	 38,  39,  40,
	41,	 42,  43,  44,	45,	 46,  47,  48,	49,	 50,  51,  52,	53,	 54,  55,  56,	57,	 58,  59,  60,
	61,	 62,  63,  64,	65,	 66,  67,  68,	69,	 70,  71,  72,	73,	 74,  75,  76,	77,	 78,  79,  80,
	81,	 82,  83,  86,	87,	 88,  89,  96,	97,	 98,  99,  100, 102, 103, 104, 105, 106, 107, 108, 109,
	110, 111, 113, 114, 115, 119, 121, 125, 126, 127, 128, 140, 155, 156, 157, 158, 159, 163, 164, 165,
	166, 172, 173, 183, 184, 185, 186, 187, 188, 189, 190, 191, 192, 193, 194, 200, 201, 217, 226,
};
constexpr bool typeable(uint16_t code) {
	return std::ranges::binary_search(TYPEABLE, code);
}
static_assert(!typeable(KEY_SLEEP) && !typeable(KEY_POWER) && !typeable(KEY_SUSPEND) &&
			  !typeable(KEY_POWER2) && !typeable(KEY_RESTART));

struct Description {
	std::string name;
	uint32_t types = 0;
	KeySet keys;
	uint64_t rel = 0, abs = 0;
	bool parentless = false, otherSeat = false, ours = false;
	bool keyboardKeys() const {
		for (int c = 1; c <= 31; ++c) {
			if (!keys[c]) {
				return false;
			}
		}
		return true;
	}
};
struct Assessment {
	bool keyboard = false;
	std::optional<Ignored> ignored = {};
	bool operator==(const Assessment &) const = default;
};
inline Assessment assess(const Description &d) {
	if (d.ours || !(d.types & (1u << EV_KEY)) || !d.keyboardKeys()) {
		return {};
	}
	if (d.parentless) {
		return {false, Ignored::Virtual};
	}
	if (d.otherSeat) {
		return {false, Ignored::OtherSeat};
	}
	for (int c = 0; c < 64; ++c) {
		uint64_t bit = uint64_t{1} << c;
		if ((d.rel & bit) && !isConsumerControl(EV_REL, c)) {
			return {false, Ignored::Pointer};
		}
		if ((d.abs & bit) && !isConsumerControl(EV_ABS, c) && (c < ABS_MISC || c > ABS_RESERVED)) {
			return {false, Ignored::Pointer};
		}
	}
	if (d.types & (1u << EV_SW)) {
		return {false, Ignored::Switches};
	}
	for (int c = 0; c < KEY_CNT; ++c) {
		if (d.keys[c] && !isVirtualKey(c) && !isConsumerControl(EV_KEY, c)) {
			return {false, Ignored::Buttons};
		}
	}
	return {true};
}
constexpr bool gameButton(uint16_t code) {
	return (code >= BTN_JOYSTICK && code <= BTN_DEAD) || (code >= BTN_GAMEPAD && code <= BTN_THUMBR) ||
		   (code >= BTN_DPAD_UP && code <= BTN_DPAD_RIGHT);
}
constexpr bool controllerButton(uint16_t code) {
	return gameButton(code) || (code >= BTN_TRIGGER_HAPPY1 && code <= BTN_TRIGGER_HAPPY40);
}
constexpr bool controllerHat(uint16_t code) {
	return code >= ABS_HAT0X && code <= ABS_HAT3Y;
}
constexpr bool controllerAxis(uint16_t code) {
	return code <= ABS_RZ || code == ABS_GAS || code == ABS_BRAKE;
}
inline bool isController(const Description &d) {
	if (d.ours || d.otherSeat || !(d.types & (1u << EV_KEY)) || d.keyboardKeys()) {
		return false;
	}
	for (int c = 0; c < KEY_CNT; ++c) {
		if (d.keys[c] && gameButton(c)) {
			return true;
		}
	}
	return false;
}
constexpr bool unipolar(uint16_t code, int lo) {
	return lo >= 0 && (code == ABS_Z || code == ABS_RZ || code == ABS_GAS || code == ABS_BRAKE);
}
constexpr int releasePercent(int zone) {
	return std::min(std::max(0, zone - 5), 3 * zone / 4);
}
inline int deflection(int64_t value, int64_t lo, int64_t hi, bool oneSided) {
	if (hi <= lo) {
		return 0;
	}
	value = std::clamp(value, lo, hi);
	if (oneSided) {
		return (value - lo) * 100 / (hi - lo);
	}
	return std::min<int64_t>(100,
							 std::abs(value - (lo + hi) / 2) * 100 / std::max<int64_t>((hi - lo) / 2, 1));
}
} // namespace keyd
