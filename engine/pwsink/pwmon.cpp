// Test recorder for the private PipeWire daemon in tests/linux/rig.
// pwmon SINK [--raw FILE] [--passive] emits JSON lines with graph times on
// CLOCK_MONOTONIC. The optional recording is stereo float32 LE at 48 kHz.
#include <algorithm>
#include <array>
#include <atomic>
#include <bit>
#include <cinttypes>
#include <cstdlib>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <memory>
#include <string_view>

#include <pipewire/pipewire.h>
#include <spa/param/audio/format-utils.h>

namespace {

constexpr uint64_t rate = 48000;
constexpr uint64_t second = 1'000'000'000;
constexpr size_t stride = sizeof(float) * 2;

uint64_t frameNs(uint64_t frames) {
	return frames * second / rate;
}

const char* stateName(pw_stream_state state) {
	switch (state) {
		case PW_STREAM_STATE_STREAMING: return "Streaming";
		case PW_STREAM_STATE_PAUSED: return "Paused";
		case PW_STREAM_STATE_CONNECTING: return "Connecting";
		case PW_STREAM_STATE_UNCONNECTED: return "Unconnected";
		default: return "Error";
	}
}

float sample(const uint8_t* src) {
	uint32_t value;
	std::memcpy(&value, src, sizeof(value));
	if constexpr (std::endian::native == std::endian::big) value = __builtin_bswap32(value);
	return std::bit_cast<float>(value);
}

struct Recorder {
	pw_main_loop* loop;
	pw_stream* stream;
	FILE* raw;
	// Capture in the graph cycle that produced the samples. Deferring the
	// dequeue to the main loop changes the latency measured by the tests.
	// Only the main loop writes the recording or emits JSON.
	struct Block {
		uint64_t base;
		size_t frames;
		std::array<uint8_t, 32768 * stride> bytes;
	};
	static constexpr size_t capacity = 32;
	std::unique_ptr<Block[]> blocks = std::make_unique<Block[]>(capacity);
	std::atomic_size_t in{}, out{};
	std::atomic_bool overflow{};
	spa_source* pending = nullptr;
	bool sounding = false;
	uint64_t lastSound{}, next{}, quantum{};

	void write(const uint8_t* bytes, size_t frames) {
		if (std::fwrite(bytes, stride, frames, raw) != frames) {
			std::perror("writing recording");
			std::exit(1);
		}
	}

	void take(uint64_t base, const uint8_t* bytes, size_t frames) {
		if (frames != quantum) {
			quantum = frames;
			std::printf("{\"event\":\"quantum\",\"frames\":%zu,\"graph_ns\":%" PRIu64 "}\n", frames, base);
		}
		if (!next) {
			std::printf("{\"event\":\"start\",\"graph_ns\":%" PRIu64 "}\n", base);
		} else if (raw && base > next + frameNs(1)) {
			// Limit silence to one minute in case the graph stops.
			uint64_t gap = std::min(base - next, 60 * second) * rate / second;
			static constexpr uint8_t silence[1024 * stride]{};
			while (gap) {
				const auto count = std::min<uint64_t>(gap, 1024);
				write(silence, count);
				gap -= count;
			}
		}
		next = base + frameNs(frames);
		bool quiet = frames > 0;
		for (size_t i = 0; i < frames; ++i) {
			const auto* frame = bytes + i * stride;
			if (std::abs(sample(frame)) <= 0.001f && std::abs(sample(frame + 4)) <= 0.001f) continue;
			lastSound = base + frameNs(i);
			quiet = false;
			if (!sounding) {
				sounding = true;
				std::printf("{\"event\":\"sound\",\"graph_ns\":%" PRIu64 "}\n", lastSound);
			}
		}
		if (sounding && quiet) {
			sounding = false;
			std::printf("{\"event\":\"silence\",\"graph_ns\":%" PRIu64 "}\n", lastSound + frameNs(1));
		}
		if (raw) write(bytes, frames);
	}

	void flush() {
		if (overflow.load()) {
			std::fputs("pwmon: capture buffer overflow\n", stderr);
			std::exit(1);
		}
		auto pos = out.load(std::memory_order_relaxed);
		while (pos != in.load(std::memory_order_acquire)) {
			const auto& block = blocks[pos % capacity];
			take(block.base, block.bytes.data(), block.frames);
			out.store(++pos, std::memory_order_release);
		}
	}

	void capture(uint64_t base, const uint8_t* bytes, size_t size) noexcept {
		const auto pos = in.load(std::memory_order_relaxed);
		auto& block = blocks[pos % capacity];
		if (size > block.bytes.size() || pos - out.load(std::memory_order_acquire) >= capacity) {
			overflow.store(true);
		} else {
			block.base = base;
			block.frames = size / stride;
			std::memcpy(block.bytes.data(), bytes, size);
			in.store(pos + 1, std::memory_order_release);
		}
		pw_loop_signal_event(pw_main_loop_get_loop(loop), pending);
	}

