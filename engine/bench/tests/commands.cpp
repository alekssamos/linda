#include "../bench.hpp"
#include "../../mirror/tests/check.hpp"

#include <cstdlib>
#include <fstream>
#include <sys/wait.h>

namespace {
using namespace bench;
using namespace checks;

// A deterministic two-object application on a bus private to the rig. The
// initial cache reply deliberately races an immediate property change.
struct Application {
	bool watching = false;
	bool changed = false;
	void handle(GDBusConnection* conn, GDBusMessage* call) {
		std::string_view member = g_dbus_message_get_member(call);
		bool root = std::string_view(g_dbus_message_get_path(call)) == ROOT_PATH;
		auto* bus = g_dbus_connection_get_unique_name(conn);
		auto name = root ? "Firefox fixture" : "Document";
		auto description = root || !changed ? "" : "Updated";
		auto send = [&](GVariant* body) { respond(conn, call, body); };
		if (member == "RegisterEvent") {
			watching = true;
			send(nullptr);
		} else if (member == "GetChildren") {
			auto destination = g_dbus_message_get_destination(call);
			if (destination && std::string_view(destination) == REGISTRY_NAME)
				send(g_variant_new_parsed("([(%s, %o)],)", bus, ROOT_PATH));
			else if (root)
				send(g_variant_new_parsed("([(%s, objectpath '/doc')],)", bus));
			else
				send(g_variant_new("(a(so))", nullptr));
		} else if (member == "Get") {
			const char *iface, *key;
			g_variant_get(g_dbus_message_get_body(call), "(&s&s)", &iface, &key);
			auto value = std::string_view(key) == "Name" ? name : description;
			send(g_variant_new("(v)", g_variant_new_string(value)));
		} else if (member == "GetRole")
			send(g_variant_new("(u)", root ? 75u : ROLE_DOCUMENT_WEB));
		else if (member == "GetState")
			send(g_variant_new("(au)", nullptr));
		else if (member == "GetInterfaces")
			send(g_variant_new("(as)", nullptr));
		else if (member == "GetApplicationBusAddress")
			send(g_variant_new("(s)", ""));
		else if (member == "GetAttributes")
			send(g_variant_new_parsed("({'tag':'fixture'},)"));
		else if (member == "GetItems") {
			send(g_variant_new_parsed(
				"([((%s,%o),(%s,%o),(%s,%o),0,1,@as [],'Firefox fixture',uint32 75,'',@au []),"
				"((%s,%o),(%s,%o),(%s,%o),0,0,@as [],'Document',uint32 95,%s,@au [])],)",
				bus, ROOT_PATH, bus, ROOT_PATH, bus, NULL_PATH, bus, "/doc", bus, ROOT_PATH, bus, ROOT_PATH,
				changed ? "Updated" : ""));
			if (watching && !changed) {
				changed = true;
				auto* event = g_variant_new_parsed("('accessible-description',0,0,<'Updated'>,@a{sv} {})");
				CHECK(g_dbus_connection_emit_signal(
					conn, nullptr, "/doc", "org.a11y.atspi.Event.Object", "PropertyChange", event, nullptr));
			}
		} else if (member == "GetTree") {
			CHECK(std::string_view(g_variant_get_type_string(g_dbus_message_get_body(call))) ==
				  "((aiia{ss}iaiiasib)as)");
			send(g_variant_new_parsed(
				"([((%s,%o),{'Name':<'Firefox fixture'>,'Description':<''>,"
				"'Attributes':<{'tag':'fixture'}>}),((%s,%o),{'Name':<'Document'>,'Description':<''>,"
				"'Parent':<(%s,%o)>,'Attributes':<{'tag':'fixture'}>})],)",
				bus, ROOT_PATH, bus, "/doc", bus, ROOT_PATH));
		} else
			reject(conn, call, "org.freedesktop.DBus.Error.UnknownMethod");
	}
	static GDBusMessage* receive(
		GDBusConnection* conn, GDBusMessage* call, gboolean incoming, gpointer data) noexcept {
		if (!incoming || g_dbus_message_get_message_type(call) != G_DBUS_MESSAGE_TYPE_METHOD_CALL)
			return call;
		try {
			static_cast<Application*>(data)->handle(conn, call);
		} catch (...) {
			std::abort();
		}
		g_object_unref(call);
		return nullptr;
	}
};
} // namespace

void checkCommands(std::string program) {
	CHECK(insideRig());
	auto* address = std::getenv("DBUS_SESSION_BUS_ADDRESS");
	CHECK(address);
	auto conn = discovery::connectBus(address, {2s, 2s});
	auto daemon = Client::bus(conn, "org.freedesktop.DBus");
	auto reply = daemon.request("/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
		g_variant_new("(su)", REGISTRY_NAME, 0u));
	CHECK(decode::role(reply.get()) == 1);
	g_dbus_connection_add_filter(conn.get(), Application::receive, new Application,
		[](gpointer data) { delete static_cast<Application*>(data); });
	auto run = [&](std::vector<std::string> arguments) {
		arguments.insert(
			arguments.end(), {"--title", "Document", "--timeout-s", "4", "--method-timeout-ms", "2000"});
		std::vector<char*> command{program.data()};
		for (auto& arg : arguments)
			command.push_back(arg.data());
		command.push_back(nullptr);
		auto** env = g_environ_setenv(g_get_environ(), "AT_SPI_BUS_ADDRESS", address, true);
		int status;
		char* output = nullptr;
		auto ok = g_spawn_sync(nullptr, command.data(), env, G_SPAWN_DEFAULT, nullptr, nullptr, &output,
			nullptr, &status, nullptr);
		g_strfreev(env);
		std::unique_ptr<char, decltype(&g_free)> stdoutText(output, g_free);
		CHECK(ok && WIFEXITED(status) && WEXITSTATUS(status) == 0);
		return std::string(output);
	};
	auto wait = Json::parse(run({"wait", "--mode", "warm"}));
	CHECK(wait.at("document") == "/doc" && wait.at("document_objects") == 1);
	run({"fetch", "--methods", "getitems,gettree,walk-16,getitems+attrs+text-16", "--page", "fixture",
		"--out", "/tmp/fetch.json"});
	auto fetched = Json::parse(std::ifstream("/tmp/fetch.json"));
	CHECK(fetched.at("application_objects") == 2 && fetched.at("document_objects") == 1);
	CHECK(fetched.at("schema") == "linda-bench/fetch/2");
	CHECK(fetched.at("order") == Json::array({"getitems+attrs+text-16 over bus", "walk-16 over bus",
									 "gettree over bus", "getitems over bus"}));
	CHECK(fetched.at("methods").size() == 5);
	for (const auto& m : fetched.at("methods"))
		CHECK(m.at("objects") == 2 && m.at("error").is_null());
	run({"mirror", "--watch-ms", "500", "--out", "/tmp/mirror.json"});
	auto tracked = Json::parse(std::ifstream("/tmp/mirror.json"));
	CHECK(tracked.at("schema") == "linda-bench/mirror/2");
	CHECK(tracked.at("maintenance").at("rules").at("descriptions_applied") == 1);
	CHECK(tracked.at("mirror_differences_unexplained") == 0);
}
