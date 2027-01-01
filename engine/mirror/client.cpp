#include "privatePeer.hpp"

#include <mutex>

namespace mirror {
using namespace detail;

Counters Counters::operator-(const Counters& o) const {
	return {calls - o.calls, replyBytes - o.replyBytes, errors - o.errors, timeouts - o.timeouts};
}
Counters Counters::operator+(const Counters& o) const {
	return {calls + o.calls, replyBytes + o.replyBytes, errors + o.errors, timeouts + o.timeouts};
}

bool Failure::isGone() const {
	return kind == FailureKind::ErrorReply && name == "org.freedesktop.DBus.Error.UnknownObject";
}
bool Failure::isUnknownMethod() const {
	return kind == FailureKind::ErrorReply && name == "org.freedesktop.DBus.Error.UnknownMethod";
}
bool Failure::worthRetrying() const {
	return kind == FailureKind::Timeout || kind == FailureKind::Connection || kind == FailureKind::NotMade;
}
std::string Failure::describe() const {
	switch (kind) {
		case FailureKind::Timeout:
			return "no reply in time";
		case FailureKind::ErrorReply:
			return message.empty() ? name : name + ": " + message;
		case FailureKind::Undecodable:
			return expected.empty() ? message : "reply of signature " + received + ", expected " + expected;
		case FailureKind::NotMade:
			return "not made: " + message;
		case FailureKind::OverLimit:
			return "not taken: over the object limit";
		default:
			return message;
	}
}

Error::Error(std::string reason, FailureKind kind)
	: std::runtime_error(reason), failure{kind, {}, std::move(reason), {}, {}} {}
Error::Error(std::string reason, Failure failure)
	: std::runtime_error(std::move(reason)), failure(std::move(failure)) {}

namespace {
using Message = Object<GDBusMessage>;

Message makeCall(const Client& c, const std::string& path, const std::string& iface,
	const std::string& member, GVariant* args) {
	const char* dest = c.transport == Transport::Bus ? c.appBus.c_str() : nullptr;
	if ((!c.conn && c.transport != Transport::PeerToPeer) ||
		(dest && (!g_dbus_is_name(dest) || c.appBus.find('\0') != std::string::npos)) ||
		path.find('\0') != std::string::npos || !g_variant_is_object_path(path.c_str()) ||
		iface.find('\0') != std::string::npos || !g_dbus_is_interface_name(iface.c_str()) ||
		member.find('\0') != std::string::npos || !g_dbus_is_member_name(member.c_str()) ||
		(args && !g_variant_is_of_type(args, G_VARIANT_TYPE_TUPLE))) {
		if (args && g_variant_is_floating(args)) g_variant_unref(args);
		return own<GDBusMessage>(nullptr);
	}
	auto call = own(g_dbus_message_new_method_call(dest, path.c_str(), iface.c_str(), member.c_str()));
	if (args) g_dbus_message_set_body(call.get(), args);
	return call;
}

Reply parseReply(GDBusMessage* msg, const GError* error) {
	Reply r;
	auto& f = r.failure;
	if (error) {
		f.message = error->message;
		if (g_error_matches(error, G_IO_ERROR, G_IO_ERROR_TIMED_OUT))
			f.kind = FailureKind::Timeout;
		else if (g_error_matches(error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
			f.kind = FailureKind::Cancelled;
		else if (g_error_matches(error, G_IO_ERROR, G_IO_ERROR_INVALID_ARGUMENT))
			f.kind = FailureKind::NotMade;
		else
			f.kind = FailureKind::Connection;
	} else if (!msg) {
		f.kind = FailureKind::NotMade;
		f.message = "invalid D-Bus request";
	} else if (g_dbus_message_get_message_type(msg) == G_DBUS_MESSAGE_TYPE_ERROR) {
		f.kind = FailureKind::ErrorReply;
		if (auto name = g_dbus_message_get_error_name(msg)) f.name = name;
		auto* body = g_dbus_message_get_body(msg);
		if (body && g_variant_n_children(body)) {
			Variant first(g_variant_get_child_value(body, 0), g_variant_unref);
			if (g_variant_is_of_type(first.get(), G_VARIANT_TYPE_STRING))
				f.message = g_variant_get_string(first.get(), nullptr);
		}
	} else {
		auto* body = g_dbus_message_get_body(msg);
		r.body =
			Variant(body ? g_variant_ref(body) : g_variant_ref_sink(g_variant_new("()")), g_variant_unref);
	}
	return r;
}
} // namespace

// The state outlives the initiating Client when it has outstanding async
// calls. No mutex is held while GIO or a completion callback is running.
struct Client::Accounting {
	std::mutex mutex;
	Counters counts;
	std::optional<std::string> lost;
	bool measure = false;

	bool start() {
		std::lock_guard lock(mutex);
		++counts.calls;
		return measure;
	}

	Reply finish(GDBusMessage* msg, GError* error, bool measureBytes, gsize size = 0) {
		auto response = own(msg);
		GErrorPtr issue(error, g_error_free);
		auto reply = parseReply(msg, error);
		if (reply && measureBytes && !size) {
			g_free(g_dbus_message_to_blob(msg, &size, G_DBUS_CAPABILITY_FLAGS_UNIX_FD_PASSING, nullptr));
		}
		std::lock_guard lock(mutex);
		if (reply)
			counts.replyBytes += measureBytes ? size : 0;
		else {
			++counts.errors;
			if (reply.isTimeout()) ++counts.timeouts;
			if (reply.isConnectionLost() && !lost) lost = reply.failure.describe();
		}
		return reply;
	}

	std::shared_ptr<PrivatePeer> peer;
	struct Pending final : Response {
		std::shared_ptr<Accounting> state;
		std::function<void(Reply)> completion;
		bool measureBytes;
		Pending(std::shared_ptr<Accounting> s, std::function<void(Reply)> callback, bool measure)
			: state(std::move(s)), completion(std::move(callback)), measureBytes(measure) {}

		static void done(GObject* conn, GAsyncResult* result, gpointer data) noexcept {
			std::unique_ptr<Pending> pending(static_cast<Pending*>(data));
			GError* error = nullptr;
			auto* msg =
				g_dbus_connection_send_message_with_reply_finish(G_DBUS_CONNECTION(conn), result, &error);
			pending->complete(msg, error);
		}

		void complete(GDBusMessage* msg, GError* error, gsize size = 0) noexcept override {
			Reply reply;
			try {
				reply = state->finish(msg, error, measureBytes, size);
			} catch (...) {
				reply.failure.kind = FailureKind::Undecodable;
			}
			try {
				completion(std::move(reply));
			} catch (...) {
				// A C++ exception must not escape through GLib's dispatcher.
			}
		}
	};
};

Client::Client(Connection connection, std::string app, Transport kind, Milliseconds limit)
	: conn(std::move(connection)), appBus(std::move(app)), transport(kind), method(limit),
	  accounting(std::make_shared<Accounting>()) {
	if (method.count() == 0 && conn)
		method = Milliseconds{GPOINTER_TO_INT(g_object_get_data(G_OBJECT(conn.get()), TIMEOUT_KEY))};
	if (method.count() == 0) method = Milliseconds{1000};
}

Client Client::enginePeer(std::string app, const std::string& address, discovery::Peer owner,
	discovery::Timeouts limits, GCancellable* cancel) {
	auto connection = engineStream(address, owner, limits.connect, cancel);
	Client client({}, std::move(app), Transport::PeerToPeer, limits.method);
	client.accounting->peer = std::make_shared<PrivatePeer>(std::move(connection));
	return client;
}
Client Client::bus(Connection conn, std::string app, Milliseconds method) {
	return Client(std::move(conn), std::move(app), Transport::Bus, method);
}
Client Client::p2p(Connection conn, std::string app, Milliseconds method) {
	return Client(std::move(conn), std::move(app), Transport::PeerToPeer, method);
}
Counters Client::counters() const {
	std::lock_guard lock(accounting->mutex);
	return accounting->counts;
}
void Client::measureReplyBytes(bool enabled) {
	std::lock_guard lock(accounting->mutex);
	accounting->measure = enabled;
}
std::optional<std::string> Client::lost() const {
	std::lock_guard lock(accounting->mutex);
	return accounting->lost;
}

Reply Client::call(const std::string& path, const std::string& iface, const std::string& member,
	GVariant* args, GCancellable* cancel, Milliseconds timeout) const {
	auto msg = makeCall(*this, path, iface, member, args);
	auto measure = accounting->start();
	GError* error = nullptr;
	if (!msg || !conn) return accounting->finish(nullptr, nullptr, measure);
	auto* reply = g_dbus_connection_send_message_with_reply_sync(conn.get(), msg.get(),
		G_DBUS_SEND_MESSAGE_FLAGS_NONE, millis(timeout.count() ? timeout : method), nullptr, cancel, &error);
	return accounting->finish(reply, error, measure);
}

void Client::callAsync(const std::string& path, const std::string& iface, const std::string& member,
	GVariant* args, std::function<void(Reply)> completion, GCancellable* cancel, Milliseconds timeout) const {
	auto msg = makeCall(*this, path, iface, member, args);
	using Pending = Accounting::Pending;
	auto* pending = new Pending{accounting, std::move(completion), accounting->start()};
	if (msg && accounting->peer) {
		accounting->peer->send(msg.get(), millis(timeout.count() ? timeout : method), cancel,
			std::unique_ptr<Response>(pending));
	} else if (msg && conn) {
		g_dbus_connection_send_message_with_reply(conn.get(), msg.get(), G_DBUS_SEND_MESSAGE_FLAGS_NONE,
			millis(timeout.count() ? timeout : method), nullptr, cancel, Pending::done, pending);
	} else {
		SourcePtr idle(g_idle_source_new(), g_source_unref);
		g_source_set_priority(idle.get(), G_PRIORITY_DEFAULT);
		g_source_set_callback(
			idle.get(),
			[](gpointer data) -> gboolean {
				static_cast<Pending*>(data)->complete(nullptr, nullptr);
				return G_SOURCE_REMOVE;
			},
			pending, [](gpointer data) { delete static_cast<Pending*>(data); });
		g_source_attach(idle.get(), g_main_context_get_thread_default());
	}
}

Variant Client::request(const std::string& path, const std::string& iface, const std::string& member,
	GVariant* args, GCancellable* cancel, Milliseconds timeout) const {
	auto reply = call(path, iface, member, args, cancel, timeout);
	if (!reply) throw callError(*this, path, iface, member, reply.failure);
	return std::move(reply.body);
}
} // namespace mirror