	void process() noexcept {
		pw_time time{};
		pw_stream_get_time_n(stream, &time, sizeof(time));
		auto* buffer = pw_stream_dequeue_buffer(stream);
		if (!buffer) return;
		uint64_t base = time.now > 0 ? time.now : 0;
#if PW_CHECK_VERSION(1, 0, 5)
		if (buffer->time) base = buffer->time;
#endif
		if (buffer->buffer && buffer->buffer->n_datas) {
			const auto& data = buffer->buffer->datas[0];
			if (data.data && data.chunk && data.maxsize) {
				const auto offset = data.chunk->offset % data.maxsize;
				const auto size = std::min(data.maxsize - offset, data.chunk->size);
				capture(base, static_cast<const uint8_t*>(data.data) + offset, size);
			}
		}
		pw_stream_queue_buffer(stream, buffer);
	}
};

} // namespace

int main(int argc, char** argv) {
	if (argc < 2) {
		std::fputs("usage: pwmon SINK [--raw FILE] [--passive]\n", stderr);
		return 2;
	}
	auto closeFile = [](FILE* file) { std::fclose(file); };
	std::unique_ptr<FILE, decltype(closeFile)> raw;
	bool passive = false;
	for (int i = 2; i < argc; ++i) {
		const std::string_view arg = argv[i];
		if (arg == "--raw" && i + 1 < argc) {
			raw.reset(std::fopen(argv[++i], "wb"));
			if (!raw) return 1;
			std::setbuf(raw.get(), nullptr);
		} else if (arg == "--passive") {
			passive = true;
		} else {
			return 2;
		}
	}
	std::setbuf(stdout, nullptr);
	pw_init(nullptr, nullptr);
	std::unique_ptr<pw_main_loop, decltype(&pw_main_loop_destroy)> loop(pw_main_loop_new(nullptr),
		pw_main_loop_destroy);
	if (!loop) return 1;
	Recorder recorder{loop.get(), nullptr, raw.get()};
	auto* mainLoop = pw_main_loop_get_loop(loop.get());
	auto onPending = [](void* data, uint64_t) { static_cast<Recorder*>(data)->flush(); };
	recorder.pending = pw_loop_add_event(mainLoop, +onPending, &recorder);
	if (!recorder.pending) return 1;
	pw_stream_events events{};
	events.version = PW_VERSION_STREAM_EVENTS;
	events.state_changed = [](void* data, pw_stream_state oldState, pw_stream_state state, const char*) {
		timespec ts{};
		clock_gettime(CLOCK_MONOTONIC, &ts);
		std::printf("{\"event\":\"state\",\"old\":\"%s\",\"new\":\"%s\",\"mono_ns\":%" PRIu64 "}\n",
			stateName(oldState), stateName(state), ts.tv_sec * second + ts.tv_nsec);
		if (state == PW_STREAM_STATE_ERROR || state == PW_STREAM_STATE_UNCONNECTED) {
			pw_main_loop_quit(static_cast<Recorder*>(data)->loop);
		}
	};
	events.process = [](void* data) { static_cast<Recorder*>(data)->process(); };
	auto* props = pw_properties_new(
		"media.type", "Audio", "media.category", "Capture", "media.role", "Production", "node.name", "pwmon",
		"stream.capture.sink", "true", "target.object", argv[1], "node.passive", passive ? "true" : "false",
		"state.restore-props", "false", "state.restore-target", "false", nullptr);
	if (!props) return 1;
	std::unique_ptr<pw_stream, decltype(&pw_stream_destroy)> stream(
		pw_stream_new_simple(pw_main_loop_get_loop(loop.get()), "pwmon", props, &events, &recorder),
		pw_stream_destroy);
	if (!stream) return 1;
	recorder.stream = stream.get();
	spa_audio_info_raw info{};
	info.format = SPA_AUDIO_FORMAT_F32_LE;
	info.rate = rate;
	info.channels = 2;
	info.position[0] = SPA_AUDIO_CHANNEL_FL;
	info.position[1] = SPA_AUDIO_CHANNEL_FR;
	alignas(spa_pod) uint8_t bytes[1024];
	spa_pod_builder builder = SPA_POD_BUILDER_INIT(bytes, sizeof(bytes));
	const spa_pod* params[] = {spa_format_audio_raw_build(&builder, SPA_PARAM_EnumFormat, &info)};
	const auto flags = static_cast<pw_stream_flags>(
		PW_STREAM_FLAG_AUTOCONNECT | PW_STREAM_FLAG_MAP_BUFFERS | PW_STREAM_FLAG_RT_PROCESS);
	if (!params[0] || pw_stream_connect(stream.get(), PW_DIRECTION_INPUT, PW_ID_ANY, flags, params, 1) < 0) {
		return 1;
	}
	const auto result = pw_main_loop_run(loop.get());
	stream.reset();
	pw_loop_destroy_source(mainLoop, recorder.pending);
	recorder.flush();
	return result < 0;
}
