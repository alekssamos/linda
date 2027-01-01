#include "engine.hpp"
#include "vbuf.h"

#include <cassert>
#include <thread>
#include <gio/gunixsocketaddress.h>

namespace vbuf {
namespace {
constexpr char DOC[] = "/doc/1";
constexpr char CHILD[] = "/doc/named_child";
constexpr char TEXT[] = "Paragraph content";
constexpr char OLD[] = "/doc/removed";
constexpr char SIBLING[] = "/doc/2";

void until(auto predicate) {
	auto before = Clock::now();
	while (!predicate()) {
		assert(elapsed(before) < 5);
		std::this_thread::sleep_for(2ms);
	}
}

struct Result {
	int32_t status;
	Words stream;
	Json info;
	Result(int32_t status, uint16_t* p, size_t length, char* s) : status(status) {
		if (p) stream.assign(p, p + length);
		if (s) info = Json::parse(s);
		bre_vbuf_free_stream(p, length);
		bre_vbuf_free_str(s);
	}
};
Result next(unsigned timeout = 2000) {
	uint16_t* p;
	size_t length;
	char* s;
	auto status = bre_vbuf_next(timeout, &p, &length, &s);
	return Result(status, p, length, s);
}

struct Fake {
	string bus, address, toolkit;
	std::atomic<int> stalled{}, matches{}, calls{}, peers{}, peerCalls{}, activations{}, registrations{};
	std::atomic<bool> hang{}, hangChild{}, failOnce{}, swapped{}, closePeer{}, failRegistration{};
	std::atomic<int> delayed{}, childTimeouts{};
	std::atomic<bool> holdParent{}, gone{}, defunct{}, empty{};
	std::promise<Message> parentCall;
	std::atomic<bool> checkRetryOrder{};
	std::atomic<int> rootRoles{};
	std::promise<Message> childList, childProbe;
	std::atomic<bool> checkBulk{};
	std::atomic<int> probes{}, heldSmall{}, heldHeavy{};
	vector<Message> pendingRegistration;
	Message held;
	std::atomic<bool> verifyPipeline{};
	bool holdUrl = false;

