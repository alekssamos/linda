#include "test.hpp"
#include <sys/socket.h>

// Enumerate short physical sequences around SYN_DROPPED. The point at which
// EVIOCGKEY observes the device can be later than the final event in the read.
// Test every placement of those boundaries, including an empty loss.
namespace keyd::test {
namespace {
struct Change {
	uint16_t code;
	KeySet down;
	bool press() const { return down[code]; }
};
using Sequence = std::vector<Change>;

struct Trial {
	Fixture t;
	const Sequence &seq;
	KeySet told, madeUp, emitted, used;
	size_t emittedCount = 0;
	bool fired = false;

	explicit Trial(const Sequence &seq) : seq(seq) { t.capture(); }
	const KeySet &atPress(uint16_t code, size_t count) const {
		while (count) {
			auto &e = seq[--count];
			if (e.code == code && e.press()) {
				return e.down;
			}
		}
		check(false);
		std::abort();
	}
	void observe(size_t count) {
		for (auto &p : t.packets()) {
			if (p == released(Released::Emergency)) {
				fired = true;
			}
			if (p[0] != KEY) {
				continue;
			}
			check(p.size() == 17);
			uint16_t code = uint16_t(p[13]) | (uint16_t(p[14]) << 8);
			check(code < KEY_CNT);
			if (p[15] == KEY_PRESS) {
				check(!told[code]);
				madeUp[code] = p[16] & KEY_SYNTHETIC;
				auto &at = atPress(code, count);
				if (!madeUp[code]) {
					for (auto mod : MODIFIERS) {
						if (code != mod) {
							check(told[mod] == at[mod]);
						}
					}
					for (auto mod : READER_MODIFIERS) {
						if (code != mod) {
							check(told[mod] == at[mod]);
						}
					}
				}
				told.set(code);
				// The longest sequence is six changes, so every seq fits a single byte.
				t.send(verdict(p[1], 0));
			} else {
				check(p[15] == KEY_RELEASE && told[code]);
				told.reset(code);
			}
		}
		for (; emittedCount < t.virt.emitted.size(); ++emittedCount) {
			auto [code, value] = t.virt.emitted[emittedCount];
			if (value) {
				check(!emitted[code]);
				auto &at = atPress(code, count);
				if (madeUp[code]) {
					check(code != KEY_INSERT && code != KEY_KP0);
				} else {
					for (auto mod : MODIFIERS) {
						if (code != mod) {
							check(emitted[mod] == at[mod]);
						}
					}
				}
				used |= emitted;
				emitted.set(code);
			} else {
				check(emitted[code]);
				check(!madeUp[code] || used[code] || code == KEY_CAPSLOCK);
				emitted.reset(code);
				used.reset(code);
			}
		}
	}
	void deliver(size_t i) {
		t.input(seq[i].code, seq[i].press());
		observe(i + 1);
	}
	void run(size_t lost, size_t resumed, size_t read, size_t queried, bool batched) {
		for (size_t i = 0; i < lost; ++i) {
			deliver(i);
		}
		if (resumed) {
			t.kbd.down = seq[resumed - 1].down;
		}
		t.kbd.overflow();
		for (size_t i = resumed; i < read; ++i) {
			t.kbd.input(seq[i].code, seq[i].press());
		}
		if (queried) {
			t.kbd.down = seq[queried - 1].down;
		}
		t.core.keyboardReady(10, t.now);
		observe(queried);
		if (batched && queried < seq.size()) {
			for (size_t i = queried; i < seq.size(); ++i) {
				t.kbd.input(seq[i].code, seq[i].press());
			}
			t.core.keyboardReady(10, t.now);
			observe(seq.size());
		} else {
			for (size_t i = queried; i < seq.size(); ++i) {
				deliver(i);
			}
		}
		if (!seq.empty()) {
			for (uint16_t c = 0; c < KEY_CNT; ++c) {
				if (seq.back().down[c]) {
					t.input(c, 0);
					observe(seq.size());
				}
			}
		}
		t.step(2 * VERDICT_TIMEOUT);
		observe(seq.size());
		check(t.virt.down.none());
		bool ever = false, observed = false;
		for (size_t i = 0; i < seq.size(); ++i) {
			auto &state = seq[i].down;
			if (state[KEY_ESC] && state[KEY_BACKSPACE] && state[KEY_ENTER]) {
				ever = true;
				if (i < lost || i + 1 >= queried) {
					observed = true;
				}
			}
		}
		check((!observed || fired) && (!fired || ever));
	}
};
void enumerate(Sequence &seq, std::vector<std::pair<uint16_t, int>> &remaining, size_t max, bool batched) {
	for (size_t a = 0; a <= seq.size(); ++a) {
		for (size_t b = a; b <= seq.size(); ++b) {
			for (size_t r = b; r <= seq.size(); ++r) {
				for (size_t q = r; q <= seq.size(); ++q) {
					Trial(seq).run(a, b, r, q, batched);
				}
			}
		}
	}
	if (seq.size() == max) {
		return;
	}
	for (auto &[code, count] : remaining) {
		if (count > 0) {
			--count;
			auto down = seq.empty() ? KeySet{} : seq.back().down;
			down.flip(code);
			seq.push_back({code, down});
			enumerate(seq, remaining, max, batched);
			seq.pop_back();
			++count;
		}
	}
}
} // namespace
void lossTests() {
	// Keep the helper's repeated lifecycle diagnostics out of the test report.
	// Use a non-reading socket to exercise the nonblocking logging path.
	int pair[2];
	check(!socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, pair));
	Fd output(pair[0]), reader(pair[1]), saved(dup(STDERR_FILENO));
	check(saved && dup2(output.get(), STDERR_FILENO) >= 0);
	Sequence seq;
	std::vector<std::pair<uint16_t, int>> repeated = {{KEY_LEFTCTRL, 4}, {KEY_INSERT, 2}, {KEY_A, 2}};
	std::vector<std::pair<uint16_t, int>> modifiers = {
		{KEY_LEFTCTRL, 2}, {KEY_LEFTSHIFT, 2}, {KEY_INSERT, 2}, {KEY_A, 2}};
	std::vector<std::pair<uint16_t, int>> chord = {{KEY_ESC, 2}, {KEY_BACKSPACE, 2}, {KEY_ENTER, 2}};
	enumerate(seq, repeated, 6, false);
	enumerate(seq, modifiers, 5, false);
	for (bool batch : {false, true}) {
		enumerate(seq, chord, 6, batch);
	}
	check(dup2(saved.get(), STDERR_FILENO) >= 0);
}
} // namespace keyd::test
