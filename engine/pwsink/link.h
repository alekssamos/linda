#pragma once

#include "engine.h"

namespace linda::audio {

// Heap allocated so PipeWire's hooks and callback data never move.
class Link {
public:
	Link(Engine& engine, const std::shared_ptr<Stream>& stream): stream(stream), engine(engine) {}
	Link(const Link&) = delete;
	Link& operator=(const Link&) = delete;
	~Link();
	bool attach(pw_core* core, uint64_t now);
	void watchNode(pw_registry* registry);
	void setActive(bool active);
	const std::shared_ptr<Stream> stream;

private:
	void process() noexcept;
	uint64_t fill(pw_buffer& buffer, uint64_t pos, uint64_t available) noexcept;
	Engine& engine;
	pw_stream* output = nullptr;
	pw_node* node = nullptr;
	spa_hook hook{}, nodeHook{};
	pw_stream_events events{};
	pw_node_events nodeEvents{};
};

} // namespace linda::audio
