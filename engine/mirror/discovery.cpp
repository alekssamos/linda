#include "local.hpp"

#include <cerrno>
#include <cstdlib>
#include <fcntl.h>
#include <cstring>
#include <gio/gunixsocketaddress.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

namespace mirror::detail {

UnixAddress unixAddress(std::string_view address) {
	auto refused = [] {
		return Error("refused: expected one Unix socket path or name", FailureKind::Refused);
	};
	if (!address.starts_with("unix:") || address.find(';') != address.npos ||
		address.find('\0') != address.npos)
		throw refused();
	address.remove_prefix(5);
	UnixAddress result;
	// Never pass an application-controlled string to a generic D-Bus
	// connector. Only one local socket is allowed, even on a retry.
	for (;;) {
		auto next = address.find(',');
		auto pair = address.substr(0, next);
		auto equals = pair.find('=');
		if (equals == pair.npos) throw refused();
		auto key = pair.substr(0, equals);
		auto value = pair.substr(equals + 1);
		if (key == "guid") {
			if (!result.guid.empty() || value.size() != 32 || !g_dbus_is_guid(std::string(value).c_str()))
				throw refused();
			result.guid = value;
		} else if (key == "path" || key == "abstract") {
			if (!result.name.empty() || value.empty() || value.size() > 3 * sizeof(sockaddr_un::sun_path))
				throw refused();
			std::unique_ptr<char, decltype(&g_free)> name(
				g_uri_unescape_segment(value.data(), value.data() + value.size(), nullptr), g_free);
			if (!name || !*name || std::strlen(name.get()) >= sizeof(sockaddr_un::sun_path)) throw refused();
			result.name = name.get();
			result.abstract = key == "abstract";
		} else
			throw refused();
		if (next == address.npos) break;
		address.remove_prefix(next + 1);
	}
	if (result.name.empty()) throw refused();
	return result;
}

Attempt::Attempt(Milliseconds timeout, GCancellable* parent, std::string what)
	: cancellation(parent), end(g_get_monotonic_time() + 1000LL * millis(timeout)),
	  timer(g_timeout_source_new(millis(timeout)), g_source_unref), what(std::move(what)) {
	g_source_set_callback(
		timer.get(),
		[](gpointer data) -> gboolean {
			static_cast<Attempt*>(data)->cancellation.cancel();
			return G_SOURCE_REMOVE;
		},
		this, nullptr);
	g_source_attach(timer.get(), context.context);
}
Attempt::~Attempt() {
	g_source_destroy(timer.get());
}

gint64 Attempt::remaining() const {
	if (g_cancellable_is_cancelled(cancellation.parent))
		throw Error(what + ": cancelled", FailureKind::Cancelled);
	auto usec = end - g_get_monotonic_time();
	if (usec <= 0 || g_cancellable_is_cancelled(token()))
		throw Error(what + ": timed out", FailureKind::Timeout);
	return usec;
}

void Attempt::fail(GError* error) const {
	GErrorPtr issue(error, g_error_free);
	remaining();
	if (g_error_matches(error, G_IO_ERROR, G_IO_ERROR_TIMED_OUT))
		throw Error(what + ": timed out", FailureKind::Timeout);
	throw Error(what + ": " + (issue ? issue->message : "connection failed"), FailureKind::Connection);
}
void Attempt::ready(GObject*, GAsyncResult* result, gpointer data) {
	static_cast<Attempt*>(data)->result = G_ASYNC_RESULT(g_object_ref(result));
}
Object<GAsyncResult> Attempt::wait() {
	while (!result)
		context.iterate();
	return own(std::exchange(result, nullptr));
}
Object<GSocketConnection> Attempt::connect(const UnixAddress& address) {
	remaining();
	auto socketAddress =
		own(g_unix_socket_address_new_with_type(address.name.c_str(), static_cast<int>(address.name.size()),
			address.abstract ? G_UNIX_SOCKET_ADDRESS_ABSTRACT : G_UNIX_SOCKET_ADDRESS_PATH));
	auto client = own(g_socket_client_new());
	g_socket_client_set_enable_proxy(client.get(), false);
	g_socket_client_connect_async(
		client.get(), G_SOCKET_CONNECTABLE(socketAddress.get()), token(), ready, this);
	auto pending = wait();
	GError* error = nullptr;
	auto connection = own(g_socket_client_connect_finish(client.get(), pending.get(), &error));
	if (!connection) fail(error);
	return connection;
}
} // namespace mirror::detail

