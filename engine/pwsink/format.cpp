#include "stream.h"

#include <algorithm>
#include <bit>
#include <cmath>
#include <cstring>

namespace linda::audio {

std::optional<Format> Format::fromWave(uint32_t tag, uint32_t channels, uint32_t rate, uint32_t bits) {
	if (channels < 1 || channels > maxChannels || rate < 8000 || rate > 192000) return {};
	spa_audio_format sample;
	if (tag == 1) {
		switch (bits) {
			case 8: sample = SPA_AUDIO_FORMAT_U8; break;
			case 16: sample = SPA_AUDIO_FORMAT_S16_LE; break;
			// WAVE stores 24-bit samples in three bytes, never S24_32.
			case 24: sample = SPA_AUDIO_FORMAT_S24_LE; break;
			case 32: sample = SPA_AUDIO_FORMAT_S32_LE; break;
			default: return {};
		}
	} else if (tag == 3 && bits == 32) {
		sample = SPA_AUDIO_FORMAT_F32_LE;
	} else if (tag == 3 && bits == 64) {
		sample = SPA_AUDIO_FORMAT_F64_LE;
	} else {
		return {};
	}
	return Format{sample, channels, rate, bits / 8 * channels};
}

spa_audio_info_raw Format::raw() const noexcept {
	constexpr auto mono = SPA_AUDIO_CHANNEL_MONO;
	constexpr auto fl = SPA_AUDIO_CHANNEL_FL, fr = SPA_AUDIO_CHANNEL_FR, fc = SPA_AUDIO_CHANNEL_FC;
	constexpr auto rl = SPA_AUDIO_CHANNEL_RL, rr = SPA_AUDIO_CHANNEL_RR, rc = SPA_AUDIO_CHANNEL_RC;
	constexpr auto sl = SPA_AUDIO_CHANNEL_SL, sr = SPA_AUDIO_CHANNEL_SR, lfe = SPA_AUDIO_CHANNEL_LFE;
	static constexpr uint32_t layouts[maxChannels][maxChannels] = {
		{mono}, {fl, fr}, {fl, fr, fc}, {fl, fr, rl, rr},
		{fl, fr, fc, rl, rr}, {fl, fr, fc, lfe, rl, rr},
		{fl, fr, fc, lfe, rl, rr, rc}, {fl, fr, fc, lfe, rl, rr, sl, sr},
	};
	spa_audio_info_raw info{};
	info.format = sample;
	info.rate = rate;
	info.channels = channels;
	std::copy_n(layouts[channels - 1], channels, info.position);
	return info;
}

namespace {
// Audio can begin at an unaligned address. The data is WAVE little endian
// regardless of the host, including the two floating point representations.
template<typename T, typename Scale>
void scale(uint8_t* p, Scale apply) noexcept {
	std::array<uint8_t, sizeof(T)> bytes;
	std::memcpy(bytes.data(), p, bytes.size());
	if constexpr (std::endian::native == std::endian::big) std::ranges::reverse(bytes);
	bytes = std::bit_cast<decltype(bytes)>(static_cast<T>(apply(std::bit_cast<T>(bytes))));
	if constexpr (std::endian::native == std::endian::big) std::ranges::reverse(bytes);
	std::memcpy(p, bytes.data(), bytes.size());
}

template<typename T>
T unit(T value) noexcept {
	return std::isnan(value) ? 0 : std::clamp(value, T(-1), T(1));
}
} // namespace

void Format::applyGain(std::span<uint8_t> data, const std::array<float, maxChannels>& gains) const noexcept {
	if (sample != SPA_AUDIO_FORMAT_F32_LE && sample != SPA_AUDIO_FORMAT_F64_LE &&
		std::all_of(gains.begin(), gains.begin() + channels, [](float g) { return g == 1; })) return;
	const size_t width = stride / channels;
	while (data.size() >= stride) {
		for (uint32_t c = 0; c < channels; ++c) {
			const auto gain = gains[c];
			auto* p = data.data() + c * width;
			switch (sample) {
				case SPA_AUDIO_FORMAT_U8:
					*p = static_cast<uint8_t>(std::round((*p - 128) * gain + 128));
					break;
				case SPA_AUDIO_FORMAT_S16_LE:
					scale<int16_t>(p, [gain](int16_t v) { return std::round(v * gain); });
					break;
				case SPA_AUDIO_FORMAT_S24_LE: {
					const int32_t x = p[0] | p[1] << 8 | p[2] << 16;
					const int32_t signedValue = (x ^ 0x800000) - 0x800000;
					const auto value = static_cast<int32_t>(std::round(signedValue * gain));
					p[0] = value;
					p[1] = value >> 8;
					p[2] = value >> 16;
					break;
				}
				case SPA_AUDIO_FORMAT_S32_LE:
					// Keep all 32 bits of precision before rounding.
					scale<int32_t>(p, [gain](int32_t v) { return std::round(double(v) * gain); });
					break;
				case SPA_AUDIO_FORMAT_F32_LE:
					scale<float>(p, [gain](float v) { return unit(v * gain); });
					break;
				case SPA_AUDIO_FORMAT_F64_LE:
					scale<double>(p, [gain](double v) { return unit(v * gain); });
					break;
				default: break;
			}
		}
		data = data.subspan(stride);
	}
}

} // namespace linda::audio
