#include "engine.hpp"

namespace vbuf {
namespace discovery = mirror::discovery;
namespace decode = mirror::decode;
using mirror::IFACE_ACCESSIBLE;
using mirror::IFACE_APPLICATION;
using mirror::IFACE_PROPERTIES;
using mirror::ROOT_PATH;
namespace {
constexpr discovery::Timeouts BUS_TIMEOUTS{10s, 5s}, PEER_TIMEOUTS{1s, 5s};
constexpr char DBUS[] = "org.freedesktop.DBus";
constexpr char DBUS_PATH[] = "/org/freedesktop/DBus";
constexpr const char* EVENTS[] = {"object:children-changed", "object:text-changed", "object:property-change",
	"object:state-changed", "document:"};
} // namespace

void App::setNote(const string& why) {
	transport = client->transport;
	note = {{"transport", transport == Transport::Bus ? "bus" : "peer-to-peer"}, {"transportWhy", why},
		{"appName", name}};
	if (p2pFailed) note["peerToPeerFailed"] = true;
	noteEmitted = false;
}
void App::takeNote(Json& info) {
	if (!note.is_null()) {
		info.update(note);
		note = nullptr;
		noteEmitted = true;
	}
}

Strings matchRules(const string& name) {
	if (!g_dbus_is_name(name.c_str())) throw std::invalid_argument("subscribing: invalid bus name");
	Strings rules;
	string prefix = "type='signal',sender='" + name + "',interface='org.a11y.atspi.Event.";
	for (auto* member : {"ChildrenChanged", "TextChanged", "StateChanged"})
		rules.push_back(prefix + "Object',member='" + member + "'");
	for (auto* property :
		{"accessible-name", "accessible-description", "accessible-role", "accessible-value"})
		rules.push_back(prefix + "Object',member='PropertyChange',arg0='" + property + "'");
	rules.push_back(prefix + "Document'");
	rules.push_back("type='signal',sender='org.freedesktop.DBus',interface='org.freedesktop.DBus',"
					"member='NameOwnerChanged',arg0='" +
		name + "'");
	return rules;
}

void unsubscribe(const Connection& bus, const Strings& rules) {
	for (auto& rule : rules)
		g_dbus_connection_call(bus.get(), DBUS, DBUS_PATH, DBUS, "RemoveMatch",
			g_variant_new("(s)", rule.c_str()), nullptr, G_DBUS_CALL_FLAGS_NONE, 1000, nullptr, nullptr,
			nullptr);
}

namespace {
struct RuleGuard {
	Connection bus;
	Strings rules;
	~RuleGuard() { unsubscribe(bus, rules); }
};
} // namespace

void Engine::installBus(Connection conn, string addr) {
	if (bus) return;
	bus = std::move(conn);
	address = std::move(addr);
	// A filter on GDBus' I/O thread only enqueues signals. The bounded queue
	// avoids creating an idle source per event during a browser event storm.
	filter = g_dbus_connection_add_filter(
		bus.get(),
		[](GDBusConnection*, GDBusMessage* msg, gboolean incoming, gpointer data) -> GDBusMessage* {
			if (incoming && g_dbus_message_get_message_type(msg) == G_DBUS_MESSAGE_TYPE_SIGNAL) {
				try {
					(*static_cast<Ptr<Inbox>*>(data))->signal(msg);
				} catch (...) {
				}
			}
			return msg;
		},
		new Ptr<Inbox>(inbox), [](gpointer data) { delete static_cast<Ptr<Inbox>*>(data); });
}

Task<Ptr<Client>> Engine::busClient(const Doc& d) {
	Connection own;
	if (!address.empty()) {
		co_await Background([&] {
			try {
				own = discovery::connectBus(address, PEER_TIMEOUTS, d.cancel.get());
			} catch (const mirror::Error&) {
			}
		});
		check(d.cancel.get());
	}
	co_return std::make_shared<Client>(own ? own : bus, d.bus, Transport::Bus);
}

Task<bool> Engine::fallback(const Doc& d, App& app, const Ptr<Client>& lost, const string& why) {
	if (app.client != lost) co_return true;
	auto client = co_await busClient(d);
	if (app.client == lost) {
		app.p2pFailed = true;
		app.client = std::move(client);
		app.setNote(why);
	}
	co_return true;
}

namespace {
string property(const Reply& r) {
	if (r) {
		try {
			return decode::stringProperty(r.body.get());
		} catch (const mirror::Error&) {
		}
	}
	return {};
}

optional<string> activate(const Reply& r, Strings& refused) {
	if (r) {
		try {
			return decode::string(r.body.get());
		} catch (const mirror::Error& e) {
			refused.push_back(e.what());
		}
	} else {
		if (r.failure.worthRetrying()) throw std::runtime_error(r.failure.describe());
		refused.push_back(r.failure.describe());
	}
	return {};
}

// WebKit's application can have a nonstandard root and no private server.
// An explicit refusal permits bus access. A missing reply during activation
// means we have no reliable accessibility data and must fail the render.
Task<string> privateAddress(const Doc& d, const Client& client, const Reply& first, Json& info) {
	Strings refused;
	if (auto addr = activate(first, refused)) co_return *addr;
	auto reply = co_await ask(client, d.cancel.get(), d.root, IFACE_ACCESSIBLE, "GetApplication");
	if (reply) {
		optional<ObjRef> root;
		try {
			root = decode::objRef(reply.body.get());
		} catch (const mirror::Error&) {
		}
		if (root && root->bus == d.bus && root->path != ROOT_PATH) {
			info["appRoot"] = root->path;
			auto next = co_await ask(
				client, d.cancel.get(), root->path, IFACE_APPLICATION, "GetApplicationBusAddress");
			if (auto addr = activate(next, refused)) co_return *addr;
		}
	}
	info["overBus"] = refused;
	co_return string{};
}
} // namespace

Task<Ptr<App>> Engine::connect(const Doc& d, Json& info) {
	if (auto app = findApp(d.bus)) {
		info["connectSeconds"] = 0.0;
		co_return app;
	}
	auto t = Clock::now();
	auto* cancel = d.cancel.get();
	if (!bus) {
		Connection conn;
		string addr;
		co_await Background([&] {
			addr = discovery::findBusAddress(BUS_TIMEOUTS, cancel).address;
			conn = discovery::connectBus(addr, BUS_TIMEOUTS, cancel);
		});
		check(cancel);
		installBus(std::move(conn), std::move(addr));
	}
	// Subscribe before fetching, pipelining all matches and event registrations.
	RuleGuard guard{bus, matchRules(d.bus)};
	Client daemon = Client::bus(bus, DBUS);
	Client registry = Client::bus(bus, mirror::REGISTRY_NAME);
	Calls subscribe(cancel);
	for (auto& rule : guard.rules)
		subscribe.add(daemon, DBUS_PATH, DBUS, "AddMatch", g_variant_new("(s)", rule.c_str()));
	if (!registered) {
		for (auto* event : EVENTS)
			subscribe.add(registry, mirror::REGISTRY_PATH, mirror::REGISTRY_NAME, "RegisterEvent",
				g_variant_new("(s@as)", event, g_variant_new_strv(nullptr, 0)));
	}
	auto replies = co_await subscribe;
	string error;
	for (size_t i = 0; i < replies.size(); ++i) {
		if (replies[i]) continue;
		bool match = i < guard.rules.size();
		if (match && !replies[i].isTimeout()) guard.rules[i].clear();
		if (error.empty()) {
			error = match ? "subscribing: " : string("registering ") + EVENTS[i - guard.rules.size()] + ": ";
			error += replies[i].failure.describe();
		}
	}
	if (!error.empty()) {
		std::erase(guard.rules, string{});
		throw std::runtime_error(error);
	}
	registered = true;
	auto app = std::make_shared<App>();
	AppHint hint;
	if (auto* h = lookup(hints.hints, d.bus)) {
		hint = *h;
		static_cast<AppHint&>(*app) = hint;
	}
	if (hint.p2pFailed && hint.noteEmitted) {
		app->client = co_await busClient(d);
	} else {
		auto onBus = std::make_shared<Client>(bus, d.bus, Transport::Bus);
		Calls details(cancel);
		details.add(*onBus, ROOT_PATH, IFACE_APPLICATION, "GetApplicationBusAddress");
		details.add(
			*onBus, ROOT_PATH, IFACE_PROPERTIES, "Get", g_variant_new("(ss)", IFACE_ACCESSIBLE, "Name"));
		details.add(*onBus, ROOT_PATH, IFACE_PROPERTIES, "Get",
			g_variant_new("(ss)", IFACE_APPLICATION, "ToolkitName"));
		for (auto* member : {"GetConnectionUnixProcessID", "GetConnectionUnixUser"})
			details.add(daemon, DBUS_PATH, DBUS, member, g_variant_new("(s)", d.bus.c_str()));
		auto data = co_await details;
		auto addr = co_await privateAddress(d, *onBus, data[0], info);
		app->name = property(data[1]);
		app->toolkit = property(data[2]);
		app->p2pFailed = false;
		string why;
		if (addr.empty()) {
			app->client = onBus;
			why = "it offers no peer-to-peer server";
		} else {
			Ptr<Client> peer;
			string failure;
			co_await Background([&] {
				try {
					discovery::Peer owner{};
					for (size_t i = 3; i <= 4; ++i) {
						if (!data[i] || !g_variant_is_of_type(data[i].body.get(), G_VARIANT_TYPE("(u)"))) {
							failure = "could not verify bus owner";
							return;
						}
						g_variant_get(data[i].body.get(), "(u)", i == 3 ? &owner.pid : &owner.uid);
					}
					peer = std::make_shared<Client>(
						Client::enginePeer(d.bus, addr, owner, PEER_TIMEOUTS, cancel));
				} catch (const mirror::Error& e) {
					failure = e.what();
				}
			});
			check(cancel);
			if (peer) {
				app->client = std::move(peer);
				why = "its own server at " + addr + " answered";
			} else {
				app->client = co_await busClient(d);
				app->p2pFailed = true;
				why = "its peer-to-peer server at " + addr + " could not be used: " + failure;
			}
		}
		app->transport = app->client->transport;
		if (!hint.noteEmitted || hint.transport != app->transport || hint.p2pFailed != app->p2pFailed)
			app->setNote(why);
	}
	info["connectSeconds"] = elapsed(t);
	check(cancel);
	if (auto winner = findApp(d.bus)) co_return winner;
	app->rules.swap(guard.rules);
	apps.emplace(d.bus, app);
	co_return app;
}

} // namespace vbuf
