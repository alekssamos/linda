#pragma once

#include "internal.hpp"

namespace mirror::detail {

struct UnixAddress {
	std::string name;
	bool abstract = false;
	std::string guid;
};
UnixAddress unixAddress(std::string_view address);

// A private context and an absolute deadline, shared across connect and
// authentication. A cancelled operation must finish before the scope ends.
class Attempt {
	Context context;
	Cancellation cancellation;
	gint64 end;
	SourcePtr timer;
	std::string what;
	GAsyncResult* result = nullptr;

public:
	Attempt(Milliseconds timeout, GCancellable* parent, std::string what);
	~Attempt();
	GCancellable* token() const { return cancellation.token; }
	gint64 remaining() const;
	[[noreturn]] void fail(GError* error) const;
	static void ready(GObject*, GAsyncResult* result, gpointer data);
	Object<GAsyncResult> wait();
	Object<GSocketConnection> connect(const UnixAddress& address);
};

Object<GSocketConnection> engineStream(
	const std::string& address, discovery::Peer peer, Milliseconds limit, GCancellable* cancel);
namespace x11 {
struct Display {
	uint32_t number = 0;
	size_t screen = 0;
	bool operator==(const Display&) const = default;
};
std::optional<Display> parseDisplay(std::string_view display);
std::optional<std::string> cookie(std::string_view file, std::string_view host, uint32_t number);
std::optional<std::string> exchange(
	Attempt& attempt, GSocket* socket, std::optional<std::string> cookie, size_t screen);
std::optional<std::string> rootProperty(std::string_view display, Milliseconds limit, GCancellable* cancel);
} // namespace x11

} // namespace mirror::detail
