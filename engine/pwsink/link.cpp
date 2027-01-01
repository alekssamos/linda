#include "link.h"

#include <algorithm>
#include <cstring>

#include <spa/param/audio/format-utils.h>

namespace linda::audio {

bool Link::attach(pw_core* core, uint64_t now) {
	// WirePlumber handles fallback to the default and moving back when the
	// selected sink reappears. Never force the quantum for other clients.
	auto* props = pw_properties_new(
		"media.type", "Audio", "media.category", "Playback", "media.role", "Accessibility",
		"media.name", "Linda", "application.name", "Linda", "application.id", "linda",
		"node.name", "linda", "node.description", "Linda", "node.latency", "512/48000",
		"state.restore-props", engine.restoreVolume.load() ? "true" : "false",
		"state.restore-target", "false", nullptr);
	if (!props) return false;
	if (!stream->target.empty()) pw_properties_set(props, "target.object", stream->target.c_str());
	output = pw_stream_new(core, "Linda", props);
	if (!output) return false;
	stream->prepareAttach();
	events.version = PW_VERSION_STREAM_EVENTS;
	events.state_changed = [](void* data, pw_stream_state, pw_stream_state state, const char*) noexcept {
		auto& link = *static_cast<Link*>(data);
		link.stream->streaming.store(state == PW_STREAM_STATE_STREAMING);
		if (state == PW_STREAM_STATE_ERROR || state == PW_STREAM_STATE_UNCONNECTED) {
			link.stream->broken.store(true);
		}
		link.engine.signal();
	};
	events.process = [](void* data) noexcept { static_cast<Link*>(data)->process(); };
	pw_stream_add_listener(output, &hook, &events, this);
	auto info = stream->format.raw();
	alignas(spa_pod) uint8_t bytes[1024];
	spa_pod_builder builder = SPA_POD_BUILDER_INIT(bytes, sizeof(bytes));
	const spa_pod* params[] = {spa_format_audio_raw_build(&builder, SPA_PARAM_EnumFormat, &info)};
	const auto flags = static_cast<pw_stream_flags>(
		PW_STREAM_FLAG_AUTOCONNECT | PW_STREAM_FLAG_MAP_BUFFERS | PW_STREAM_FLAG_RT_PROCESS);
	if (!params[0] || pw_stream_connect(output, PW_DIRECTION_OUTPUT, PW_ID_ANY, flags, params, 1) < 0) {
		return false;
	}
	stream->markAttached(now);
	return true;
}

Link::~Link() {
	if (node) {
		spa_hook_remove(&nodeHook);
		pw_proxy_destroy(reinterpret_cast<pw_proxy*>(node));
	}
	if (output) {
		spa_hook_remove(&hook);
		pw_stream_disconnect(output);
		pw_stream_destroy(output);
		stream->markDetached();
		stream->broken.store(false);
	}
}

void Link::setActive(bool active) {
	pw_stream_set_active(output, active);
}

void Link::watchNode(pw_registry* registry) {
	if (node || !registry) return;
	const auto id = pw_stream_get_node_id(output);
	if (id == PW_ID_ANY) return;
	node = static_cast<pw_node*>(pw_registry_bind(registry, id, PW_TYPE_INTERFACE_Node, PW_VERSION_NODE, 0));
	if (!node) return;
	nodeEvents.version = PW_VERSION_NODE_EVENTS;
	nodeEvents.info = [](void* data, const pw_node_info* info) noexcept {
		if (info->change_mask & PW_NODE_CHANGE_MASK_STATE) {
			static_cast<Stream*>(data)->running.store(info->state == PW_NODE_STATE_RUNNING);
		}
	};
	pw_node_add_listener(node, &nodeHook, &nodeEvents, stream.get());
}

uint64_t Link::fill(pw_buffer& buffer, uint64_t pos, uint64_t available) noexcept {
	buffer.size = 0;
	if (!buffer.buffer || !buffer.buffer->n_datas) return 0;
	auto& data = buffer.buffer->datas[0];
	if (!data.chunk) return 0;
	const auto stride = stream->format.stride;
	const uint64_t capacity = data.data ? data.maxsize / stride : 0;
	const auto filled = buffer.requested ? std::min(buffer.requested, capacity) : capacity;
	const auto frames = std::min(filled, available);
	if (filled) {
		auto* dst = static_cast<uint8_t*>(data.data);
		if (frames) stream->copyOut(pos, {dst, frames * stride}, engine.gain.load(std::memory_order_relaxed));
		const int silence = stream->format.sample == SPA_AUDIO_FORMAT_U8 ? 128 : 0;
		std::memset(dst + frames * stride, silence, (filled - frames) * stride);
	}
	data.chunk->offset = 0;
	data.chunk->stride = stride;
	data.chunk->size = filled * stride;
	buffer.size = frames;
	stream->noteHanded(frames, filled);
	return frames;
}

// PipeWire data thread. No allocation, locks, logging or Python calls.
// Streaming alone can precede the node joining the graph. Dequeuing then
// would silently lose the beginning of the first utterance.
void Link::process() noexcept {
	auto& s = *stream;
	if (!s.ready()) return;
	auto pos = s.beginCycle();
	const auto available = s.available(pos);
	uint64_t frames = 0;
	if (available || s.drainFrames.load(std::memory_order_relaxed)) {
		if (auto* buffer = pw_stream_dequeue_buffer(output)) {
			frames = fill(*buffer, pos, available);
			pw_stream_queue_buffer(output, buffer);
			pos += frames;
			engine.delivered.fetch_add(frames, std::memory_order_relaxed);
		}
	}
	s.endCycle(pos);
	pw_time time{};
	pw_stream_get_time_n(output, &time, sizeof(time));
	const uint64_t now = std::max<int64_t>(0, time.now);
	if (frames) {
		const double delay = time.rate.denom ?
			double(time.delay) * time.rate.num * s.format.rate / time.rate.denom : 0;
		s.publish(now, pos, delay + time.queued + time.buffered);
	}
	s.noteCycle(now, time.buffered);
}

} // namespace linda::audio
