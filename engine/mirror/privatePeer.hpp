#pragma once

#include "local.hpp"

#include <atomic>
#include <deque>
#include <list>

namespace mirror::detail {
// GDBus and the engine's private socket share reply decoding and accounting.
// complete() consumes one message or error, optionally with its exact wire size.
struct Response {
	virtual ~Response() = default;
	virtual void complete(GDBusMessage*, GError*, gsize bytes) noexcept = 0;
};

// Only the browse-mode thread owns and dispatches this connection. The
// accessibility bus, subscriptions and synchronous clients stay with GDBus.
class PrivatePeer final : public std::enable_shared_from_this<PrivatePeer> {
	struct Request {
		uint32_t serial;
		gint64 deadline;
		std::unique_ptr<Response> reply;
		Object<GCancellable> token;
		gulong observer = 0;
		Request(PrivatePeer& peer, gint64 until, std::unique_ptr<Response> action, GCancellable* cancel);
		~Request();
	};
	using Bytes = std::unique_ptr<guchar, decltype(&g_free)>;
	struct Output {
		Bytes bytes;
		size_t length, offset;
		uint32_t serial;
	};
	struct Source {
		GSource base;
		PrivatePeer* peer;
	};

	Object<GSocketConnection> stream;
	int fd;
	SourcePtr source{nullptr, g_source_unref};
	gpointer handle = nullptr;
	std::atomic<bool> interrupted{};
	std::list<Request> calls;
	uint32_t serial = 0;
	gint64 alarm = -1;
	bool closed = false;
	std::deque<Output> writes;
	size_t queued = 0;
	std::vector<guchar> buffer;
	size_t consumed = 0;
	size_t required = 16;

	void attach(GMainContext* context);
	void due(gint64 at) noexcept;
	void close() noexcept;
	void expire() noexcept;
	bool write(Output&);
	void flush();
	bool receive();
	void tick();

public:
	explicit PrivatePeer(Object<GSocketConnection> conn);
	~PrivatePeer();
	void send(GDBusMessage* msg, int timeout, GCancellable* cancel, std::unique_ptr<Response> reply);
};
} // namespace mirror::detail
