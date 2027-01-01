// Deterministic tests of the native audio paths. No daemon or real-time scheduling required.
#include "engine.h"

#include <algorithm>
#include <bit>
#include <cassert>
#include <cmath>
#include <set>
#include <thread>

namespace {
using namespace linda::audio;
using Bytes = std::vector<uint8_t>;
constexpr uint64_t ms = 1'000'000;
const auto mono = *Format::fromWave(1, 1, 8000, 16);

template<typename T>
Bytes littleEndian(std::initializer_list<T> data, size_t width = sizeof(T)) {
	Bytes result;
	for (T value : data) {
		auto bytes = std::bit_cast<std::array<uint8_t, sizeof(T)>>(value);
		if constexpr (std::endian::native == std::endian::big) std::ranges::reverse(bytes);
		result.insert(result.end(), bytes.begin(), bytes.begin() + width);
	}
	return result;
}

void formats() {
	assert(!Format::fromWave(3, 1, 48000, 16));
	assert(!Format::fromWave(2, 1, 48000, 16));
	assert(!Format::fromWave(1, 1, 48000, 64));
	assert(!Format::fromWave(1, 0, 44100, 16));
	assert(!Format::fromWave(1, 9, 44100, 16));
	assert(!Format::fromWave(1, 1, 7999, 16));
	assert(!Format::fromWave(1, 1, 192001, 16));
	assert(Format::fromWave(1, 2, 48000, 24)->stride == 6);
	assert(Format::fromWave(1, 2, 48000, 24)->sample == SPA_AUDIO_FORMAT_S24_LE);
	for (uint32_t count = 1; count <= maxChannels; ++count) {
		auto raw = Format::fromWave(1, count, 44100, 16)->raw();
		std::set<uint32_t> positions(raw.position, raw.position + count);
		assert(raw.channels == count && positions.size() == count);
		assert(!positions.contains(SPA_AUDIO_CHANNEL_UNKNOWN));
	}
}

void integerGain() {
	Bytes u8{0, 128, 255};
	Format::fromWave(1, 1, 8000, 8)->applyGain(u8, {0.5});
	assert(u8 == Bytes({64, 128, 192}));
	auto s16 = littleEndian<int16_t>({500, -1000, -250, 500, 101});
	auto stereo = *Format::fromWave(1, 2, 44100, 16);
	stereo.applyGain(s16, {0.5, 0});
	assert(s16 == littleEndian<int16_t>({250, 0, -125, 0, 101})); // last frame incomplete
	auto packed = littleEndian<int32_t>({4000000, -4000000, 8388607, -8388608}, 3);
	auto s24 = *Format::fromWave(1, 1, 8000, 24);
	s24.applyGain(packed, {0.5});
	assert(packed == littleEndian<int32_t>({2000000, -2000000, 4194304, -4194304}, 3));
	auto full = littleEndian<int32_t>({INT32_MAX, INT32_MIN});
	auto s32 = *Format::fromWave(1, 1, 8000, 32);
	s32.applyGain(full, {1});
	assert(full == littleEndian<int32_t>({INT32_MAX, INT32_MIN}));
	s32.applyGain(full, {0.5});
	assert(full == littleEndian<int32_t>({1073741824, -1073741824}));
}

template<typename T>
void floatGain() {
	auto bytes = littleEndian<T>({NAN, -2, 0.125, 2, INFINITY});
	const auto format = *Format::fromWave(3, 1, 8000, 8 * sizeof(T));
	format.applyGain(bytes, {1});
	assert(bytes == littleEndian<T>({0, -1, 0.125, 1, 1}));
	format.applyGain(bytes, {0.5});
	assert(bytes == littleEndian<T>({0, -0.5, 0.0625, 0.5, 0.5}));
}

void deviceList() {
	Devices sinks;
	auto add = [&](uint32_t id, const char* type, const char* name, const char* description) {
		spa_dict_item entries[] = {{"media.class", type}, {"node.name", name}, {"node.description", description}};
		const spa_dict props = SPA_DICT_INIT(entries, description ? 3u : 2u);
		sinks.add(id, props);
	};
	add(1, "Audio/Source", "in", nullptr);
	add(2, "Audio/Sink", "", "missing");
	add(3, "Audio/Sink", "\xff", nullptr);
	assert(sinks.items.empty());
	add(4, "Audio/Sink", "name", "Speakers");
	add(5, "Audio/Sink", "phones", nullptr);
	assert(sinks.items.size() == 2);
	assert(sinks.items[0].name == "name" && sinks.items[0].description == "Speakers");
	assert(sinks.items[1].description == "phones");
	add(4, "Audio/Sink", "new", "\xff");
	assert(sinks.items.size() == 2 && sinks.items[1].description == "new");
	sinks.remove(77);
	sinks.remove(5);
	assert(sinks.items.size() == 1 && sinks.items.front().id == 4);
}

struct Fixture : Stream {
	Fixture(bool linked = true, uint64_t now = 1): Stream(mono, "", now, linked) {
		if (linked) attach(now);
	}
	void attach(uint64_t now) {
		connected = true;
		prepareAttach();
		markAttached(now);
		streaming = true;
		running = true;
	}
	Write feed(size_t count, uint64_t now = 1, uint8_t value = 1) {
		Bytes bytes(count * 2, value);
		return write(bytes.data(), bytes.size(), now);
	}
	Bytes cycle(uint64_t frames, uint64_t graph) {
		const auto rp = beginCycle();
		const auto n = std::min(frames, available(rp));
		Bytes out(n * 2);
		if (n) copyOut(rp, out, 1);
		endCycle(rp + n);
		if (n) publish(graph, rp + n, 0);
		noteCycle(graph, 0);
		return out;
	}
};

void ring() {
	Fixture s;
	s.start(1);
	for (int i = 0; i < 30; ++i) {
		Bytes chunk(1400);
		for (size_t j = 0; j < chunk.size(); ++j) chunk[j] = i * 1400 + j;
		assert(s.write(chunk.data(), chunk.size(), 2).frames == 700);
		assert(s.cycle(700, 3 + i) == chunk);
	}
	assert(s.feed(9000).frames == 0 && s.buffered(1) == 0);
	assert(s.feed(8000).frames == 8000 && s.feed(1).frames == 0);
	assert(s.buffered(1) == 8000);
}

void resetAndRefill() {
	Fixture s;
	s.start(1);
	assert(s.feed(8000, 1, 1).frames == 8000);
	s.stop();
	s.reset(2);
	assert(s.feed(8000, 2, 2).frames == 8000);
	assert(!s.feed(1, 3).frames);
	s.start(4);
	const auto pos = s.beginCycle();
	assert(!s.feed(1, 5).frames);
	assert(!s.feed(16001, 5).frames);
	s.endCycle(pos);
	assert(s.cycle(8000, 6) == Bytes(16000, 2));
}

void concurrentReset() {
	Fixture s;
	s.feed(8000);
	s.start(1);
	s.abort();
	const auto rp = s.beginCycle();
	s.stop();
	s.reset(2);
	assert(!s.available(rp));
	assert(!s.feed(100, 3).frames); // the callback may still be reading
	s.endCycle(rp);
	assert(s.feed(100, 4, 2).frames == 100);
	s.start(4);
	assert(s.cycle(200, 5) == Bytes(200, 2));

	s.feed(100, 6);
	const auto previous = s.beginCycle();
	s.stop();
	s.reset(7);
	s.feed(100, 8, 3);
	s.start(9);
	assert(!s.available(previous)); // even if the player already resumed
	s.endCycle(previous);
	assert(s.cycle(200, 10) == Bytes(200, 3));
}

// Exercise publication and wraparound with the producer and consumer
// running independently. Keep graph time fixed so the fallback clock is idle.
void concurrentRing() {
	Fixture s;
	s.start(1);
	constexpr size_t frames = 100000;
	std::thread reader([&] {
		size_t received = 0;
		while (received < frames) {
			auto data = s.cycle(193, 1);
			if (data.empty()) std::this_thread::yield();
			for (size_t i = 0; i < data.size(); ++i) {
				assert(data[i] == static_cast<uint8_t>(2 * received + i));
			}
			received += data.size() / 2;
		}
		assert(received == frames);
	});
	size_t sent = 0;
	while (sent < frames) {
		Bytes bytes(2 * std::min<size_t>(257, frames - sent));
		for (size_t i = 0; i < bytes.size(); ++i) bytes[i] = 2 * sent + i;
		auto written = s.write(bytes.data(), bytes.size(), 1);
		if (!written.frames) std::this_thread::yield();
		sent += written.frames;
	}
	reader.join();
	assert(s.buffered(1) == 0 && s.played(1) == frames);
}

void stopAndAbort() {
	Fixture s;
	s.feed(4000);
	s.start(1);
	assert(s.cycle(100, 10).size() == 200);
	s.stop();
	assert(s.cycle(100, 20).empty());
	s.start(30);
	assert(s.cycle(100, 30).size() == 200);
	s.abort();
	assert(s.cycle(100, 40).empty());
	assert(!s.start(50) && s.silenced() && s.cycle(100, 50).empty());
	s.stop();
	s.reset(60);
	assert(!s.played(60) && !s.buffered(60));
	s.feed(100, 60, 3);
	s.start(60);
	assert(s.cycle(400, 70) == Bytes(200, 3));
}

void clockWithoutDaemon() {
	Fixture s(false);
	s.feed(3200, second);
	s.start(second);
	assert(!s.played(second));
	assert(s.played(1100 * ms) == 800 && s.buffered(1100 * ms) == 2400);
	assert(s.played(1400 * ms) == 3200 && s.played(1900 * ms) == 3200);
	s.feed(800, 3 * second);
	assert(s.played(3000 * ms) == 3200 && s.played(3050 * ms) == 3600 && s.played(3100 * ms) == 4000);
	for (bool abort : {false, true}) {
		Fixture paused(false);
		paused.feed(3200, second);
		paused.start(second);
		assert(paused.played(1100 * ms) == 800);
		if (abort) {
			paused.abort();
			paused.start(1150 * ms);
		} else {
			paused.stop();
		}
		assert(paused.played(1300 * ms) == 800 && paused.buffered(1300 * ms) == 2400);
		if (abort) {
			paused.stop();
			paused.reset(1300 * ms);
			paused.feed(800, 1300 * ms);
		}
		paused.start(1300 * ms);
		assert(paused.played(1400 * ms) == (abort ? 800u : 1600u));
	}
}

void waitingForLink() {
	for (bool attached : {true, false}) {
		Fixture s(attached, second);
		s.connected = true;
		s.running = false;
		s.feed(3200, second);
		s.start(second);
		assert(s.played(1080 * ms) == 0 && s.played(1450 * ms) == 0 && s.played(1500 * ms) == 0);
		assert(s.played(1600 * ms) == 800 && s.played(1700 * ms) == 1600);
		s.stop();
		s.reset(3 * second);
		s.feed(800, 3 * second);
		s.start(3 * second);
		assert(s.played(3050 * ms) == 400 && s.played(3100 * ms) == 800);
	}
}

void stalledGraph() {
	Fixture s(true, second);
	s.feed(4000, second);
	s.start(second);
	for (int i = 0; i < 10; ++i) {
		const auto now = second + i * 10 * ms;
		s.cycle(80, now);
		s.played(now);
	}
	assert(s.buffered(1130 * ms) == 3200);
	assert(s.buffered(1230 * ms) == 2400 && s.played(1330 * ms) == 2400);
	const auto rp = s.beginCycle();
	assert(rp == 2400);
	s.endCycle(rp);

	Fixture slow(true, second);
	slow.feed(4000, second);
	slow.start(second);
	slow.cycle(400, second);
	slow.cycle(400, 1080 * ms);
	slow.played(1080 * ms);
	assert(slow.buffered(1230 * ms) == 3200 && slow.buffered(1300 * ms) < 3200);
}

void waking() {
	Fixture s(false);
	assert(!s.feed(10).wake);
	s.attach(second);
	assert(!s.feed(70, second).wake && !s.deactivateIfEmpty() && s.active);
	s.start(second);
	s.cycle(80, second);
	s.played(second);
	s.cycle(80, 1010 * ms);
	assert(s.deactivateIfEmpty());
	assert(s.feed(3200, 2 * second).wake);
	assert(s.buffered(2100 * ms) == 3200 && s.buffered(2450 * ms) == 3200);
	s.active = true;
	assert(s.buffered(2600 * ms) < 3200);
	assert(!s.feed(10, 2600 * ms).wake);
	assert(!s.buffered(3100 * ms));
}

void latencyAndDrain() {
	Fixture s;
	s.feed(800);
	s.start(1);
	s.endCycle(s.beginCycle() + 400);
	s.publish(10 * ms, 400, 80);
	s.noteCycle(10 * ms, 30);
	assert(s.played(10 * ms) == 320 && s.played(15 * ms) == 360 && s.played(30 * ms) == 400);
	assert(!s.drainFrames);
	s.noteHanded(100, 128);
	assert(s.drainFrames == 64);
	s.noteHanded(0, 40);
	assert(s.drainFrames == 24);
	s.noteHanded(0, 40);
	assert(!s.drainFrames);
	s.markDetached();
	assert(!s.ready());
	s.prepareAttach();
	s.markAttached(second);
	assert(!s.ready());
	s.streaming = true;
	assert(!s.ready());
	s.running = true;
	assert(s.ready());
	assert(s.setVolume(0, 0.5) && !s.setVolume(1, 0.5) && !s.setVolume(0, 1.5) && !s.setVolume(0, NAN));
}
} // namespace

int main() {
	formats();
	integerGain();
	floatGain<float>();
	floatGain<double>();
	deviceList();
	ring();
	resetAndRefill();
	concurrentReset();
	concurrentRing();
	stopAndAbort();
	clockWithoutDaemon();
	waitingForLink();
	stalledGraph();
	waking();
	latencyAndDrain();
}
