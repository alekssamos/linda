#include "session.hpp"
#include <dbus/dbus.h>
#include <fcntl.h>
#include <stdexcept>

namespace keyd {
namespace {
constexpr auto LOGIN = "org.freedesktop.login1";
constexpr auto LOGIN_PATH = "/org/freedesktop/login1";
constexpr auto MANAGER = "org.freedesktop.login1.Manager";
constexpr auto SESSION = "org.freedesktop.login1.Session";
constexpr auto USER = "org.freedesktop.login1.User";
constexpr auto SEAT = "org.freedesktop.login1.Seat";
constexpr auto SEAT0 = "/org/freedesktop/login1/seat/seat0";
constexpr auto PROPERTIES = "org.freedesktop.DBus.Properties";

struct BusError : std::runtime_error {
	using std::runtime_error::runtime_error;
};
void check(bool ok) {
	if (!ok) {
		throw BusError("failed to encode or decode D-Bus message");
	}
}
struct Error {
	DBusError value = DBUS_ERROR_INIT;
	~Error() { dbus_error_free(&value); }
};
struct Close {
	void operator()(DBusConnection *c) const {
		dbus_connection_close(c);
		dbus_connection_unref(c);
	}
};
using Connection = std::unique_ptr<DBusConnection, Close>;
using Message = std::unique_ptr<DBusMessage, decltype(&dbus_message_unref)>;
Message method(const char *dest, const char *path, const char *iface, const char *name) {
	Message m(dbus_message_new_method_call(dest, path, iface, name), dbus_message_unref);
	check(bool(m));
	return m;
}
struct Reader {
	DBusMessageIter iter{};
	Reader() = default;
	explicit Reader(const Message &reply) { check(dbus_message_iter_init(reply.get(), &iter)); }
	int type() { return dbus_message_iter_get_arg_type(&iter); }
	void next() { dbus_message_iter_next(&iter); }
	Reader child(int expected) {
		check(type() == expected);
		Reader inner;
		dbus_message_iter_recurse(&iter, &inner.iter);
		return inner;
	}
	template <typename T> T basic(int expected) {
		check(type() == expected);
		T result{};
		dbus_message_iter_get_basic(&iter, &result);
		return result;
	}
	std::string text() { return basic<const char *>(DBUS_TYPE_STRING); }
	std::string path() { return basic<const char *>(DBUS_TYPE_OBJECT_PATH); }
	uint32_t uid() { return basic<uint32_t>(DBUS_TYPE_UINT32); }
	bool flag() { return basic<dbus_bool_t>(DBUS_TYPE_BOOLEAN); }
};
struct Writer {
	DBusMessageIter iter{};
	explicit Writer(Message &m) { dbus_message_iter_init_append(m.get(), &iter); }
	Writer(Writer &parent, int type, const char *sig) {
		check(dbus_message_iter_open_container(&parent.iter, type, sig, &iter));
	}
	void close(Writer &child) { check(dbus_message_iter_close_container(&iter, &child.iter)); }
	template <typename T> void add(int type, T value) {
		check(dbus_message_iter_append_basic(&iter, type, &value));
	}
	void text(const char *s) { add(DBUS_TYPE_STRING, s); }
	template <typename T> void field(const char *name, const char *sig, T value) {
		Writer entry(*this, DBUS_TYPE_DICT_ENTRY, nullptr);
		entry.text(name);
		Writer variant(entry, DBUS_TYPE_VARIANT, sig);
		variant.add(sig[0], value);
		entry.close(variant);
		close(entry);
	}
};

class SystemBus final : public Login {
	Connection bus;
	std::optional<Time> deadline;
	std::string owner;
	Message call(const Message &m, std::string_view absent = {}) {
		auto left = deadline ? *deadline - Clock::now() : DBUS_CALL_TIMEOUT;
		int ms = std::chrono::duration_cast<std::chrono::milliseconds>(left).count();
		check(ms > 0);
		Error error;
		Message reply(dbus_connection_send_with_reply_and_block(bus.get(), m.get(), ms, &error.value),
					  dbus_message_unref);
		if (!reply && (absent.empty() || !error.value.name || absent != error.value.name)) {
			throw BusError("D-Bus call failed");
		}
		return reply;
	}
	Message property(const std::string &path, const char *interface, const char *key) {
		auto m = method(LOGIN, path.c_str(), PROPERTIES, "Get");
		Writer out(m);
		out.text(interface);
		out.text(key);
		return call(m);
	}
	std::optional<std::string> object(const char *name, uint32_t id, const char *absent) {
		auto m = method(LOGIN, LOGIN_PATH, MANAGER, name);
		Writer(m).add(DBUS_TYPE_UINT32, id);
		auto reply = call(m, absent);
		if (!reply) {
			return {};
		}
		return Reader(reply).path();
	}
	std::pair<std::string, std::string> reference(const std::string &path, const char *interface,
												  const char *key) {
		auto reply = property(path, interface, key);
		auto pair = Reader(reply).child(DBUS_TYPE_VARIANT).child(DBUS_TYPE_STRUCT);
		auto id = pair.text();
		pair.next();
		return {id, pair.path()};
	}