namespace mirror::discovery {
using namespace detail;
namespace {

void checkPeer(GSocketConnection* stream, Peer expected) {
	int fd = g_socket_get_fd(g_socket_connection_get_socket(stream));
	ucred cred{};
	socklen_t size = sizeof(cred);
	if (getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &cred, &size) != 0 || size != sizeof(cred) || cred.pid <= 0)
		throw Error("refused: could not read peer credentials", FailureKind::Refused);
	Peer found{static_cast<uint32_t>(cred.pid), cred.uid};
	if (found != expected) {
		throw Error("refused: socket is served by process " + std::to_string(found.pid) + " of user " +
						std::to_string(found.uid) + ", expected application's process " +
						std::to_string(expected.pid) + " of user " + std::to_string(expected.uid),
			FailureKind::Refused);
	}
}

// GDBus may ignore cancellation while waiting for the bus's Hello
// method after authentication. Wake its worker by shutting down the socket.
// The duplicate stays valid across concurrent closes and descriptor reuse.
// Disconnect waits for a concurrent callback before we release it.
class HandshakeGuard {
	GCancellable* token;
	int fd;
	gulong id;
	static void stop(GCancellable*, gpointer data) noexcept {
		int socket = GPOINTER_TO_INT(data);
		while (shutdown(socket, SHUT_RDWR) < 0 && errno == EINTR) {
		}
	}

public:
	HandshakeGuard(GSocketConnection* stream, GCancellable* token) : token(token) {
		auto* socket = g_socket_connection_get_socket(stream);
		fd = fcntl(g_socket_get_fd(socket), F_DUPFD_CLOEXEC, 0);
		if (fd < 0) throw Error("cannot monitor D-Bus handshake", FailureKind::Connection);
		id = g_cancellable_connect(token, G_CALLBACK(stop), GINT_TO_POINTER(fd), nullptr);
	}
	HandshakeGuard(const HandshakeGuard&) = delete;
	~HandshakeGuard() {
		if (id) g_cancellable_disconnect(token, id);
		close(fd);
	}
};

Connection open(
	const std::string& address, std::optional<Peer> peer, Timeouts timeouts, GCancellable* cancel) {
	auto parsed = unixAddress(address);
	Attempt attempt(timeouts.connect, cancel, "connecting to accessibility service");
	auto stream = attempt.connect(parsed);
	// Check both credentials on this exact socket before sending even the
	// first authentication byte. Never reconnect via the untrusted address.
	if (peer) checkPeer(stream.get(), *peer);
	HandshakeGuard guard(stream.get(), attempt.token());
	auto flags = G_DBUS_CONNECTION_FLAGS_AUTHENTICATION_CLIENT;
	if (!peer)
		flags = static_cast<GDBusConnectionFlags>(flags | G_DBUS_CONNECTION_FLAGS_MESSAGE_BUS_CONNECTION);
	g_dbus_connection_new(
		G_IO_STREAM(stream.get()), nullptr, flags, nullptr, attempt.token(), Attempt::ready, &attempt);
	auto pending = attempt.wait();
	GError* error = nullptr;
	auto* raw = g_dbus_connection_new_finish(pending.get(), &error);
	if (!raw) attempt.fail(error);
	Connection conn(raw, g_object_unref);
	attempt.remaining();
	g_dbus_connection_set_exit_on_close(conn.get(), false);
	auto guid = g_dbus_connection_get_guid(conn.get());
	if (!peer && !parsed.guid.empty() && (!guid || parsed.guid != guid))
		throw Error("refused: unexpected bus GUID", FailureKind::Refused);
	g_object_set_data(G_OBJECT(conn.get()), TIMEOUT_KEY, GINT_TO_POINTER(millis(timeouts.method)));
	return conn;
}
std::string env(const char* key) {
	auto value = std::getenv(key);
	return value ? value : "";
}
} // namespace

Connection connectBus(const std::string& address, Timeouts timeouts, GCancellable* cancel) {
	return open(address, {}, timeouts, cancel);
}
Connection connectP2p(const std::string& address, Peer peer, Timeouts timeouts, GCancellable* cancel) {
	return open(address, peer, timeouts, cancel);
}

