#pragma once

#include <gio/gio.h>

#include <array>
#include <chrono>
#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <variant>
#include <vector>

namespace mirror {

using Milliseconds = std::chrono::milliseconds;
using Connection = std::shared_ptr<GDBusConnection>;
using Variant = std::shared_ptr<GVariant>;
using States = std::array<uint32_t, 2>;
using Attributes = std::vector<std::pair<std::string, std::string>>;

inline constexpr char ROOT_PATH[] = "/org/a11y/atspi/accessible/root";
inline constexpr char NULL_PATH[] = "/org/a11y/atspi/null";
inline constexpr char CACHE_PATH[] = "/org/a11y/atspi/cache";
inline constexpr char REGISTRY_PATH[] = "/org/a11y/atspi/registry";
inline constexpr char REGISTRY_NAME[] = "org.a11y.atspi.Registry";
inline constexpr char IFACE_ACCESSIBLE[] = "org.a11y.atspi.Accessible";
inline constexpr char IFACE_APPLICATION[] = "org.a11y.atspi.Application";
inline constexpr char IFACE_CACHE[] = "org.a11y.atspi.Cache";
inline constexpr char IFACE_COLLECTION[] = "org.a11y.atspi.Collection";
inline constexpr char IFACE_TEXT[] = "org.a11y.atspi.Text";
inline constexpr char IFACE_PROPERTIES[] = "org.freedesktop.DBus.Properties";
inline constexpr char EVENT_PREFIX[] = "org.a11y.atspi.Event.";
inline constexpr uint32_t ROLE_DOCUMENT_WEB = 95;
inline constexpr uint32_t ROLE_HEADING = 83;
inline constexpr uint32_t ROLE_TABLE = 55;
inline constexpr uint32_t ROLE_TREE_TABLE = 66;
inline constexpr uint32_t STATE_BUSY = 3;
inline constexpr uint32_t STATE_DEFUNCT = 6;
inline constexpr uint32_t STATE_MANAGES_DESCENDANTS = 31;
inline constexpr uint32_t INTERFACE_TEXT_BIT = 1 << 13;

std::optional<uint32_t> stateFromName(std::string_view name);
std::string_view stateName(uint32_t bit);
bool hasState(States states, uint32_t bit);
void setState(States& states, uint32_t bit, bool on);
uint32_t interfaceBits(const std::vector<std::string_view>& names);

enum class Transport { Bus, PeerToPeer };
enum class FailureKind {
	None,
	Timeout,
	ErrorReply,
	Undecodable,
	Connection,
	Cancelled,
	NotMade,
	OverLimit,
	Refused,
	NotFound
};

struct Failure {
	FailureKind kind = FailureKind::None;
	std::string name;
	std::string message;
	std::string expected;
	std::string received;
	bool isGone() const;
	bool isUnknownMethod() const;
	bool worthRetrying() const;
	std::string describe() const;
};

struct Error : std::runtime_error {
	Failure failure;
	explicit Error(std::string reason, FailureKind kind = FailureKind::Undecodable);
	Error(std::string reason, Failure failure);
};

struct Reply {
	// The entire body tuple, not its first child. Empty argument lists are ().
	Variant body;
	Failure failure;
	explicit operator bool() const { return bool(body); }
	bool isTimeout() const { return failure.kind == FailureKind::Timeout; }
	bool isConnectionLost() const { return failure.kind == FailureKind::Connection; }
	bool isGone() const { return failure.isGone(); }
	bool isUnknownMethod() const { return failure.isUnknownMethod(); }
};

struct Counters {
	uint64_t calls = 0;
	uint64_t replyBytes = 0;
	uint64_t errors = 0;
	uint64_t timeouts = 0;
	Counters operator-(const Counters& other) const;
	Counters operator+(const Counters& other) const;
};

namespace discovery {
struct Peer;
struct Timeouts;
} // namespace discovery

struct Client {
	Connection conn;
	std::string appBus;
	Transport transport;
	Milliseconds method;

	Client(Connection connection, std::string appBus, Transport transport, Milliseconds method = {});
	static Client bus(Connection connection, std::string appBus, Milliseconds method = {});
	static Client p2p(Connection connection, std::string appBus, Milliseconds method = {});
	// Only for the browse-mode engine's callAsync requests. Bind the socket
	// to the first call's private context and drain callbacks before leaving
	// it. The benchmark also needs synchronous calls and uses p2p above.
	static Client enginePeer(std::string app, const std::string& address, discovery::Peer peer,
		discovery::Timeouts limits, GCancellable* cancel);
	Counters counters() const;
	// GDBus re-encodes each reply to measure its size. Only enable for benchmarks.
	void measureReplyBytes(bool enabled = true);
	std::optional<std::string> lost() const;