  public:
	SystemBus() {
		Error error;
		bus.reset(dbus_bus_get_private(DBUS_BUS_SYSTEM, &error.value));
		if (!bus) {
			throw BusError("cannot connect to the system bus");
		}
		dbus_connection_set_exit_on_disconnect(bus.get(), false);
	}
	std::optional<std::string> sessionOf(uint32_t pid) override {
		return object("GetSessionByPID", pid, "org.freedesktop.login1.NoSessionForPID");
	}
	std::optional<std::string> displayOf(uint32_t uid) override {
		auto user = object("GetUser", uid, "org.freedesktop.login1.NoSuchUser");
		if (!user) {
			return {};
		}
		auto [name, path] = reference(*user, USER, "Display");
		if (name.empty()) {
			return {};
		}
		return path;
	}
	Session session(const std::string &path) override {
		auto m = method(LOGIN, path.c_str(), PROPERTIES, "GetAll");
		Writer(m).text(SESSION);
		auto reply = call(m);
		auto fields = Reader(reply).child(DBUS_TYPE_ARRAY);
		std::map<std::string, Reader> props;
		for (; fields.type() != DBUS_TYPE_INVALID; fields.next()) {
			auto entry = fields.child(DBUS_TYPE_DICT_ENTRY);
			auto key = entry.text();
			entry.next();
			props.emplace(key, entry.child(DBUS_TYPE_VARIANT));
		}
		auto get = [&](auto key) {
			auto it = props.find(key);
			if (it == props.end()) {
				throw BusError("missing session property");
			}
			return it->second;
		};
		return {get("Id").text(),
				get("User").child(DBUS_TYPE_STRUCT).uid(),
				get("Seat").child(DBUS_TYPE_STRUCT).text(),
				get("Active").flag(),
				get("Remote").flag(),
				get("Class").text()};
	}
	Front front() override {
		deadline = Clock::now() + DBUS_CALL_TIMEOUT;
		auto [id, path] = reference(SEAT0, SEAT, "ActiveSession");
		Front result{Front::Nobody};
		if (!id.empty()) {
			auto user = property(path, SESSION, "User");
			auto vt = property(path, SESSION, "VTNr");
			result = {Front::Session, id, Reader(user).child(DBUS_TYPE_VARIANT).child(DBUS_TYPE_STRUCT).uid(),
					  Reader(vt).child(DBUS_TYPE_VARIANT).uid()};
		}
		deadline.reset();
		return result;
	}
	std::optional<std::string> frontPath() override {
		auto [id, path] = reference(SEAT0, SEAT, "ActiveSession");
		if (id.empty()) {
			return {};
		}
		return path;
	}
	bool authorized(Peer peer, uint64_t start, int pidfd) override {
		auto m = method("org.freedesktop.PolicyKit1", "/org/freedesktop/PolicyKit1/Authority",
						"org.freedesktop.PolicyKit1.Authority", "CheckAuthorization");
		Writer out(m), subject(out, DBUS_TYPE_STRUCT, nullptr);
		subject.text("unix-process");
		Writer props(subject, DBUS_TYPE_ARRAY, "{sv}");
		props.field("pid", "u", peer.pid);
		props.field("uid", "i", int32_t(peer.uid));
		props.field("start-time", "t", start);
		if (pidfd >= 0) {
			props.field("pidfd", "h", pidfd);
		}
		subject.close(props);
		out.close(subject);
		out.text(POLKIT_ACTION);
		Writer details(out, DBUS_TYPE_ARRAY, "{ss}");
		out.close(details);
		out.add(DBUS_TYPE_UINT32, uint32_t{0}); // No interaction.
		out.text("");
		auto reply = call(m);
		check(dbus_message_has_signature(reply.get(), "(bba{ss})"));
		return Reader(reply).child(DBUS_TYPE_STRUCT).flag();
	}
	void subscribe(const char *rule) {
		auto m = method(DBUS_SERVICE_DBUS, DBUS_PATH_DBUS, DBUS_INTERFACE_DBUS, "AddMatch");
		Writer(m).text(rule);
		call(m);
		auto query = method(DBUS_SERVICE_DBUS, DBUS_PATH_DBUS, DBUS_INTERFACE_DBUS, "GetNameOwner");
		Writer(query).text(LOGIN);
		owner = Reader(call(query)).text();
	}
	Message waitSignal(const char *path, const char *iface, const char *member) {
		auto end = Clock::now() + SESSION_RECHECK;
		for (;;) {
			while (auto raw = dbus_connection_pop_message(bus.get())) {
				Message m(raw, dbus_message_unref);
				if (!dbus_message_is_signal(raw, iface, member) || !dbus_message_has_path(raw, path)) {
					continue;
				}
				if (dbus_message_has_sender(raw, owner.c_str())) {
					return m;
				}
			}
			auto ms = std::chrono::ceil<std::chrono::milliseconds>(end - Clock::now()).count();
			if (ms <= 0) {
				return Message(nullptr, dbus_message_unref);
			}
			if (!dbus_connection_read_write(bus.get(), ms)) {
				throw BusError("system bus disconnected");
			}
		}
	}
	bool preparing() {
		auto reply = property(LOGIN_PATH, MANAGER, "PreparingForSleep");
		return Reader(reply).child(DBUS_TYPE_VARIANT).flag();
	}
	Fd inhibit() {
		auto m = method(LOGIN, LOGIN_PATH, MANAGER, "Inhibit");
		Writer out(m);
		for (auto s : {"sleep", "linda-keyd", "Lets go of the keyboards before sleep", "delay"}) {
			out.text(s);
		}
		auto reply = call(m);
		// libdbus duplicates the UNIX_FD when extracting it from the message.
		return Fd(Reader(reply).basic<int>(DBUS_TYPE_UNIX_FD));
	}
};

std::optional<std::string> procFile(uint32_t pid, std::string_view name) {
	auto path = "/proc/" + std::to_string(pid) + "/" + std::string(name);
	Fd fd(open(path.c_str(), O_RDONLY | O_CLOEXEC));
	if (!fd) {
		return {};
	}
	std::string text;
	while (true) {
		char buf[4096];
		ssize_t n = read(fd.get(), buf, sizeof(buf));
		if (n < 0 && errno == EINTR) {
			continue;
		}
		if (n < 0 || text.size() > 65536) {
			return {};
		}
		if (!n) {
			return text;
		}
		text.append(buf, n);
		if (name == "cmdline") {
			return text.substr(0, text.find('\0'));
		}
	}
}
} // namespace
Admission admitProcess(Peer peer, const Process &process) {
	try {
		SystemBus bus;
		return admit(bus, peer, process, boundedRead(procFile));
	} catch (const BusError &) {
		return Refusal{Goodbye::NoAnswer, "could not ask logind or polkit"};
	}
}
void watchFront(Notices &notices) {
	pthread_setname_np(pthread_self(), "logind");
	for (;;) {
		try {
			SystemBus bus;
			bus.subscribe(
				"type='signal',sender='org.freedesktop.login1',path='/org/freedesktop/login1/seat/seat0',"
				"interface='org.freedesktop.DBus.Properties',member='PropertiesChanged'");
			while (true) {
				notices.post(bus.front());
				bus.waitSignal(SEAT0, PROPERTIES, "PropertiesChanged");
			}
		} catch (const BusError &) {
			notices.post(Front{});
			log("lost track of the session in front");
			std::this_thread::sleep_for(DBUS_RETRY);
		}
	}
}
void watchSleep(Notices &notices) {
	pthread_setname_np(pthread_self(), "sleep");
	bool asleep = false, told = false;
	for (;;) {
		try {
			SystemBus bus;
			bus.subscribe("type='signal',sender='org.freedesktop.login1',path='/org/freedesktop/login1',"
						  "interface='org.freedesktop.login1.Manager',member='PrepareForSleep'");
			Fd inhibitor;
			bool next = bus.preparing();
			while (true) {
				if (!next && !inhibitor) {
					try {
						inhibitor = bus.inhibit();
					} catch (const BusError &) {
						if (!std::exchange(told, true)) {
							log("could not delay sleep until keyboards are free");
						}
					}
				}
				if (next != asleep) {
					asleep = next;
					notices.post(Sleep{asleep, asleep ? std::move(inhibitor) : Fd{}});
				}
				auto signal = bus.waitSignal(LOGIN_PATH, MANAGER, "PrepareForSleep");
				next = signal ? Reader(signal).flag() : bus.preparing();
			}
		} catch (const BusError &) {
			log("lost track of sleep");
			std::this_thread::sleep_for(DBUS_RETRY);
		}
	}
}
} // namespace keyd