	void answer(GDBusConnection* conn, GDBusMessage* call, GVariant* body) {
		Message r(body ? g_dbus_message_new_method_reply(call)
					   : g_dbus_message_new_method_error_literal(
							 call, "org.freedesktop.DBus.Error.UnknownMethod", "not implemented"),
			g_object_unref);
		if (body) g_dbus_message_set_body(r.get(), body);
		g_dbus_connection_send_message(conn, r.get(), G_DBUS_SEND_MESSAGE_FLAGS_NONE, nullptr, nullptr);
	}
	GVariant* children() const {
		GVariantBuilder b;
		g_variant_builder_init(&b, G_VARIANT_TYPE("a(so)"));
		if (checkBulk) {
			for (int i = 0; i < 256; ++i) {
				auto path = "/child/" + std::to_string(i);
				g_variant_builder_add(&b, "(so)", bus.c_str(), path.c_str());
			}
		} else {
			g_variant_builder_add(&b, "(so)", bus.c_str(), swapped ? OLD : CHILD);
		}
		return g_variant_new("(a(so))", &b);
	}
	GVariant* document() {
		GVariantBuilder b;
		g_variant_builder_init(&b, G_VARIANT_TYPE("a{ss}"));
		g_variant_builder_add(&b, "{ss}", "URI", "https://example.test/a");
		return g_variant_new("(a{ss})", &b);
	}
	void handle(GDBusConnection* conn, GDBusMessage* call) {
		string_view member = g_dbus_message_get_member(call);
		string_view path = g_dbus_message_get_path(call);
		string_view iface = g_dbus_message_get_interface(call);
		bool peer = !g_dbus_connection_get_unique_name(conn);
		if (peer && ++peerCalls >= 6 && closePeer) {
			g_dbus_connection_close(conn, nullptr, nullptr, nullptr);
			return;
		}
		bool root = path == DOC || path == SIBLING;
		++calls;
		if (gone && path == DOC) {
			Message r(g_dbus_message_new_method_error_literal(
						  call, "org.freedesktop.DBus.Error.UnknownObject", "no such object"),
				g_object_unref);
			g_dbus_connection_send_message(conn, r.get(), G_DBUS_SEND_MESSAGE_FLAGS_NONE, nullptr, nullptr);
			return;
		}
		if (checkBulk && path.starts_with("/child/")) {
			// Refuse three probes so the walk asks for individual properties.
			// Hold everything else to measure both limits without racing replies.
			if (member != "GetMatches")
				++heldSmall;
			else if (++probes <= 3)
				answer(conn, call, nullptr);
			else
				++heldHeavy;
			return;
		}
		if (checkRetryOrder) {
			if (root && member == "GetRole" && ++rootRoles == 1) return;
			if (root && member == "GetChildren") {
				childList.set_value(Message(static_cast<GDBusMessage*>(g_object_ref(call)), g_object_unref));
				return;
			}
			if (!root && member == "GetMatches") {
				childProbe.set_value(Message(static_cast<GDBusMessage*>(g_object_ref(call)), g_object_unref));
				return;
			}
		}
		if (member == "RegisterEvent") {
			++registrations;
			// All event classes must be registered in one round trip.
			pendingRegistration.emplace_back(static_cast<GDBusMessage*>(g_object_ref(call)), g_object_unref);
			if (pendingRegistration.size() == 5) {
				for (auto& pending : pendingRegistration)
					answer(conn, pending.get(), failRegistration ? nullptr : g_variant_new("()"));
				pendingRegistration.clear();
			}
			return;
		}
		if ((hang && path == DOC && oneOf(member, "GetChildren", "GetRole", "GetState", "GetInterfaces")) ||
			(hangChild && path == CHILD &&
				oneOf(member, "GetRole", "GetState", "GetInterfaces", "GetChildren"))) {
			++stalled;
			return;
		}
		GVariant* response = nullptr;
		if (member == "GetApplicationBusAddress") {
			++activations;
			response = g_variant_new("(s)", address.c_str());
		} else if (member == "GetRole")
			response = g_variant_new("(u)", root ? 95u : 73u);
		else if (member == "GetState") {
			uint32_t bits[]{(1u << 30) | (1u << 8) | (1u << 24), 0};
			// A closed Firefox page still answers, with STATE_DEFUNCT on its root.
			if (defunct && path == DOC) bits[0] |= 1u << mirror::STATE_DEFUNCT;
			response = g_variant_new("(@au)", g_variant_new_fixed_array(G_VARIANT_TYPE_UINT32, bits, 2, 4));
		} else if (member == "GetChildren") {
			if ((root && failOnce.exchange(false)) || (!root && childTimeouts > 0 && childTimeouts-- > 0)) {
				++delayed;
				return;
			}
			response = root && !empty
				? children()
				: g_variant_new("(@a(so))", g_variant_new_array(G_VARIANT_TYPE("(so)"), nullptr, 0));
		} else if (member == "GetInterfaces") {
			const char* interfaces[] = {
				mirror::IFACE_ACCESSIBLE, root ? "org.a11y.atspi.Document" : mirror::IFACE_TEXT, nullptr};
			response = g_variant_new("(^as)", interfaces);
		} else if (member == "GetAttributes" && iface == mirror::IFACE_ACCESSIBLE) {
			GVariantBuilder attrs;
			g_variant_builder_init(&attrs, G_VARIANT_TYPE("a{ss}"));
			g_variant_builder_add(&attrs, "{ss}", "tag", "p");
			response = g_variant_new("(a{ss})", &attrs);
		} else if (member == "GetAttributes") {
			if (verifyPipeline) {
				held = Message(static_cast<GDBusMessage*>(g_object_ref(call)), g_object_unref);
				holdUrl = true;
				return;
			}
			response = document();
		} else if (member == "GetText")
			response = g_variant_new("(s)", path == OLD ? "Replacement" : TEXT);
		else if (member == "Get") {
			const char *type, *key;
			g_variant_get(g_dbus_message_get_body(call), "(&s&s)", &type, &key);
			string_view k(key);
			if (k == "Name")
				response = g_variant_new(
					"(v)", g_variant_new_string(path == mirror::ROOT_PATH ? "Fake application" : ""));
			else if (k == "Description" || k == "Locale")
				response = g_variant_new("(v)", g_variant_new_string(""));
			else if (k == "ToolkitName")
				response = g_variant_new("(v)", g_variant_new_string(toolkit.c_str()));
			else if (k == "Parent") {
				if (path == SIBLING && holdParent.exchange(false)) {
					parentCall.set_value(
						Message(static_cast<GDBusMessage*>(g_object_ref(call)), g_object_unref));
					return;
				}
				if (verifyPipeline) {
					if (holdUrl) {
						answer(conn, held.get(), document());
						held.reset();
						holdUrl = false;
					}
				}
				response = g_variant_new("(v)", g_variant_new("(so)", bus.c_str(), root ? "/frame" : DOC));
			}
		} else if (member == "GetMatches" && root) {
			++matches;
			response = children();
		}
		answer(conn, call, response);
	}
	Result render(const char* root = DOC, uint32_t flags = 2) const {
		uint16_t* p;
		size_t length;
		char* s;
		auto status = bre_vbuf_render(bus.c_str(), root, 7, flags, &p, &length, &s);
		return Result(status, p, length, s);
	}
};

void watch(const Connection& conn, const Ptr<Fake>& fake) {
	g_dbus_connection_add_filter(
		conn.get(),
		[](GDBusConnection* c, GDBusMessage* msg, gboolean incoming, gpointer data) -> GDBusMessage* {
			if (!incoming || g_dbus_message_get_message_type(msg) != G_DBUS_MESSAGE_TYPE_METHOD_CALL)
				return msg;
			(*static_cast<Ptr<Fake>*>(data))->handle(c, msg);
			g_object_unref(msg);
			return nullptr;
		},
		new Ptr<Fake>(fake), [](gpointer data) { delete static_cast<Ptr<Fake>*>(data); });
}

struct Application {
	Ptr<Fake> fake = std::make_shared<Fake>();
	Connection conn;
	explicit Application(const string& address, string server = {}, string toolkit = {}) {
		conn = mirror::discovery::connectBus(address, {2s, 2s});
		fake->bus = g_dbus_connection_get_unique_name(conn.get());
		fake->address = std::move(server);
		fake->toolkit = std::move(toolkit);
		watch(conn, fake);
	}
	void emit(const char* path, const char* iface, const char* member, const char* minor, int detail,
		const char* child = CHILD) const {
		auto* body = g_variant_new("(siiv(so))", minor, detail, 0,
			g_variant_new("(so)", fake->bus.c_str(), child), fake->bus.c_str(), mirror::ROOT_PATH);
		assert(g_dbus_connection_emit_signal(conn.get(), nullptr, path, iface, member, body, nullptr));
	}
	void close() { assert(g_dbus_connection_close_sync(conn.get(), nullptr, nullptr)); }
	void unwatch() const { bre_vbuf_unwatch(fake->bus.c_str(), DOC); }
};

void testFallback(const string& address) {
	Application a(address, "unix:path=/nonexistent/linda-missing-socket");
	a.fake->verifyPipeline = true;
	auto first = a.fake->render();
	assert(first.status == 1 && first.stream.find(u"Paragraph content") != Words::npos);
	assert(first.info["transport"] == "bus" && first.info["peerToPeerFailed"] == true);
	assert(first.info["appName"] == "Fake application" && first.info["docURL"] == "https://example.test/a");
	assert(first.info["walkTimeouts"] == 0 && !first.info.contains("primeCalls"));
	auto id = bre_vbuf_named_id(CHILD);
	auto second = a.fake->render();
	assert(second.status == 1 && !second.info.contains("transport") && second.info["connectSeconds"] == 0.0);
	assert(bre_vbuf_named_id(CHILD) == id);
	a.unwatch();
	auto third = a.fake->render();
	assert(third.status == 1 && !third.info.contains("transport"));
	assert(a.fake->activations == 1);
	a.unwatch();
	bre_vbuf_shutdown();
}

void testCancellation(const string& address) {
	Application app(address);
	app.fake->hang = true;
	auto slow = std::async(std::launch::async, [&] { return app.fake->render(); });
	until([&] { return app.fake->stalled >= 4; });
	auto other = app.fake->render(SIBLING);
	assert(other.status == 1);
	app.unwatch();
	assert(slow.wait_for(500ms) == std::future_status::ready);
	auto failed = slow.get();
	assert(failed.status == 0 && failed.info["error"] == "unwatched");
	auto second = std::async(std::launch::async, [&] { return app.fake->render(); });
	until([&] { return app.fake->stalled >= 8; });
	app.fake->hang = false;
	auto live = app.fake->render();
	assert(live.status == 1 && second.get().info["error"] == "unwatched");
	app.fake->hang = true;
	bre_vbuf_resync(app.fake->bus.c_str(), DOC);
	until([&] { return app.fake->stalled >= 12; });
	app.unwatch();
	assert(next(100).status == 0);
	auto start = Clock::now();
	bre_vbuf_shutdown();
	assert(elapsed(start) < 1);
}

void testDocumentGoneBeforeRender(const string& address) {
	Application app(address);
	app.fake->gone = true;
	auto closed = app.fake->render();
	assert(closed.status == 0 && closed.info["error"] == "gone");
	app.fake->gone = false;
	// A root that still answers with STATE_DEFUNCT is gone too, while a
	// live root with no children is an empty page, not a closed one.
	app.fake->defunct = true;
	auto defunct = app.fake->render();
	assert(defunct.status == 0 && defunct.info["error"] == "gone");
	app.fake->defunct = false;
	app.fake->empty = true;
	assert(app.fake->render().status == 1);
	app.fake->empty = false;
	assert(app.fake->render().status == 1);
	bre_vbuf_shutdown();
}

void testUpdates(const string& address) {
	Application app(address, {}, "Gecko");
	auto first = app.fake->render();
	assert(first.status == 1 && first.info["primeCalls"] == 1);
	auto id = bre_vbuf_named_id(CHILD);
	app.fake->swapped = true;
	app.emit(DOC, "org.a11y.atspi.Event.Object", "ChildrenChanged", "remove", -1);
	auto changed = next();
	assert(changed.status == 1 && changed.stream.starts_with(u"S7,1;"));
	assert(changed.stream.find(u"Replacement") != Words::npos && !bre_vbuf_named_path(id));
	app.emit(DOC, "org.a11y.atspi.Event.Document", "LoadComplete", "", 0);
	auto load = next();
	assert(load.info["events"][0] == "loadComplete");
	bre_vbuf_resync(app.fake->bus.c_str(), DOC);
	assert(next().info["events"][0] == "resync");
	app.emit(DOC, "org.a11y.atspi.Event.Document", "Reload", "", 0);
	assert(next().info["events"][0] == "reload");
	app.close();
	assert(next().info["events"][0] == "gone");
	bre_vbuf_shutdown();
}

void testReconcile(const string& address) {
	Application app(address, {}, "Chromium");
	assert(app.fake->render().status == 1);
	app.fake->swapped = true;
	bre_vbuf_reconcile(app.fake->bus.c_str(), DOC);
	auto changed = next();
	assert(app.fake->matches && changed.stream.find(u"Replacement") != Words::npos);
	assert(next(600).status == 0);
	bre_vbuf_shutdown();
}

void testPeer(const string& address, bool disconnect) {
	string name = "linda-vbuf-test-" + std::to_string(getpid());
	auto* socket =
		g_unix_socket_address_new_with_type(name.c_str(), name.size(), G_UNIX_SOCKET_ADDRESS_ABSTRACT);
	Ptr<GSocketListener> listener(g_socket_listener_new(), g_object_unref);
	assert(g_socket_listener_add_address(
		listener.get(), socket, G_SOCKET_TYPE_STREAM, G_SOCKET_PROTOCOL_DEFAULT, nullptr, nullptr, nullptr));
	g_object_unref(socket);
	Application app(address, "unix:abstract=" + name);
	app.fake->closePeer = disconnect;
	auto connected = std::async(std::launch::async, [&] {
		Ptr<GSocketConnection> stream(
			g_socket_listener_accept(listener.get(), nullptr, nullptr, nullptr), g_object_unref);
		assert(stream);
		auto* guid = g_dbus_generate_guid();
		auto flags = GDBusConnectionFlags(
			G_DBUS_CONNECTION_FLAGS_AUTHENTICATION_SERVER | G_DBUS_CONNECTION_FLAGS_DELAY_MESSAGE_PROCESSING);
		Connection server(
			g_dbus_connection_new_sync(G_IO_STREAM(stream.get()), guid, flags, nullptr, nullptr, nullptr),
			g_object_unref);
		g_free(guid);
		assert(server);
		++app.fake->peers;
		watch(server, app.fake);
		g_dbus_connection_start_message_processing(server.get());
		return server;
	});
	auto first = app.fake->render();
	auto peer = connected.get();
	assert(first.status == 1 && first.stream.find(u"Paragraph content") != Words::npos);
	assert(app.fake->peerCalls >= 6 && app.fake->peers == 1);
	if (disconnect) {
		assert(first.info["transport"] == "bus" && first.info["peerToPeerFailed"] == true);
		assert(first.info["transportWhy"].get<string>().find("lost during a render") != string::npos);
	} else {
		assert(first.info["transport"] == "peer-to-peer");
		assert(!first.info.contains("peerToPeerFailed"));
		app.fake->checkBulk = true;
		auto large = std::async(std::launch::async, [&] { return app.fake->render(SIBLING); });
		until([&] { return app.fake->heldSmall + app.fake->heldHeavy >= 8; });
		assert(app.fake->heldSmall == 7 && app.fake->heldHeavy == 1);
		bre_vbuf_unwatch(app.fake->bus.c_str(), SIBLING);
		assert(large.get().info["error"] == "unwatched");
		app.fake->checkBulk = false;
		app.fake->closePeer = true;
		bre_vbuf_resync(app.fake->bus.c_str(), DOC);
		auto replaced = next();
		assert(replaced.status == 1 && replaced.info["events"][0] == "resync");
		assert(replaced.info["peerToPeerFailed"] == true && replaced.info["transport"] == "bus");
	}
	auto second = app.fake->render();
	assert(second.status == 1 && !second.info.contains("transport"));
	bre_vbuf_shutdown();
}

void testTimeoutsAndProgress(const string& address) {
	// A refused private socket selects the dedicated bus connection with
	// the same 1s per-call deadline as a successful peer connection.
	Application app(address, "unix:abstract=linda-no-such-peer");
	app.fake->failOnce = true;
	auto retry = app.fake->render();
	assert(retry.status == 1 && retry.info["walkTimeouts"] == 1 && retry.info["walkErrors"] == 1);
	assert(retry.stream.find(u"Paragraph content") != Words::npos && app.fake->delayed == 1);
	app.fake->childTimeouts = 2;
	auto never = app.fake->render();
	assert(never.status == 1 && never.info["walkTimeouts"] == 2 && app.fake->delayed == 3);
	app.fake->childTimeouts = 1;
	auto part = app.fake->render(DOC, 1);
	assert(part.status == 1 && part.info["complete"] == false);
	auto done = next();
	assert(done.info["events"][0] == "complete" && done.info["complete"] == true);
	assert(done.stream.starts_with(u"S7,1;") && done.stream.find(u"Paragraph content") != Words::npos);
	app.fake->hangChild = true;
	auto abort = app.fake->render(DOC, 1);
	assert(abort.status == 1 && abort.info["complete"] == false);
	app.emit(DOC, "org.a11y.atspi.Event.Object", "TextChanged", "insert", 0);
	app.unwatch();
	assert(next(200).status == 0);
	bre_vbuf_shutdown();
}

void testFifo(const string& address) {
	Application app(address);
	auto inbox = std::make_shared<Inbox>();
	auto out = std::make_shared<Output>();
	auto enqueue = [&](bool cancelled = false) {
		Request request(Operation::Render, app.fake->bus, DOC);
		request.cancel = cancellation();
		if (cancelled) g_cancellable_cancel(request.cancel.get());
		request.reply = std::make_shared<std::promise<Batch>>();
		auto reply = request.reply->get_future();
		assert(inbox->send(std::move(request)));
		return reply;
	};
	auto unwatch = enqueue();
	assert(inbox->send({Operation::Unwatch, app.fake->bus, DOC}));
	auto superseded = enqueue();
	auto current = enqueue();
	auto cancelled = enqueue(true);
	std::thread worker([&] { Engine(inbox, out, 0).run(); });
	assert(Json::parse(unwatch.get().info)["error"] == "unwatched");
	assert(Json::parse(superseded.get().info)["error"] == "unwatched");
	assert(Json::parse(cancelled.get().info)["error"] == "render timed out");
	assert(current.get().stream && app.fake->activations == 1);
	inbox->stopping = true;
	g_main_context_wakeup(inbox->context.get());
	worker.join();
}

void testRetryOrder(const string& address) {
	Application app(address, "unix:abstract=linda-no-such-peer");
	app.fake->checkRetryOrder = true;
	auto list = app.fake->childList.get_future();
	auto probe = app.fake->childProbe.get_future();
	auto render = std::async(std::launch::async, [&] { return app.fake->render(); });
	until([&] { return app.fake->rootRoles == 1; });
	assert(list.wait_for(1s) == std::future_status::ready);
	// Stagger two requests with 1 s deadlines. The first GetRole times out
	// while the child's heavy collection probe is the only pending call.
	std::this_thread::sleep_for(500ms);
	app.fake->answer(app.conn.get(), list.get().get(), app.fake->children());
	assert(probe.wait_for(1s) == std::future_status::ready);
	std::this_thread::sleep_for(650ms);
	assert(app.fake->rootRoles == 1);
	app.fake->answer(app.conn.get(), probe.get().get(), nullptr);
	auto result = render.get();
	assert(result.status == 1 && result.info["walkTimeouts"] == 1 && app.fake->rootRoles == 2);
	bre_vbuf_shutdown();
}

void testSubscriptionFailure(const string& address, Fake& registry) {
	Application app(address);
	registry.failRegistration = true;
	auto result = app.fake->render();
	assert(result.status == 0 && result.info["error"].get<string>().find("registering") != string::npos);
	assert(app.fake->calls == 0);
	registry.failRegistration = false;
	assert(app.fake->render().status == 1);
	bre_vbuf_shutdown();
}

void testUpdateCancellationAndShutdown(const string& address) {
	Application app(address);
	assert(app.fake->render().status == 1);
	app.fake->hangChild = true;
	app.emit(CHILD, "org.a11y.atspi.Event.Object", "TextChanged", "insert", 0);
	until([&] { return app.fake->stalled >= 4; });
	app.unwatch();
	assert(next(100).status == 0);

	app.fake->hangChild = false;
	assert(app.fake->render().status == 1);
	app.fake->hang = true;
	bre_vbuf_resync(app.fake->bus.c_str(), DOC);
	until([&] { return app.fake->stalled >= 8; });
	app.fake->hang = false;
	assert(app.fake->render().status == 1);
	assert(next(100).status == 0);

	// A new document in the same frame retires the previous buffer.
	app.emit(SIBLING, "org.a11y.atspi.Event.Document", "LoadComplete", "", 0);
	auto loaded = next();
	assert(loaded.info["doc"] == SIBLING && loaded.info["events"][0] == "loadComplete");
	auto gone = next();
	assert(gone.info["doc"] == DOC && gone.info["events"][0] == "gone");

	app.fake->hang = true;
	auto pending = std::async(std::launch::async, [&] { return app.fake->render(); });
	until([&] { return app.fake->stalled >= 12; });
	auto start = Clock::now();
	bre_vbuf_shutdown();
	assert(pending.get().status == 0 && elapsed(start) < 1);
	assert(next(0).status == -1);
}

void testCoalescing(const string& address) {
	Application app(address);
	assert(app.fake->render().status == 1);
	app.fake->swapped = true;
	// Repeated signals for the same list should produce just one replacement.
	// Keep the burst short enough to fit in one 100 ms window under TSan.
	for (int i = 0; i < 24; ++i)
		app.emit(DOC, "org.a11y.atspi.Event.Object", "ChildrenChanged", "add", i, OLD);
	auto changed = next();
	assert(changed.status == 1 && changed.stream.find(u"Replacement") != Words::npos);
	assert(next(200).status == 0);
	bre_vbuf_shutdown();
}

void testStaleFrame(const string& address) {
	Application app(address);
	assert(app.fake->render().status == 1);
	app.fake->holdParent = true;
	auto pending = app.fake->parentCall.get_future();
	app.emit(SIBLING, "org.a11y.atspi.Event.Document", "LoadComplete", "", 0);
	assert(next().info["events"][0] == "loadComplete");
	assert(pending.wait_for(2s) == std::future_status::ready);
	app.unwatch();
	assert(app.fake->render().status == 1);
	// Complete the old lookup after the same frame has been watched again.
	app.fake->answer(app.conn.get(), pending.get().get(),
		g_variant_new("(v)", g_variant_new("(so)", app.fake->bus.c_str(), "/frame")));
	assert(next(150).status == 0);
	bre_vbuf_resync(app.fake->bus.c_str(), DOC);
	assert(next().info["events"][0] == "resync");
	bre_vbuf_shutdown();
}
} // namespace

} // namespace vbuf
int main() {
	using namespace vbuf;
	// Never attach test applications to the user's real accessibility bus.
	auto* testBus = g_test_dbus_new(G_TEST_DBUS_NONE);
	g_test_dbus_up(testBus);
	string address = g_test_dbus_get_bus_address(testBus);
	g_setenv("AT_SPI_BUS_ADDRESS", address.c_str(), TRUE);
	g_setenv("LINDA_VBUF_WALK", "subtrees", TRUE);
	Application registry(address);
	auto daemon = Client::bus(registry.conn, "org.freedesktop.DBus");
	auto reply = daemon.call("/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
		g_variant_new("(su)", mirror::REGISTRY_NAME, 0u));
	assert(reply);
	testFallback(address);
	testCancellation(address);
	testUpdates(address);
	testReconcile(address);
	assert(registry.fake->registrations == 20);
	testDocumentGoneBeforeRender(address);
	testPeer(address, true);
	testPeer(address, false);
	testTimeoutsAndProgress(address);
	testRetryOrder(address);
	testFifo(address);
	testSubscriptionFailure(address, *registry.fake);
	testUpdateCancellationAndShutdown(address);
	testCoalescing(address);
	testStaleFrame(address);
	registry.close();
	g_test_dbus_down(testBus);
	g_object_unref(testBus);
}