	// args is a tuple or nullptr. A floating reference is consumed. The sync
	// form doesn't iterate the caller's main context. A zero timeout selects
	// the connection's configured per-call limit.
	Reply call(const std::string& path, const std::string& iface, const std::string& member,
		GVariant* args = nullptr, GCancellable* cancel = nullptr, Milliseconds timeout = {}) const;
	// Completion, including cancellation, runs once on this thread's GMainContext.
	void callAsync(const std::string& path, const std::string& iface, const std::string& member,
		GVariant* args, std::function<void(Reply)> completion, GCancellable* cancel = nullptr,
		Milliseconds timeout = {}) const;
	// Like call but throws an Error including the method and object on failure.
	Variant request(const std::string& path, const std::string& iface, const std::string& member,
		GVariant* args = nullptr, GCancellable* cancel = nullptr, Milliseconds timeout = {}) const;

private:
	struct Accounting;
	std::shared_ptr<Accounting> accounting;
};

namespace discovery {
struct Timeouts {
	Milliseconds method{1000};
	Milliseconds connect{1000};
};
struct Peer {
	uint32_t pid;
	uint32_t uid;
	bool operator==(const Peer&) const = default;
};
enum class Source { Environment, X11RootProperty, SessionBus };
struct BusAddress {
	std::string address;
	Source source;
	std::vector<std::string> refused;
};
BusAddress findBusAddress(Timeouts timeouts, GCancellable* cancel = nullptr);
Connection connectBus(const std::string& address, Timeouts timeouts, GCancellable* cancel = nullptr);
Connection connectP2p(
	const std::string& address, Peer peer, Timeouts timeouts, GCancellable* cancel = nullptr);
} // namespace discovery

namespace decode {
struct ObjRef {
	std::string bus;
	std::string path;
	bool isNull() const { return path == NULL_PATH; }
	bool operator==(const ObjRef&) const = default;
};

struct CacheItem {
	ObjRef object, app, parent;
	int32_t indexInParent = -1;
	int32_t childCount = -1;
	uint32_t interfaces = 0;
	std::string name;
	uint32_t role = 0;
	std::string description;
	States states{};
	bool operator==(const CacheItem&) const = default;
};

struct TreeEntry {
	ObjRef object;
	std::optional<ObjRef> parent;
	std::optional<std::string> name;
	std::optional<std::string> description;
	std::optional<int32_t> childCount;
	std::optional<Attributes> attributes;
};

using AnyData = std::variant<std::monostate, ObjRef, std::string, int64_t>;
struct Event {
	std::string sender, path, eventClass, member, minor;
	int32_t detail1 = 0;
	int32_t detail2 = 0;
	AnyData any;
	std::string_view minorKind() const { return std::string_view(minor).substr(0, minor.find(':')); }
};

// All input bodies are borrowed tuples. Malformed replies throw Error.
std::vector<ObjRef> children(GVariant* body);
uint32_t role(GVariant* body);
States states(GVariant* body);
uint32_t interfaces(GVariant* body);
Attributes attributes(GVariant* body);
std::string string(GVariant* body);
std::string stringProperty(GVariant* body);
ObjRef objRef(GVariant* body);
ObjRef refProperty(GVariant* body);
std::vector<CacheItem> items(GVariant* body);
CacheItem addAccessible(GVariant* body);
ObjRef removeAccessible(GVariant* body);
std::vector<TreeEntry> tree(GVariant* body);
std::optional<Event> event(const std::string& sender, const std::string& path, const std::string& iface,
	const std::string& member, GVariant* body);
} // namespace decode

namespace app {
std::vector<decode::ObjRef> desktopApps(const Connection& bus);
std::string propertyString(const Client& client, const std::string& path, const std::string& iface,
	const std::string& name, GCancellable* cancel = nullptr);
std::string findApp(const Connection& bus, const std::string& want, Milliseconds timeout);
std::string activateAt(const Client& client, const std::string& root, GCancellable* cancel = nullptr);
std::string activate(const Client& client, GCancellable* cancel = nullptr);
decode::ObjRef applicationOf(const Client& client, const std::string& path, GCancellable* cancel = nullptr);
std::vector<decode::CacheItem> getItemsOnceActive(const Client& client, Milliseconds timeout);
discovery::Peer owner(const Connection& bus, const std::string& name, GCancellable* cancel = nullptr);
void registerEvent(const Connection& bus, const std::string& event, GCancellable* cancel = nullptr);
std::optional<std::string> findDocument(const Client& client, const std::string& title);
} // namespace app
} // namespace mirror
