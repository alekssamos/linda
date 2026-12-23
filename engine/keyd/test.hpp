#pragma once
#include "mock.hpp"
#include <cstdio>
#include <cstdlib>
#include <source_location>

namespace keyd::test {
// Retain assertions in release builds. Never print event contents on failure.
inline void check(bool result, std::source_location where = std::source_location::current()) {
	if (!result) {
		std::fprintf(stdout, "keyd check failed at %s:%u\n", where.file_name(), where.line());
		std::fflush(stdout);
		std::_Exit(1);
	}
}
constexpr Peer PEER{4242, 1000, 100};
inline Front front(std::string id = "2", uint32_t uid = 1000, uint32_t vt = 7) {
	return {Front::Session, id, uid, vt};
}
inline Packet hello(uint32_t f = 0) {
	return {HELLO, 1, 0, uint8_t(f), uint8_t(f >> 8), uint8_t(f >> 16), uint8_t(f >> 24)};
}
inline void append64(Packet &p, uint64_t value) {
	for (int i = 0; i < 8; ++i) {
		p.push_back(uint8_t(value));
		value >>= 8;
	}
}
inline Packet verdict(uint64_t seq, uint8_t keep) {
	Packet p{VERDICT};
	append64(p, seq);
	p.push_back(keep);
	return p;
}
inline Packet latePass(uint64_t kept, uint64_t waiting) {
	Packet p{LATE_PASS};
	append64(p, kept);
	append64(p, waiting);
	return p;
}
inline Packet type(uint16_t code, bool press, uint8_t mode = TYPE_INJECT, uint8_t tag = 1) {
	return {TYPE, tag, 0, 0, 0, uint8_t(code), uint8_t(code >> 8), uint8_t(press), mode};
}
inline Packet beat() {
	return {HEARTBEAT, 9, 0, 0, 0};
}

struct Fixture {
	MockDevices devices;
	Physical &kbd = devices.plug();
	Virtual &virt = devices.virt;
	Core core{devices};
	Time now = Clock::now();
	Fixture() { core.frontChanged(front(), now); }
	void send(const Packet &p, ConnId id = 1) { core.received(id, p, now); }
	void step(Duration d) {
		now += d;
		core.tick(now);
	}
	void pass(Duration d) {
		while (d > 0s) {
			send(beat());
			auto span = std::min<Duration>(d, HEARTBEAT_INTERVAL);
			step(span);
			d -= span;
		}
	}
	std::vector<Packet> packets() {
		std::vector<Packet> result;
		for (auto &o : core.takeOutput()) {
			if (o.action == Output::Send && o.packet[0] != HEARTBEAT_ECHO) {
				result.push_back(std::move(o.packet));
			}
		}
		return result;
	}
	void expect(std::initializer_list<Packet> expected,
				std::source_location where = std::source_location::current()) {
		check(packets() == std::vector<Packet>(expected), where);
	}
	void expectBye(Goodbye reason, ConnId id = 1,
				   std::source_location where = std::source_location::current()) {
		auto out = core.takeOutput();
		check(out.size() >= 2 && out.back().action == Output::Close && out.back().conn == id, where);
		auto &p = out[out.size() - 2].packet;
		check(p.size() >= 4 && p[0] == GOODBYE && p[1] == uint8_t(reason) && p[2] == 1 && !p[3], where);
	}
	void admit(uint32_t features = 0, ConnId id = 1, std::string session = "2") {
		core.connected(id, PEER, now);
		send(hello(features), id);
		auto outputs = core.takeOutput();
		check(outputs.size() == 1 && outputs.front().action == Output::Admit && outputs.front().conn == id);
		core.admitted(id, std::move(session), now);
		auto sent = packets();
		check(!sent.empty() && sent.front() == welcome(features & FEATURES_KNOWN));
	}
	void capture(uint32_t features = 0) {
		admit(features);
		send({START});
		step(VIRTUAL_SETTLE);
		check(kbd.grabbed);
		packets();
	}
	void input(uint16_t code, int value, uint32_t n = 10) {
		devices.devices.at(n).input(code, value);
		core.keyboardReady(n, now);
	}
	void report(std::initializer_list<InputEvent> events, uint32_t n = 10) {
		devices.devices.at(n).report(events);
		core.keyboardReady(n, now);
	}
	void lost() {
		kbd.overflow();
		core.keyboardReady(10, now);
	}
	void free(std::source_location where = std::source_location::current()) {
		check(!core.holding() && virt.down.none(), where);
		for (auto &[n, d] : devices.devices) {
			check(!d.grabbed, where);
		}
	}
	void emitted(std::initializer_list<std::pair<uint16_t, int>> expected,
				 std::source_location where = std::source_location::current()) {
		check(virt.emitted == std::vector(expected), where);
	}
};
void coreTests();
void lossTests();
void systemTests();
void serverTests();
} // namespace keyd::test
