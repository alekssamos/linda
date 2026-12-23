#include "check.hpp"
#include "../local.hpp"

#include <thread>
#include <future>
#include <gio/gunixsocketaddress.h>
#include <unistd.h>

namespace checks {
using namespace mirror::detail;
namespace {
discovery::Peer self() {
	return {static_cast<uint32_t>(getpid()), getuid()};
}

struct Listener {
	Object<GSocketListener> listener = own(g_socket_listener_new());
	std::string name;
	explicit Listener(std::string socketName = {}) {
		static unsigned next;
		name = socketName.empty() ? "mirror-test-" + std::to_string(++next) : socketName;
		auto address =
			own(g_unix_socket_address_new_with_type(name.c_str(), -1, G_UNIX_SOCKET_ADDRESS_ABSTRACT));
		CHECK(g_socket_listener_add_address(listener.get(), address.get(), G_SOCKET_TYPE_STREAM,
			G_SOCKET_PROTOCOL_DEFAULT, nullptr, nullptr, nullptr));
	}
	std::string address() const { return "unix:abstract=" + name; }
	Object<GSocketConnection> accept() {
		auto conn = own(g_socket_listener_accept(listener.get(), nullptr, nullptr, nullptr));
		CHECK(conn);
		return conn;
	}
};

GDBusMessage* receive(GDBusConnection* conn, GDBusMessage* call, gboolean incoming, gpointer data) noexcept {
	if (incoming && g_dbus_message_get_message_type(call) == G_DBUS_MESSAGE_TYPE_METHOD_CALL) {
		try {
			(*static_cast<Server*>(data))(conn, call);
		} catch (...) {
			std::abort();
		}
		g_object_unref(call);
		return nullptr;
	}
	return call;
}

template <class Connect> auto makePeer(Server serve, Connection& server, Connect connect) {
	Listener listener;
	auto future = std::async(std::launch::async, [&] {
		auto stream = listener.accept();
		auto flags = static_cast<GDBusConnectionFlags>(
			G_DBUS_CONNECTION_FLAGS_AUTHENTICATION_SERVER | G_DBUS_CONNECTION_FLAGS_DELAY_MESSAGE_PROCESSING);
		std::unique_ptr<char, decltype(&g_free)> guid(g_dbus_generate_guid(), g_free);
		auto* raw = g_dbus_connection_new_sync(
			G_IO_STREAM(stream.get()), guid.get(), flags, nullptr, nullptr, nullptr);
		CHECK(raw);
		Connection conn(raw, g_object_unref);
		g_dbus_connection_add_filter(raw, receive, new Server(std::move(serve)),
			[](gpointer data) { delete static_cast<Server*>(data); });
		g_dbus_connection_start_message_processing(raw);
		return conn;
	});
	auto conn = connect(listener.address());
	server = future.get();
	return conn;
}

Connection makePeer(Server serve, Connection& server) {
	return makePeer(std::move(serve), server,
		[](const auto& address) { return discovery::connectP2p(address, self(), {1s, 3s}); });
}
Client makeEnginePeer(Server serve, Connection& server) {
	return makePeer(std::move(serve), server,
		[](const auto& address) { return Client::enginePeer(APP, address, self(), {1s, 3s}, nullptr); });
}
// These tests connect only to private, in-process Unix listeners.
void engineCredentials() {
	using namespace discovery;
	for (auto other : {Peer{self().pid + 1, self().uid}, Peer{self().pid, self().uid + 1}}) {
		Listener listener;
		fails(FailureKind::Refused, [&] { Client::enginePeer(APP, listener.address(), other, {}, nullptr); });
		auto incoming = listener.accept();
		auto* socket = g_socket_connection_get_socket(incoming.get());
		g_socket_set_timeout(socket, 1);
		char ch;
		CHECK(g_socket_receive(socket, &ch, 1, nullptr, nullptr) == 0);
	}
	for (bool stop : {false, true}) {
		Listener listener;
		Cancellation cancellation;
		auto start = std::chrono::steady_clock::now();
		std::jthread interrupt([&] {
			if (!stop) return;
			std::this_thread::sleep_for(50ms);
			cancellation.cancel();
		});
		fails(stop ? FailureKind::Cancelled : FailureKind::Timeout, [&] {
			Client::enginePeer(
				APP, listener.address(), self(), {30s, stop ? 30s : 150ms}, cancellation.token);
		});
		CHECK(std::chrono::steady_clock::now() - start < 2s);
	}
}

void engineRequests() {
	Context context;
	Connection server;
	auto client = makeEnginePeer(
		[held = std::shared_ptr<GDBusMessage>{}](auto* conn, auto* call) mutable {
			std::string_view member = g_dbus_message_get_member(call);
			if (member == "First" || member == "Late") {
				held = {G_DBUS_MESSAGE(g_object_ref(call)), g_object_unref};
			} else if (member == "Second" || member == "AfterTimeout") {
				respond(conn, call, g_variant_new("(u)", 2u));
				respond(conn, held.get(), g_variant_new("(u)", 1u));
				held.reset();
			} else if (member == "Large") {
				respond(conn, call, g_variant_new("(s)", std::string(320000, 'x').c_str()));
			} else
				reject(conn, call, "org.freedesktop.DBus.Error.UnknownObject");
		},
		server);
	client.measureReplyBytes();
	std::vector<Reply> received;
	std::vector<std::string> completed;
	auto request = [&](const char* member, Milliseconds limit = 2s) {
		client.callAsync(
			"/o", IFACE_ACCESSIBLE, member, nullptr,
			[&, member](Reply reply) {
				completed.emplace_back(member);
				received.push_back(std::move(reply));
			},
			nullptr, limit);
	};
	auto drain = [&](size_t n) {
		while (received.size() < n)
			context.iterate();
		CHECK(received.size() == n);
	};
	request("First");
	request("Second");
	CHECK(received.empty());
	drain(2);
	CHECK(completed == std::vector<std::string>{"Second", "First"});
	CHECK(decode::role(received[0].body.get()) == 2 && decode::role(received[1].body.get()) == 1);
	// Two replies, each with a 32-byte header and a single uint32.
	CHECK(client.counters().replyBytes == 72);
	request("Late", 100ms);
	drain(3);
	CHECK(received[2].isTimeout());
	request("AfterTimeout");
	request("Large");
	request("Gone");
	drain(6);
	CHECK(decode::role(received[3].body.get()) == 2);
	CHECK(decode::string(received[4].body.get()).size() == 320000);
	CHECK(received[5].isGone());
	CHECK(client.counters().calls == 6 && client.counters().timeouts == 1 && client.counters().errors == 2);
	CHECK(!client.lost());

	// Releasing the last Client from inside a completion is safe.
	auto owner = std::make_unique<Client>(std::move(client));
	owner->callAsync("/o", IFACE_ACCESSIBLE, "Gone", nullptr, [&](Reply reply) {
		received.push_back(std::move(reply));
		owner->callAsync("/o", IFACE_ACCESSIBLE, "Gone", nullptr, [&](Reply last) {
			received.push_back(std::move(last));
			owner.reset();
		});
	});
	drain(8);
	CHECK(!owner && received[6].isGone() && received[7].isGone());
}

void engineCancellation() {
	Context context;
	Connection server;
	Cancellation cancel;
	size_t finished = 0, cancelled = 0;
	auto send = [&](const Client& client) {
		client.callAsync(
			"/o", IFACE_ACCESSIBLE, "Never", nullptr,
			[&](Reply result) {
				++finished;
				if (result.failure.kind == FailureKind::Cancelled) ++cancelled;
			},
			cancel.token, 30s);
	};
	{
		auto client = makeEnginePeer([](auto*, auto*) {}, server);
		for (int i = 0; i < 96; ++i)
			send(client);
		CHECK(!finished);
	}
	// The outstanding calls hold the socket alive until the cancelled
	// callbacks drain. Cancellation can arrive from a different thread.
	auto start = std::chrono::steady_clock::now();
	std::jthread stop([&] {
		std::this_thread::sleep_for(50ms);
		cancel.cancel();
	});
	context.iterate();
	CHECK(finished <= 16);
	while (finished < 96)
		context.iterate();
	CHECK(std::chrono::steady_clock::now() - start < 2s && finished == 96 && cancelled == 96);
	auto client = makeEnginePeer([](auto*, auto*) {}, server);
	send(client);
	CHECK(finished == 96);
	while (finished == 96)
		context.iterate();
	CHECK(cancelled == 97 && !client.lost());
}

void engineFraming() {
	Context context;
	enum class FailureAt { Auth, Frame, Output };
	struct Case {
		FailureAt stage;
		std::string bytes;
	};
	const Case failures[] = {
		{FailureAt::Auth, "REJECTED ANONYMOUS\r\n"},
		{FailureAt::Auth, std::string(600, 'x')},
		{FailureAt::Output, {}},
		{FailureAt::Frame, {}},
		{FailureAt::Frame, std::string("l\2", 2)},
		{FailureAt::Frame, std::string(16, '?')},
		{FailureAt::Frame, std::string("l\2\0\1\xff\xff\xff\xff\0\0\0\0\0\0\0\0", 16)},
	};
	for (const auto& test : failures) {
		Listener listener;
		bool auth = test.stage == FailureAt::Auth;
		Object<GSocketConnection> blocked = own<GSocketConnection>(nullptr);
		auto pending = std::async(std::launch::async, [&] {
			auto conn = listener.accept();
			g_socket_set_timeout(g_socket_connection_get_socket(conn.get()), 2);
			auto* input = g_io_stream_get_input_stream(G_IO_STREAM(conn.get()));
			auto line = [&] {
				std::string text;
				while (!text.ends_with("\r\n") && text.size() < 128) {
					char byte;
					CHECK(g_input_stream_read(input, &byte, 1, nullptr, nullptr) == 1);
					text += byte;
				}
				return text;
			};
			auto write = [&](const std::string& value) {
				auto* output = g_io_stream_get_output_stream(G_IO_STREAM(conn.get()));
				CHECK(
					g_output_stream_write_all(output, value.data(), value.size(), nullptr, nullptr, nullptr));
			};
			CHECK(line().starts_with(std::string("\0AUTH EXTERNAL ", 15)));
			if (auth) return write(test.bytes);
			write("OK 0123456789abcdef0123456789abcdef\r\n");
			CHECK(line() == "BEGIN\r\n");
			if (test.stage == FailureAt::Output)
				blocked = std::move(conn);
			else if (!test.bytes.empty())
				write(test.bytes);
		});
		auto connect = [&] {
			return Client::enginePeer(APP, listener.address(), self(), {30s, 2s}, nullptr);
		};
		if (auth) {
			fails(FailureKind::Refused, connect);
		} else {
			auto client = connect();
			size_t done = 0, lost = 0;
			if (test.stage == FailureAt::Output) {
				// Stop reading after authentication. Even if the kernel can
				// buffer several calls the final oversized frame must fail.
				for (size_t i = 0; i < 8; ++i) {
					std::string text(i < 7 ? 540000 : 1100000, 'x');
					client.callAsync(
						"/o", IFACE_ACCESSIBLE, "Get", g_variant_new("(s)", text.c_str()), [&](Reply result) {
							++done;
							if (result.isConnectionLost()) ++lost;
						});
				}
				CHECK(done == 0);
				while (done < 8)
					context.iterate();
				CHECK(client.lost() && lost == 8);
			} else
				for (size_t i = 0; i < 3; ++i) {
					client.callAsync("/o", IFACE_ACCESSIBLE, "GetRole", nullptr, [&](Reply result) {
						++done;
						if (result.isConnectionLost()) ++lost;
					});
					CHECK(done == i);
					while (done == i)
						context.iterate();
					CHECK(client.lost() && lost == i + 1);
				}
		}
		pending.get();
	}
}
void security() {
	using namespace discovery;
	CHECK(unixAddress("unix:path=/run/user/1000/at-spi/bus_0").name == "/run/user/1000/at-spi/bus_0");
	CHECK(unixAddress("unix:path=/tmp/dbus-x%2cy,guid=0123456789abcdef0123456789abcdef").name ==
		  "/tmp/dbus-x,y");
	CHECK(unixAddress("unix:abstract=/tmp/dbus-ABC").abstract);
	for (auto bad :
		{"tcp:host=127.0.0.1,port=4000", "nonce-tcp:host=127.0.0.1,port=4000,noncefile=/etc/passwd",
			"unix:dir=/tmp", "unix:tmpdir=/tmp", "unix:runtime=yes", "unixexec:path=/bin/sh",
			"autolaunch:", "", "nonsense", "unix:path=/tmp/a;unix:path=/tmp/b", "unix:path=/tmp/x%00y",
			"unix:abstract=x,path=/x", "unix:path=/x,guid=short", "unix:path=%zz"}) {
		fails(FailureKind::Refused, [&] { connectBus(bad, {}); });
		fails(FailureKind::Refused, [&] { connectP2p(bad, self(), {}); });
	}
	for (auto other : {Peer{self().pid + 1, self().uid}, Peer{self().pid, self().uid + 1}}) {
		Listener listener;
		fails(FailureKind::Refused, [&] { connectP2p(listener.address(), other, {}); });
		auto incoming = listener.accept();
		char byte;
		auto socket = g_socket_connection_get_socket(incoming.get());
		g_socket_set_timeout(socket, 1);
		CHECK(g_socket_receive(socket, &byte, 1, nullptr, nullptr) == 0);
	}
	for (bool bus : {false, true}) {
		Listener listener;
		auto start = std::chrono::steady_clock::now();
		fails(FailureKind::Timeout, [&] {
			if (bus)
				connectBus(listener.address(), {30s, 200ms});
			else
				connectP2p(listener.address(), self(), {30s, 200ms});
		});
		CHECK(std::chrono::steady_clock::now() - start < 3s);
	}
	Listener listener;
	Cancellation cancel;
	auto start = std::chrono::steady_clock::now();
	std::jthread stop([&] {
		std::this_thread::sleep_for(50ms);
		cancel.cancel();
	});
	fails(FailureKind::Cancelled, [&] { connectP2p(listener.address(), self(), {30s, 30s}, cancel.token); });
	CHECK(std::chrono::steady_clock::now() - start < 2s);
}

// A server can complete authentication but never answer Hello. The
// discovery deadline covers this wait as well as the initial socket.
void silentBus() {
	Listener listener;
	auto server = std::async(std::launch::async, [&] {
		auto stream = listener.accept();
		auto flags = static_cast<GDBusConnectionFlags>(
			G_DBUS_CONNECTION_FLAGS_AUTHENTICATION_SERVER | G_DBUS_CONNECTION_FLAGS_DELAY_MESSAGE_PROCESSING);
		std::unique_ptr<char, decltype(&g_free)> guid(g_dbus_generate_guid(), g_free);
		auto* raw = g_dbus_connection_new_sync(
			G_IO_STREAM(stream.get()), guid.get(), flags, nullptr, nullptr, nullptr);
		CHECK(raw);
		return Connection(raw, g_object_unref);
	});
	auto start = std::chrono::steady_clock::now();
	fails(FailureKind::Timeout, [&] { discovery::connectBus(listener.address(), {30s, 300ms}); });
	CHECK(std::chrono::steady_clock::now() - start < 3s);
	CHECK(server.get());
}

void pipeline() {
	Fake successful([held = std::vector<std::shared_ptr<GDBusMessage>>{}](auto* conn, auto* call) mutable {
		const char* name;
		g_variant_get(g_dbus_message_get_body(call), "(&s)", &name);
		CHECK(std::string_view(name) == ":1.42");
		held.emplace_back(G_DBUS_MESSAGE(g_object_ref(call)), g_object_unref);
		if (held.size() == 2) {
			for (const auto& message : held) {
				std::string_view member = g_dbus_message_get_member(message.get());
				uint32_t n = member == "GetConnectionUnixProcessID" ? 4242 : 1000;
				respond(conn, message.get(), g_variant_new("(u)", n));
			}
			held.clear();
		}
	});
	CHECK(app::owner(successful.connection, ":1.42") == discovery::Peer{4242, 1000});
	Fake failed(
		[](auto* conn, auto* call) {
			if (std::string_view(g_dbus_message_get_member(call)) == "GetConnectionUnixProcessID")
				reject(conn, call, "org.freedesktop.DBus.Error.NameHasNoOwner");
		},
		5s);
	g_object_set_data(G_OBJECT(failed.connection.get()), TIMEOUT_KEY, GINT_TO_POINTER(5000));
	auto start = std::chrono::steady_clock::now();
	fails(FailureKind::ErrorReply, [&] { app::owner(failed.connection, ":1.43"); });
	CHECK(std::chrono::steady_clock::now() - start < 1s);
}

void methodCalls() {
	Fake f(
		[](auto* conn, auto* call) {
			std::string_view method = g_dbus_message_get_member(call);
			if (method == "GetRole")
				respond(conn, call, g_variant_new("(u)", 95u));
			else if (method == "Removed")
				reject(conn, call, "org.freedesktop.DBus.Error.UnknownObject");
			else if (method == "Missing")
				reject(conn, call, "org.freedesktop.DBus.Error.UnknownMethod");
			else if (method == "Failed")
				reject(conn, call, "org.example.Custom");
		},
		200ms);
	f.client.measureReplyBytes();
	auto call = [&](auto name) { return f.client.call(ROOT_PATH, IFACE_ACCESSIBLE, name); };
	CHECK(decode::role(call("GetRole").body.get()) == ROLE_DOCUMENT_WEB);
	CHECK(f.client.counters().replyBytes > 16);
	CHECK(call("Removed").isGone());
	auto missing = call("Missing");
	CHECK(missing.isUnknownMethod() && !missing.isGone());
	CHECK(!missing.failure.worthRetrying());
	CHECK(call("GetState").isTimeout());
	CHECK(f.client.counters().calls == 4 && f.client.counters().timeouts == 1 &&
		  f.client.counters().errors == 3);
	CHECK(!f.client.lost());
	try {
		f.client.request("/o", IFACE_ACCESSIBLE, "Failed");
		CHECK(false);
	} catch (const Error& e) {
		CHECK(std::string(e.what()) ==
			  "org.a11y.atspi.Accessible.Failed on /o of :1.7: org.example.Custom: detail");
	}
	Context context;
	Cancellation cancel;
	int pending = 0;
	auto async = [&](const char* path, FailureKind kind) {
		++pending;
		f.client.callAsync(
			path, IFACE_ACCESSIBLE, "GetState", nullptr,
			[&, kind](Reply reply) {
				if (reply.failure.kind != kind) std::abort();
				--pending;
			},
			cancel.token, 20s);
	};
	async("invalid", FailureKind::NotMade);
	async("/o", FailureKind::Cancelled);
	cancel.cancel();
	CHECK(pending == 2);
	while (pending)
		context.iterate();
	CHECK(!f.client.lost());
	CHECK(g_dbus_connection_close_sync(f.server.get(), nullptr, nullptr));
	auto start = std::chrono::steady_clock::now();
	CHECK(f.client.call("/o", IFACE_ACCESSIBLE, "GetState", nullptr, nullptr, 10s).isConnectionLost());
	CHECK(f.client.lost() && std::chrono::steady_clock::now() - start < 2s);
}

} // namespace

Fake::Fake(Server serve, Milliseconds limit)
	: connection(makePeer(std::move(serve), server)), client(Client::p2p(connection, APP, limit)) {}
void respond(GDBusConnection* conn, GDBusMessage* call, GVariant* body) {
	auto response = own(g_dbus_message_new_method_reply(call));
	if (body) g_dbus_message_set_body(response.get(), body);
	g_dbus_connection_send_message(conn, response.get(), G_DBUS_SEND_MESSAGE_FLAGS_NONE, nullptr, nullptr);
}
void reject(GDBusConnection* conn, GDBusMessage* call, const char* name) {
	auto response = own(g_dbus_message_new_method_error_literal(call, name, "detail"));
	g_dbus_connection_send_message(conn, response.get(), G_DBUS_SEND_MESSAGE_FLAGS_NONE, nullptr, nullptr);
}

void checkTransport() {
	engineCredentials();
	engineRequests();
	engineCancellation();
	engineFraming();
	security();
	silentBus();
	pipeline();
	methodCalls();
	Listener x("/tmp/.X11-unix/X42");
	fails(FailureKind::Timeout, [] { x11::rootProperty(":42", 200ms, nullptr); });
	fails(FailureKind::Refused, [] { x11::rootProperty("elsewhere:0", 200ms, nullptr); });
	auto address = discovery::findBusAddress({3s, 3s});
	if (!std::getenv("WAYLAND_DISPLAY")) {
		CHECK(address.source == discovery::Source::X11RootProperty);
		CHECK(address.refused.empty());
		auto session = discovery::connectBus(std::getenv("DBUS_SESSION_BUS_ADDRESS"), {3s, 3s});
		auto info = Client::bus(session, "org.a11y.Bus");
		CHECK(decode::string(info.request("/org/a11y/bus", "org.a11y.Bus", "GetAddress").get()) ==
			  address.address);
	}
	auto conn = discovery::connectBus(address.address, {3s, 3s});
	CHECK(app::owner(conn, g_dbus_connection_get_unique_name(conn.get())) == self());
}
} // namespace checks
