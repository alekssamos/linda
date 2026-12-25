#include "protocol.hpp"
#include "keys.hpp"

namespace keyd {
namespace {
template <typename T> T get(Bytes data, size_t offset) {
	T value = 0;
	for (size_t i = 0; i < sizeof(T); ++i) {
		value |= T(data[offset + i]) << (i * 8);
	}
	return value;
}
template <typename T> void put(Packet &p, T value) {
	for (size_t i = 0; i < sizeof(T); ++i) {
		p.push_back(static_cast<uint8_t>(value >> (i * 8)));
	}
}
template <typename... T> Packet message(uint8_t kind, T... values) {
	Packet p;
	p.reserve(1 + (sizeof(T) + ...));
	p.push_back(kind);
	(put(p, values), ...);
	return p;
}
Packet withText(Packet p, std::string_view text) {
	size_t length = std::min(text.size(), MAX_MESSAGE - p.size());
	while (length && length < text.size() && (text[length] & 0xc0) == 0x80) {
		--length;
	}
	if (length) {
		p.insert(p.end(), text.begin(), text.begin() + length);
	}
	return p;
}
} // namespace

Request decode(Bytes data, uint32_t features) {
	Request r{};
	if (data.empty() || data.size() > MAX_MESSAGE) {
		r.error = "packet size out of bounds";
		return r;
	}
	r.kind = data[0];
	switch (r.kind) {
	case HELLO:
		if (data.size() != 7) {
			break;
		}
		r.version = get<uint16_t>(data, 1);
		r.features = get<uint32_t>(data, 3);
		return r;
	case START:
	case STOP:
		if (data.size() != 1) {
			break;
		}
		return r;
	case VERDICT:
		if (data.size() != 10 || data[9] > VERDICT_WAIT) {
			break;
		}
		r.seq = get<uint64_t>(data, 1);
		r.value = data[9];
		return r;
	case HEARTBEAT:
		if (data.size() != 5) {
			break;
		}
		r.counter = get<uint32_t>(data, 1);
		return r;
	case TYPE:
		if (!(features & FEATURE_TYPING) || data.size() != 9 || data[7] > 1 || data[8] > TYPE_INJECT) {
			break;
		}
		r.tag = get<uint32_t>(data, 1);
		r.code = get<uint16_t>(data, 5);
		r.value = data[7];
		r.mode = data[8];
		if (!isVirtualKey(r.code)) {
			break;
		}
		return r;
	case LATE_PASS:
		if (!(features & FEATURE_LATE_PASS) || data.size() != 17) {
			break;
		}
		r.seq = get<uint64_t>(data, 1);
		r.waiting = get<uint64_t>(data, 9);
		return r;
	case POINTER_MOVE:
		if (!(features & FEATURE_POINTER) || data.size() != 9) {
			break;
		}
		r.tag = get<uint32_t>(data, 1);
		r.x = get<uint16_t>(data, 5);
		r.y = get<uint16_t>(data, 7);
		return r;
	case POINTER_BUTTON:
		if (!(features & FEATURE_POINTER) || data.size() != 7 || data[5] < POINTER_LEFT ||
			data[5] > POINTER_MIDDLE || data[6] > 1) {
			break;
		}
		r.tag = get<uint32_t>(data, 1);
		r.button = data[5];
		r.value = data[6];
		return r;
	case SET_CONTROLLER:
		if (!(features & FEATURE_CONTROLLER) || data.size() != 3 || data[1] > CONTROLLER_BUTTONS_AND_STICKS ||
			data[2] > 95) {
			break;
		}
		r.mode = data[1];
		r.deadzone = data[2];
		return r;
	}
	r.error = "unknown, malformed or unnegotiated message";
	return r;
}
Packet welcome(uint32_t features) {
	auto ms = [](Duration d) {
		return static_cast<uint16_t>(std::chrono::duration_cast<std::chrono::milliseconds>(d).count());
	};
	return message(WELCOME, PROTOCOL_VERSION, features, ms(VERDICT_TIMEOUT), ms(HEARTBEAT_INTERVAL),
				   ms(HEARTBEAT_TIMEOUT), ms(UNANSWERED_SPAN));
}
Packet goodbye(Goodbye reason, std::string_view text) {
	return withText(message(GOODBYE, uint8_t(reason), PROTOCOL_VERSION), text);
}
Packet encode(Key k) {
	return message(KEY, k.seq, k.device, k.code, k.value, k.flags);
}
Packet expired(uint64_t seq) {
	return message(EXPIRED, seq);
}
Packet released(Released reason) {
	return {RELEASED, uint8_t(reason)};
}
Packet deviceStatus(uint32_t device, DeviceStatus status, uint8_t detail, std::string_view name) {
	return withText(message(DEVICE, device, uint8_t(status), detail), name);
}
Packet locks(uint16_t leds) {
	return message(LOCKS, leds);
}
Packet echo(uint32_t counter) {
	return message(HEARTBEAT_ECHO, counter);
}
Packet pointed(uint32_t tag, uint8_t outcome) {
	return message(POINTED, tag, outcome);
}
Packet typed(uint32_t tag, uint64_t seq, uint8_t outcome) {
	return message(TYPED, tag, seq, outcome);
}
} // namespace keyd
