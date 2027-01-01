#include "engine.h"

#include <cstdlib>
#include <cstring>

// The Python player owns a handle until close. It serializes every operation
// on that handle except for stop and abort, which must never wait for it.
using linda::audio::Engine;
using linda::audio::Format;
using linda::audio::monoNs;
using linda::audio::Stream;

extern "C" {

int pwsink_init() noexcept {
	try {
		return Engine::instance().init();
	} catch (...) {
		return -ENOMEM;
	}
}

void pwsink_set_restore_volume(int enabled) noexcept {
	Engine::instance().restoreVolume.store(enabled != 0);
}

void pwsink_shutdown() noexcept {
	Engine::instance().shutdown();
}

Stream* pwsink_open(uint32_t tag, uint32_t channels, uint32_t rate, uint32_t bits, const char* target,
	int* error) noexcept {
	auto fail = [error](int code) -> Stream* {
		if (error) *error = code;
		return nullptr;
	};
	const auto format = Format::fromWave(tag, channels, rate, bits);
	if (!format) return fail(-EINVAL);
	if (int code = pwsink_init()) return fail(code);
	try {
		auto* stream = Engine::instance().open(*format, target);
		return stream ? stream : fail(-ESHUTDOWN);
	} catch (...) {
		return fail(-ENOMEM);
	}
}

uint64_t pwsink_write(Stream* stream, const uint8_t* data, size_t bytes) noexcept {
	if (!stream || !data) return 0;
	auto [frames, wake] = stream->write(data, bytes, monoNs());
	if (wake) Engine::instance().signal();
	return frames;
}

uint64_t pwsink_buffered(Stream* stream) noexcept {
	return stream ? stream->buffered(monoNs()) : 0;
}

uint64_t pwsink_played(Stream* stream) noexcept {
	return stream ? stream->played(monoNs()) : 0;
}

void pwsink_start(Stream* stream) noexcept {
	if (stream && stream->start(monoNs())) Engine::instance().signal();
}

void pwsink_stop(Stream* stream) noexcept {
	if (stream) stream->stop();
}

void pwsink_abort(Stream* stream) noexcept {
	if (stream) stream->abort();
}

void pwsink_reset(Stream* stream) noexcept {
	if (stream) stream->reset(monoNs());
}

int pwsink_set_volume(Stream* stream, uint32_t channel, float level) noexcept {
	return stream && stream->setVolume(channel, level) ? 0 : -EINVAL;
}

void pwsink_close(Stream* stream) noexcept {
	if (stream) Engine::instance().close(stream);
}

int pwsink_set_gain(float level) noexcept {
	if (!(level >= 0 && level <= 1)) return -EINVAL;
	Engine::instance().gain.store(level, std::memory_order_relaxed);
	return 0;
}

uint64_t pwsink_delivered() noexcept {
	return Engine::instance().delivered.load(std::memory_order_relaxed);
}

void pwsink_keep_awake(uint64_t ms) noexcept {
	if (pwsink_init() == 0) Engine::instance().keepAwake(ms);
}

struct PwsinkDevice {
	char* name;
	char* description;
};

void pwsink_free_devices(PwsinkDevice* devices, size_t count) noexcept {
	if (!devices) return;
	for (size_t i = 0; i < count; ++i) {
		std::free(devices[i].name);
		std::free(devices[i].description);
	}
	std::free(devices);
}

PwsinkDevice* pwsink_devices(uint64_t waitMs, size_t* count) noexcept {
	if (!count) return nullptr;
	*count = 0;
	if (pwsink_init() != 0) return nullptr;
	try {
		auto devices = Engine::instance().devices(waitMs);
		if (devices.empty()) return nullptr;
		auto* result = static_cast<PwsinkDevice*>(std::calloc(devices.size(), sizeof(PwsinkDevice)));
		if (!result) return nullptr;
		for (size_t i = 0; i < devices.size(); ++i) {
			result[i].name = strdup(devices[i].name.c_str());
			result[i].description = strdup(devices[i].description.c_str());
			if (!result[i].name || !result[i].description) {
				pwsink_free_devices(result, i + 1);
				return nullptr;
			}
		}
		*count = devices.size();
		return result;
	} catch (...) {
		return nullptr;
	}
}

int pwsink_connected() noexcept {
	return pwsink_init() == 0 && Engine::instance().connected.load();
}

uint64_t pwsink_process_calls(Stream* stream) noexcept {
	return stream ? stream->processCalls.load() : 0;
}

uint64_t pwsink_resampler_frames(Stream* stream) noexcept {
	return stream ? stream->resamplerFrames.load() : 0;
}

int pwsink_is_active(Stream* stream) noexcept {
	return stream && stream->attachedNs.load() && stream->active.load();
}

uint64_t pwsink_pool_size() noexcept {
	return pwsink_init() == 0 ? Engine::instance().poolSize.load() : 0;
}

uint64_t pwsink_attached_streams() noexcept {
	return pwsink_init() == 0 ? Engine::instance().attachedCount.load() : 0;
}

void pwsink_set_pool_limits(uint64_t max, uint64_t idleMs) noexcept {
	if (pwsink_init() == 0) Engine::instance().setLimits(max, idleMs);
}

void pwsink_block_loop(uint64_t ms) noexcept {
	if (pwsink_init() == 0) Engine::instance().blockLoop(ms);
}

} // extern "C"
