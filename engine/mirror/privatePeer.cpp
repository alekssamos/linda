#include "privatePeer.hpp"

#include <cerrno>
#include <cstring>
#include <sys/socket.h>

namespace mirror::detail {
namespace {
// The walk's window is typically at most a few dozen. Backstop it across
// concurrent documents and prevent a stalled peer accumulating output.
constexpr size_t MAX_PENDING = 1024;
constexpr size_t MAX_QUEUED = 1u << 20;
constexpr size_t READ_BUDGET = 1u << 20;
constexpr size_t MAX_FRAME = 128u << 20; // D-Bus maximum
constexpr size_t READ_SIZE = 64u << 10;
constexpr int BATCH = 16;
constexpr GIOCondition READABLE = GIOCondition(G_IO_IN | G_IO_ERR | G_IO_HUP | G_IO_NVAL);

GError* failure(GIOErrorEnum code) {
	const char* reason = code == G_IO_ERROR_CANCELLED	? "operation cancelled"
						 : code == G_IO_ERROR_TIMED_OUT ? "no reply in time"
														: "private connection closed";
	return g_error_new_literal(G_IO_ERROR, code, reason);
}
} // namespace

PrivatePeer::Request::Request(
	PrivatePeer& peer, gint64 until, std::unique_ptr<Response> action, GCancellable* cancel)
	: serial(peer.serial), deadline(until), reply(std::move(action)),
	  token(cancel ? G_CANCELLABLE(g_object_ref(cancel)) : nullptr, g_object_unref) {
	// Cancellation can come from any thread. Wake the context without
	// touching its request list. Disconnect joins a concurrent handler.
	if (cancel) {
		observer = g_cancellable_connect(cancel, G_CALLBACK(+[](GCancellable*, gpointer data) {
			auto& self = *static_cast<PrivatePeer*>(data);
			self.interrupted.store(true);
			g_main_context_wakeup(g_source_get_context(self.source.get()));
		}),
			&peer, nullptr);
	}
}
PrivatePeer::Request::~Request() {
	if (observer) g_cancellable_disconnect(token.get(), observer);
}
PrivatePeer::PrivatePeer(Object<GSocketConnection> conn)
	: stream(std::move(conn)), fd(g_socket_get_fd(g_socket_connection_get_socket(stream.get()))) {
	buffer.reserve(READ_SIZE);
}
PrivatePeer::~PrivatePeer() {
	if (source) g_source_destroy(source.get());
}

// One source for the socket, outstanding deadlines and cancellation. Dispatch
// in the engine's own loop to avoid two thread handoffs per small method call.
void PrivatePeer::attach(GMainContext* context) {
	static GSourceFuncs funcs{
		[](GSource* ptr, gint* timeout) -> gboolean {
			*timeout = -1;
			return reinterpret_cast<Source*>(ptr)->peer->interrupted.load();
		},
		[](GSource* ptr) -> gboolean {
			auto* self = reinterpret_cast<Source*>(ptr)->peer;
			return self->interrupted.load() || (self->handle && g_source_query_unix_fd(ptr, self->handle));
		},
		[](GSource* ptr, GSourceFunc, gpointer) noexcept -> gboolean {
			// A completion can release the last Client or queue more work.
			auto self = reinterpret_cast<Source*>(ptr)->peer->weak_from_this().lock();
			if (!self) return G_SOURCE_REMOVE;
			try {
				self->tick();
			} catch (...) {
				self->close();
				self->expire();
			}
			return G_SOURCE_CONTINUE;
		},
		nullptr,
		nullptr,
		nullptr,
	};
	source.reset(g_source_new(&funcs, sizeof(Source)));
	reinterpret_cast<Source*>(source.get())->peer = this;
	handle = g_source_add_unix_fd(source.get(), fd, READABLE);
	g_source_attach(source.get(), context);
}
void PrivatePeer::due(gint64 at) noexcept {
	if (at != alarm) {
		alarm = at;
		g_source_set_ready_time(source.get(), at);
	}
}
void PrivatePeer::close() noexcept {
	if (!closed) {
		closed = true;
		g_source_remove_unix_fd(source.get(), handle);
		handle = nullptr;
		g_socket_close(g_socket_connection_get_socket(stream.get()), nullptr);
		writes.clear();
		std::vector<guchar>().swap(buffer);
	}
	due(0);
}
void PrivatePeer::expire() noexcept {
	interrupted.store(false);
	auto now = g_get_monotonic_time();
	gint64 next = -1;
	std::list<Request> failed;
	// Unlink before callbacks so retries can't invalidate the iteration or
	// recursively consume all remaining work after a lost connection.
	for (auto it = calls.begin(); it != calls.end();) {
		if (closed || g_cancellable_is_cancelled(it->token.get()) || it->deadline <= now) {
			if (failed.size() == BATCH) {
				next = 0;
				break;
			}
			auto current = it++;
			failed.splice(failed.end(), calls, current);
		} else {
			if (next < 0 || it->deadline < next) next = it->deadline;
			++it;
		}
	}
	due(next);
	for (auto& request : failed) {
		auto code = closed ? G_IO_ERROR_CLOSED : G_IO_ERROR_TIMED_OUT;
		if (g_cancellable_is_cancelled(request.token.get())) code = G_IO_ERROR_CANCELLED;
		request.reply->complete(nullptr, failure(code), 0);
	}
}
void PrivatePeer::send(
	GDBusMessage* msg, int timeout, GCancellable* cancel, std::unique_ptr<Response> reply) {
	auto* context = g_main_context_get_thread_default();
	if (!context || !g_main_context_is_owner(context) ||
		(source && context != g_source_get_context(source.get())))
		throw std::logic_error("private accessibility peer used outside the engine context");
	if (!source) attach(context);
	if (calls.size() >= MAX_PENDING) throw Error("too many pending private calls", FailureKind::OverLimit);
	// Never reuse a serial for a late reply on this stream.
	if (serial == UINT32_MAX)
		close();
	else
		++serial;
	auto deadline = g_get_monotonic_time() + 1000LL * timeout;
	calls.emplace_back(*this, deadline, std::move(reply), cancel);
	if (closed) return due(0);
	if (alarm < 0 || deadline < alarm) due(deadline);
	if (g_cancellable_is_cancelled(cancel)) return;
	g_dbus_message_set_serial(msg, serial);
	gsize length = 0;
	Bytes data(g_dbus_message_to_blob(msg, &length, G_DBUS_CAPABILITY_FLAGS_NONE, nullptr), g_free);
	if (!data || length > MAX_QUEUED - queued) return close();
	Output output{std::move(data), length, 0, serial};
	if (writes.empty()) {
		if (write(output) || closed) return;
		g_source_modify_unix_fd(source.get(), handle, GIOCondition(READABLE | G_IO_OUT));
	}
	// Once queued, an error must still complete this request asynchronously.
	try {
		writes.push_back(std::move(output));
		queued += length;
	} catch (...) {
		close();
	}
}
bool PrivatePeer::write(Output& output) {
	auto n = ::send(
		fd, output.bytes.get() + output.offset, output.length - output.offset, MSG_NOSIGNAL | MSG_DONTWAIT);
	if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) return false;
	if (n <= 0) {
		close();
		return false;
	}
	output.offset += size_t(n);
	return output.offset == output.length;
}
void PrivatePeer::flush() {
	for (int i = 0; !writes.empty() && i < BATCH; ++i) {
		auto& output = writes.front();
		// Drop requests cancelled before the first byte was sent. A partial
		// frame must finish to preserve the stream. Its reply is ignored.
		auto entry = std::ranges::find(calls, output.serial, &Request::serial);
		auto active = entry != calls.end() && !g_cancellable_is_cancelled(entry->token.get()) &&
					  entry->deadline > g_get_monotonic_time();
		if ((output.offset || active) && !write(output)) return;
		queued -= output.length;
		writes.pop_front();
	}
	if (writes.empty()) g_source_modify_unix_fd(source.get(), handle, READABLE);
}
bool PrivatePeer::receive() {
	if (required == 16) {
		// Frames can be adjacent at unaligned offsets. GLib's header
		// reader expects words aligned to a 32-bit boundary.
		alignas(guint32) guchar header[16];
		std::memcpy(header, buffer.data() + consumed, sizeof(header));
		auto size = g_dbus_message_bytes_needed(header, sizeof(header), nullptr);
		if (size < 16 || size > gssize(MAX_FRAME)) {
			close();
			return false;
		}
		required = size;
		if (buffer.size() - consumed < required) return false;
	}
	auto length = std::exchange(required, 16);
	auto msg = own(g_dbus_message_new_from_blob(
		buffer.data() + consumed, length, G_DBUS_CAPABILITY_FLAGS_NONE, nullptr));
	consumed += length;
	if (!msg || g_dbus_message_get_num_unix_fds(msg.get())) {
		close();
		return false;
	}
	auto type = g_dbus_message_get_message_type(msg.get());
	// Signals are subscribed and sequenced on the accessibility bus.
	if (type == G_DBUS_MESSAGE_TYPE_SIGNAL) return true;
	if (type != G_DBUS_MESSAGE_TYPE_METHOD_RETURN && type != G_DBUS_MESSAGE_TYPE_ERROR) {
		close();
		return false;
	}
	auto serial = g_dbus_message_get_reply_serial(msg.get());
	auto entry = std::ranges::find(calls, serial, &Request::serial);
	if (entry == calls.end()) return true; // cancelled or timed out
	auto reply = std::move(entry->reply);
	auto cancelled = g_cancellable_is_cancelled(entry->token.get());
	auto expired = entry->deadline <= g_get_monotonic_time();
	calls.erase(entry);
	if (cancelled || expired)
		reply->complete(nullptr, failure(cancelled ? G_IO_ERROR_CANCELLED : G_IO_ERROR_TIMED_OUT), 0);
	else
		reply->complete(msg.release(), nullptr, length);
	return true;
}
void PrivatePeer::tick() {
	expire();
	if (closed) return;
	if (!writes.empty()) flush();
	// Yield regularly to incoming focus changes, cancellation and commands.
	auto end = g_get_monotonic_time() + 1500;
	int count = 0;
	size_t total = 0;
	while (!closed && count < BATCH && total < READ_BUDGET) {
		if (buffer.size() - consumed >= required) {
			if (receive()) ++count;
			if (g_get_monotonic_time() > end) break;
			continue;
		}
		if (consumed) {
			buffer.erase(buffer.begin(), buffer.begin() + consumed);
			consumed = 0;
			if (buffer.capacity() > READ_BUDGET && buffer.size() < READ_SIZE) buffer.shrink_to_fit();
		}
		guchar bytes[READ_SIZE];
		// Grow with actual input, never a peer-provided length alone.
		auto n = ::recv(fd, bytes, std::min(sizeof(bytes), MAX_FRAME - buffer.size()), MSG_DONTWAIT);
		if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) break;
		if (n <= 0) {
			close();
			break;
		}
		if (buffer.size() + size_t(n) > buffer.capacity() && buffer.capacity() > MAX_FRAME / 2)
			buffer.reserve(MAX_FRAME);
		buffer.insert(buffer.end(), bytes, bytes + n);
		total += size_t(n);
	}
	if (closed)
		expire();
	else if (buffer.size() - consumed >= required)
		due(0);
}
} // namespace mirror::detail
