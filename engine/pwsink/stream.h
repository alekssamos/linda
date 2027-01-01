#pragma once

#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>
#include <string>
#include <vector>

#include <spa/param/audio/raw.h>

namespace linda::audio {

constexpr uint64_t second = 1'000'000'000;
constexpr size_t maxChannels = 8;

struct Format {
	spa_audio_format sample;
	uint32_t channels;
	uint32_t rate;
	size_t stride;

	bool operator==(const Format&) const = default;
	static std::optional<Format> fromWave(uint32_t tag, uint32_t channels, uint32_t rate, uint32_t bits);
	spa_audio_info_raw raw() const noexcept;
	void applyGain(std::span<uint8_t> data, const std::array<float, maxChannels>& gains) const noexcept;
};

// Python serializes the producer calls for each stream. Only stop and abort may
// run concurrently with them. The loop owns the attachment, and the real-time
// consumer is the sole writer of the read position and graph time snapshot.
// All positions count complete interleaved frames. Times are monotonic ns.
class Stream {
public:
	const Format format;
	const std::string target;

	Stream(Format format, std::string target, uint64_t now, bool connected);
	struct Write {
		uint64_t frames;
		bool wake;
	};
	Write write(const uint8_t* data, size_t bytes, uint64_t now);
	uint64_t buffered(uint64_t now);
	uint64_t played(uint64_t now);
	bool start(uint64_t now);
	void reset(uint64_t now);
	void reuse(uint64_t now);
	bool setVolume(uint32_t channel, float level);
	void stop() noexcept { paused.store(true, std::memory_order_release); }
	void abort() noexcept { aborted.store(true, std::memory_order_release); }

	// The PipeWire loop can read these without taking the player's lock.
	bool empty() const;
	bool silenced() const;
	uint64_t pendingNs() const;
	void prepareAttach();
	void markAttached(uint64_t now);
	void markDetached();
	bool deactivateIfEmpty();
	std::atomic<bool> connected, active{}, streaming{}, running{}, broken{};
	std::atomic<uint64_t> attachedNs{}, processCalls{}, resamplerFrames{}, drainFrames{};
	uint64_t retryNs = 0; // loop only

	// No allocations, locks or waits on the real-time thread.
	bool ready() const noexcept;
	uint64_t beginCycle() noexcept;
	uint64_t available(uint64_t pos) const noexcept;
	void copyOut(uint64_t pos, std::span<uint8_t> dst, float processGain) const noexcept;
	void endCycle(uint64_t pos) noexcept;
	void publish(uint64_t graphNs, uint64_t pos, double latency) noexcept;
	void noteHanded(uint64_t frames, uint64_t filled) noexcept;
	void noteCycle(uint64_t graphNs, uint64_t resampler) noexcept;

private:
	const uint64_t openedNs;
	std::vector<uint8_t> ring;
	std::atomic<uint64_t> writePos{}, readPos{}, skipTo{};
	std::atomic<bool> inCycle{}, paused{true}, aborted{};
	std::array<std::atomic<float>, maxChannels> gains;
	std::atomic<uint64_t> sequence{}, snapGraph{}, snapPos{}, cycleNs{}, lastGraphNs{};
	std::atomic<double> snapLatency{};

	uint64_t base = 0, high = 0, kickNs = 0, clockPos = 0, clockNs = 0;
	uint64_t consumed() const;
	void tick(uint64_t now);
	bool stalled(uint64_t now, uint64_t calls) const;
	bool needsKick(uint64_t now);
	uint64_t heard(uint64_t now) const;
};

} // namespace linda::audio