BusAddress findBusAddress(Timeouts timeouts, GCancellable* cancel) {
	if (g_cancellable_is_cancelled(cancel)) throw Error("discovery cancelled", FailureKind::Cancelled);
	std::vector<std::string> refused;
	auto address = env("AT_SPI_BUS_ADDRESS");
	if (!address.empty()) {
		try {
			unixAddress(address);
			return {address, Source::Environment, {}};
		} catch (const Error& e) {
			refused.emplace_back(std::string("Environment: ") + e.what());
		}
	}
	auto display = env("DISPLAY");
	if (!display.empty() && env("WAYLAND_DISPLAY").empty()) {
		try {
			if (auto value = x11::rootProperty(display, timeouts.connect, cancel)) {
				unixAddress(*value);
				return {*value, Source::X11RootProperty, std::move(refused)};
			}
		} catch (const Error& e) {
			if (e.failure.kind == FailureKind::Cancelled) throw;
			refused.emplace_back(std::string("X11RootProperty: ") + e.what());
		}
	}
	auto session = env("DBUS_SESSION_BUS_ADDRESS");
	if (session.empty()) {
		auto dir = env("XDG_RUNTIME_DIR");
		if (dir.empty()) dir = "/run/user/" + std::to_string(getuid());
		std::unique_ptr<char, decltype(&g_free)> escaped(g_dbus_address_escape_value(dir.c_str()), g_free);
		session = "unix:path=" + std::string(escaped.get()) + "/bus";
	}
	auto bus = Client::bus(connectBus(session, timeouts, cancel), "org.a11y.Bus");
	address =
		decodedRequest(bus, "/org/a11y/bus", "org.a11y.Bus", "GetAddress", decode::string, nullptr, cancel);
	unixAddress(address);
	return {address, Source::SessionBus, std::move(refused)};
}
} // namespace mirror::discovery

namespace mirror::detail {
Object<GSocketConnection> engineStream(
	const std::string& address, discovery::Peer peer, Milliseconds limit, GCancellable* cancel) {
	auto parsed = unixAddress(address);
	Attempt attempt(limit, cancel, "connecting private accessibility stream");
	auto stream = attempt.connect(parsed);
	discovery::checkPeer(stream.get(), peer);
	auto* socket = g_socket_connection_get_socket(stream.get());
	g_socket_set_blocking(socket, FALSE);
	auto transfer = [&](char* bytes, size_t count, bool write) {
		while (count) {
			attempt.remaining();
			GError* error = nullptr;
			auto n = write ? g_socket_send(socket, bytes, count, attempt.token(), &error)
						   : g_socket_receive(socket, bytes, count, attempt.token(), &error);
			if (n <= 0) {
				if (!g_error_matches(error, G_IO_ERROR, G_IO_ERROR_WOULD_BLOCK)) attempt.fail(error);
				g_clear_error(&error);
				if (!g_socket_condition_timed_wait(
						socket, write ? G_IO_OUT : G_IO_IN, attempt.remaining(), attempt.token(), &error))
					attempt.fail(error);
				continue;
			}
			bytes += n;
			count -= n;
		}
	};
	// Linux D-Bus EXTERNAL. The kernel passes the real process credentials.
	// Use a single mechanism, no anonymous fallback, forwarding or UNIX FDs.
	std::string request(1, '\0');
	request += "AUTH EXTERNAL ";
	// D-Bus hex-encodes each ASCII digit of the decimal effective UID
	// (0x30 through 0x39). Linux passes peer credentials via SO_PEERCRED.
	for (char ch : std::to_string(geteuid())) {
		request += '3';
		request += ch;
	}
	request += "\r\n";
	transfer(request.data(), request.size(), true);
	std::string line;
	do {
		if (line.size() == 512) throw Error("invalid EXTERNAL response", FailureKind::Refused);
		char ch;
		transfer(&ch, 1, false);
		line += ch;
	} while (!line.ends_with("\r\n"));
	line.resize(line.size() - 2);
	if (!line.starts_with("OK ") || line.size() != 35 || !g_dbus_is_guid(line.c_str() + 3))
		throw Error("peer did not accept EXTERNAL authentication", FailureKind::Refused);
	char begin[] = "BEGIN\r\n";
	transfer(begin, sizeof(begin) - 1, true);
	attempt.remaining();
	return stream;
}
} // namespace mirror::detail
