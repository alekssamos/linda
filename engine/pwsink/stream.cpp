#include "stream.h"

#include <algorithm>
#include <cstring>
#include <utility>

namespace linda::audio {

using std::memory_order_acquire;
using std::memory_order_relaxed;
using std::memory_order_release;
static_assert(std::atomic<uint64_t>::is_always_lock_free && std::atomic<double>::is_always_lock_free &&
	std::atomic<float>::is_always_lock_free && std::atomic<bool>::is_always_lock_free);

namespace {
// A reader can start a cycle between the producer loading readPos and
// checking inCycle. After a reset and refill, that stale read position
// can be more than one ring behind. Never subtract it from the capacity
// until we know the difference fits. Retry on the next producer call.
constexpr uint64_t writableFrames(uint64_t capacity, uint64_t written, uint64_t reclaimed) {
	const auto used = written - reclaimed;
	return used < capacity ? capacity - used : 0;
}
static_assert(writableFrames(8000, 16000, 0) == 0);
static_assert(writableFrames(8000, 16000, 8000) == 0);
static_assert(writableFrames(8000, 16000, 8001) == 1);
} // namespace

Stream::Stream(Format format, std::string target, uint64_t now, bool connected):
	format(format), target(std::move(target)), connected(connected), openedNs(now),
	ring(format.rate * format.stride) {
	reuse(now);
}

Stream::Write Stream::write(const uint8_t* data, size_t bytes, uint64_t now) {
	tick(now);
	const auto wp = writePos.load(memory_order_relaxed);
	const auto rp = readPos.load(memory_order_acquire);
	// A reset can discard frames that the callback is still copying. The
	// sequentially consistent skipTo/inCycle handshake with beginCycle()
	// guarantees the callback sees the discard or we see the active cycle.
	const auto skip = skipTo.load();
	const auto reclaim = skip > rp && !inCycle.load() ? skip : rp;
	const auto frames = bytes / format.stride;
	if (frames == 0 || frames > writableFrames(format.rate, wp, reclaim)) return {};
	bytes = frames * format.stride;
	const auto start = wp % format.rate * format.stride;
	const auto first = std::min(bytes, ring.size() - start);
	std::memcpy(ring.data() + start, data, first);
	std::memcpy(ring.data(), data + first, bytes - first);
	// Paired with deactivateIfEmpty. Either this write wakes the loop or
	// the loop sees it before deactivating the PipeWire stream.
	writePos.store(wp + frames);
	return {frames, needsKick(now)};
}

uint64_t Stream::buffered(uint64_t now) {
	tick(now);
	return writePos.load(memory_order_relaxed) - consumed();
}

uint64_t Stream::played(uint64_t now) {
	tick(now);
	const auto wp = writePos.load(memory_order_relaxed);
	high = std::max(high, std::min(wp, std::max(skipTo.load(), heard(now))));
	return high - base;
}

bool Stream::start(uint64_t now) {
	if (paused.exchange(false)) {
		clockPos = consumed();
		clockNs = now;
	}
	return !aborted.load(memory_order_relaxed) && !empty() && needsKick(now);
}

void Stream::reset(uint64_t now) {
	base = high = clockPos = writePos.load(memory_order_relaxed);
	skipTo.store(base);
	clockNs = now;
	aborted.store(false, memory_order_release);
}

void Stream::reuse(uint64_t now) {
	for (auto& gain : gains) gain.store(1, memory_order_relaxed);
	clockPos = consumed();
	clockNs = now;
}

bool Stream::setVolume(uint32_t channel, float level) {
	if (channel >= format.channels || !(level >= 0 && level <= 1)) return false;
	gains[channel].store(level, memory_order_relaxed);
	return true;
}

uint64_t Stream::consumed() const {
	return std::max(readPos.load(memory_order_acquire), skipTo.load(memory_order_acquire));
}

bool Stream::empty() const {
	return writePos.load() <= consumed();
}

bool Stream::silenced() const {
	return aborted.load(memory_order_relaxed) || paused.load(memory_order_relaxed);
}

uint64_t Stream::pendingNs() const {
	const auto wp = writePos.load(memory_order_relaxed);
	const auto rp = consumed();
	return wp > rp ? (wp - rp) * second / format.rate : 0;
}

void Stream::tick(uint64_t now) {
	// If there is no consumer, advance at the nominal rate. NVDA must still
	// get its index callbacks and old speech must not play on reconnect.
	const auto calls = processCalls.load(memory_order_acquire);
	const auto wp = writePos.load(memory_order_relaxed);
	const auto pos = consumed();
	if (silenced() || pos >= wp || pos != clockPos || !stalled(now, calls)) {
		clockPos = pos;
		clockNs = now;
		return;
	}
	// The ring holds at most a second. Retain the fraction of a frame
	// between polls, but never let a dry spell advance future audio.
	const auto elapsed = now > clockNs ? std::min(now - clockNs, second) : 0;
	const auto frames = elapsed * format.rate / second;
	clockPos = std::min(wp, pos + frames);
	skipTo.store(clockPos);
	clockNs = clockPos == wp ? now : clockNs + frames * second / format.rate;
}

bool Stream::stalled(uint64_t now, uint64_t calls) const {
	const auto attached = attachedNs.load(memory_order_acquire);
	if (!attached && !connected.load(memory_order_acquire)) return true;
	// Allow half a second to link a new stream or wake an inactive one.
	uint64_t since = attached ? attached : openedNs;
	uint64_t bound = second / 2;
	if (attached && calls) {
		const auto progress = std::max(attached, lastGraphNs.load(memory_order_relaxed));
		since = std::max(kickNs, progress);
		if (kickNs <= progress) {
			bound = std::max(second / 20, 2 * cycleNs.load(memory_order_relaxed));
		}
	}
	return now > since + bound;
}

bool Stream::needsKick(uint64_t now) {
	if (!attachedNs.load() || active.load()) return false;
	kickNs = now;
	return true;
}

uint64_t Stream::heard(uint64_t now) const {
	// One writer publishes the three fields between odd and even sequence
	// numbers. If it gets preempted retain the previous high water mark.
	for (int attempt = 0; attempt < 64; ++attempt) {
		const auto before = sequence.load(memory_order_acquire);
		if (before & 1) continue;
		const auto graph = snapGraph.load(memory_order_relaxed);
		const auto pos = snapPos.load(memory_order_relaxed);
		const auto latency = snapLatency.load(memory_order_relaxed);
		std::atomic_thread_fence(memory_order_acquire);
		if (before != sequence.load(memory_order_relaxed)) continue;
		const double elapsed = now > graph ? double(now - graph) * format.rate / second : 0;
		return static_cast<uint64_t>(std::max(0.0, double(pos) - std::max(0.0, latency - elapsed)));
	}
	return high;
}

void Stream::prepareAttach() {
	processCalls.store(0, memory_order_release);
	lastGraphNs.store(0, memory_order_relaxed);
	cycleNs.store(0, memory_order_relaxed);
	streaming.store(false, memory_order_release);
	running.store(false, memory_order_release);
}

void Stream::markAttached(uint64_t now) {
	active.store(true);
	attachedNs.store(std::max<uint64_t>(1, now));
}

void Stream::markDetached() {
	attachedNs.store(0);
	active.store(false);
	streaming.store(false);
	running.store(false);
}

bool Stream::deactivateIfEmpty() {
	active.store(false);
	if (empty()) return true;
	active.store(true);
	return false;
}

bool Stream::ready() const noexcept {
	return streaming.load(memory_order_acquire) && running.load(memory_order_acquire);
}

uint64_t Stream::beginCycle() noexcept {
	inCycle.store(true);
	const auto skip = skipTo.load();
	const auto rp = readPos.load(memory_order_relaxed);
	if (skip > rp) readPos.store(skip, memory_order_release);
	return std::max(skip, rp);
}

uint64_t Stream::available(uint64_t pos) const noexcept {
	// Read abort first. Observing reset's release also observes the stop
	// which the player performs before resetting an aborted stream.
	if (aborted.load(memory_order_acquire) || paused.load(memory_order_acquire)) return 0;
	const auto wp = writePos.load(memory_order_acquire);
	// A stop, reset and restart can all happen during a single cycle.
	// In that case wait for beginCycle to pick up the new read position.
	if (pos < skipTo.load(memory_order_acquire)) return 0;
	return wp > pos ? wp - pos : 0;
}

void Stream::copyOut(uint64_t pos, std::span<uint8_t> dst, float processGain) const noexcept {
	const auto start = pos % format.rate * format.stride;
	const auto first = std::min(dst.size(), ring.size() - start);
	std::memcpy(dst.data(), ring.data() + start, first);
	std::memcpy(dst.data() + first, ring.data(), dst.size() - first);
	std::array<float, maxChannels> levels;
	for (size_t i = 0; i < format.channels; ++i) {
		levels[i] = gains[i].load(memory_order_relaxed) * processGain;
	}
	format.applyGain(dst, levels);
}

void Stream::endCycle(uint64_t pos) noexcept {
	readPos.store(pos, memory_order_release);
	inCycle.store(false);
}

void Stream::publish(uint64_t graphNs, uint64_t pos, double latency) noexcept {
	const auto seq = sequence.load(memory_order_relaxed);
	sequence.store(seq + 1, memory_order_relaxed);
	std::atomic_thread_fence(memory_order_release);
	snapGraph.store(graphNs, memory_order_relaxed);
	snapPos.store(pos, memory_order_relaxed);
	snapLatency.store(latency, memory_order_relaxed);
	sequence.store(seq + 2, memory_order_release);
}

void Stream::noteHanded(uint64_t frames, uint64_t filled) noexcept {
	const auto left = drainFrames.load(memory_order_relaxed);
	const auto drain = std::max<uint64_t>(64, 2 * resamplerFrames.load(memory_order_relaxed));
	drainFrames.store(frames ? drain : left - std::min(left, filled), memory_order_release);
}

void Stream::noteCycle(uint64_t graphNs, uint64_t resampler) noexcept {
	const auto last = lastGraphNs.exchange(graphNs, memory_order_relaxed);
	if (last && graphNs > last && graphNs - last <= second / 5) {
		cycleNs.store(graphNs - last, memory_order_relaxed);
	}
	resamplerFrames.store(resampler, memory_order_relaxed);
	processCalls.fetch_add(1, memory_order_release);
}

} // namespace linda::audio
