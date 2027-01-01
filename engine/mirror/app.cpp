#include "internal.hpp"

#include <thread>
#include <unordered_set>

namespace mirror::app {
using namespace detail;
using namespace std::chrono_literals;
namespace {
std::string lower(const std::string& value) {
	if (!g_utf8_validate(value.c_str(), -1, nullptr)) throw Error("invalid UTF-8 application name");
	std::unique_ptr<char, decltype(&g_free)> text(g_utf8_strdown(value.c_str(), -1), g_free);
	return text.get();
}
using Clock = std::chrono::steady_clock;
} // namespace

std::vector<decode::ObjRef> desktopApps(const Connection& bus) {
	return decodedRequest(
		Client::bus(bus, REGISTRY_NAME), ROOT_PATH, IFACE_ACCESSIBLE, "GetChildren", decode::children);
}
std::string propertyString(const Client& client, const std::string& path, const std::string& iface,
	const std::string& name, GCancellable* cancel) {
	return decodedRequest(client, path, IFACE_PROPERTIES, "Get", decode::stringProperty,
		g_variant_new("(ss)", iface.c_str(), name.c_str()), cancel);
}

std::string findApp(const Connection& bus, const std::string& want, Milliseconds timeout) {
	const auto end = Clock::now() + timeout;
	const auto needle = lower(want);
	for (;;) {
		std::vector<decode::ObjRef> apps;
		try {
			apps = desktopApps(bus);
		} catch (const Error&) {
		}
		for (const auto& app : apps) {
			try {
				auto name = propertyString(Client::bus(bus, app.bus), app.path, IFACE_ACCESSIBLE, "Name");
				if (lower(name).find(needle) != std::string::npos) return app.bus;
			} catch (const Error&) {
			}
		}
		if (Clock::now() >= end) throw Error("no application named like " + want, FailureKind::NotFound);
		std::this_thread::sleep_until(std::min(end, Clock::now() + 250ms));
	}
}
std::string activateAt(const Client& c, const std::string& root, GCancellable* cancel) {
	return decodedRequest(
		c, root, IFACE_APPLICATION, "GetApplicationBusAddress", decode::string, nullptr, cancel);
}
std::string activate(const Client& client, GCancellable* cancel) {
	return activateAt(client, ROOT_PATH, cancel);
}
decode::ObjRef applicationOf(const Client& c, const std::string& path, GCancellable* cancel) {
	return decodedRequest(c, path, IFACE_ACCESSIBLE, "GetApplication", decode::objRef, nullptr, cancel);
}

std::vector<decode::CacheItem> getItemsOnceActive(const Client& c, Milliseconds timeout) {
	const auto end = Clock::now() + timeout;
	for (;;) {
		try {
			return decodedRequest(c, CACHE_PATH, IFACE_CACHE, "GetItems", decode::items);
		} catch (const Error& e) {
			if (!e.failure.isUnknownMethod() || Clock::now() >= end) throw;
		}
		std::this_thread::sleep_for(100ms);
	}
}

discovery::Peer owner(const Connection& bus, const std::string& name, GCancellable* cancel) {
	if (!g_dbus_is_name(name.c_str()) || name.find('\0') != name.npos)
		throw Error("invalid bus name", FailureKind::Refused);
	constexpr char DBUS[] = "org.freedesktop.DBus";
	constexpr char DBUS_PATH[] = "/org/freedesktop/DBus";
	auto daemon = Client::bus(bus, DBUS);
	Context context;
	Cancellation group(cancel);
	discovery::Peer result{};
	std::exception_ptr failure;
	int pending = 0;
	auto ask = [&](const char* member, uint32_t& field) {
		daemon.callAsync(
			DBUS_PATH, DBUS, member, g_variant_new("(s)", name.c_str()),
			[&, member](Reply reply) {
				--pending;
				try {
					if (!reply) throw callError(daemon, DBUS_PATH, DBUS, member, reply.failure);
					field = decode::role(reply.body.get()); // One unsigned 32-bit integer.
				} catch (...) {
					if (!failure) failure = std::current_exception();
					group.cancel();
				}
			},
			group.token);
		++pending;
	};
	// Pipeline the two queries, cancel the other on first failure and
	// drain both callbacks before releasing any borrowed state.
	try {
		ask("GetConnectionUnixProcessID", result.pid);
		ask("GetConnectionUnixUser", result.uid);
	} catch (...) {
		failure = std::current_exception();
		group.cancel();
	}
	while (pending)
		context.iterate();
	if (failure) std::rethrow_exception(failure);
	return result;
}
void registerEvent(const Connection& bus, const std::string& event, GCancellable* cancel) {
	auto registry = Client::bus(bus, REGISTRY_NAME);
	registry.request(REGISTRY_PATH, REGISTRY_NAME, "RegisterEvent",
		g_variant_new("(s@as)", event.c_str(), g_variant_new_strv(nullptr, 0)), cancel);
}

std::optional<std::string> findDocument(const Client& c, const std::string& title) {
	std::vector<std::string> stack{ROOT_PATH};
	std::unordered_set<std::string> seen;
	while (!stack.empty()) {
		auto path = std::move(stack.back());
		stack.pop_back();
		if (!seen.insert(path).second) continue;
		if (seen.size() > 100000)
			throw Error("no matching document among the first 100000 objects", FailureKind::NotFound);
		auto role = c.call(path, IFACE_ACCESSIBLE, "GetRole");
		if (!role) continue;
		if (decode::role(role.body.get()) == ROLE_DOCUMENT_WEB) {
			std::string name;
			try {
				name = propertyString(c, path, IFACE_ACCESSIBLE, "Name");
			} catch (const Error&) {
			}
			if (name.find(title) != std::string::npos) return path;
			continue;
		}
		auto children = c.call(path, IFACE_ACCESSIBLE, "GetChildren");
		if (!children) continue;
		auto refs = decode::children(children.body.get());
		for (auto it = refs.rbegin(); it != refs.rend(); ++it)
			if (!it->isNull() && it->bus == c.appBus) stack.push_back(std::move(it->path));
	}
	return {};
}
} // namespace mirror::app
