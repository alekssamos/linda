#include "bench.hpp"

#include <charconv>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>

namespace bench {
bool insideRig() {
	auto* rig = std::getenv("LINDA_RIG");
	if (!rig || std::string_view(rig) != "1") return false;
	std::string first;
	std::error_code error;
	return std::getline(std::ifstream("/proc/1/comm"), first) && first == "bwrap" &&
		   !std::filesystem::exists("/run/user", error) && !error;
}

Args::Args(int argc, char** argv) {
	for (int i = 2; i < argc; i += 2) {
		std::string key = argv[i];
		if (!key.starts_with("--")) throw std::runtime_error("unexpected argument " + key);
		if (i + 1 == argc) throw std::runtime_error(key + " needs a value");
		values[key.substr(2)] = argv[i + 1];
	}
}
const std::string& Args::get(const std::string& key) const {
	auto it = values.find(key);
	if (it == values.end()) throw std::runtime_error("--" + key + " is required");
	return it->second;
}
std::string Args::value(const std::string& key, const std::string& fallback) const {
	auto it = values.find(key);
	return it == values.end() ? fallback : it->second;
}
uint64_t Args::number(const std::string& key, uint64_t fallback) const {
	auto it = values.find(key);
	if (it == values.end()) return fallback;
	auto& s = it->second;
	uint64_t number;
	auto parsed = std::from_chars(s.data(), s.data() + s.size(), number);
	if (parsed.ec != std::errc{} || parsed.ptr != s.data() + s.size())
		throw std::runtime_error("--" + key + ": not a number");
	return number;
}
Milliseconds Args::duration(const std::string& key, Milliseconds fallback) const {
	auto ms = number(key, fallback.count());
	if (ms > INT32_MAX) throw std::runtime_error("--" + key + ": timeout too large");
	return Milliseconds{ms};
}
Milliseconds Args::timeout() const {
	auto seconds = number("timeout-s", 120);
	if (seconds > INT32_MAX) throw std::runtime_error("--timeout-s: timeout too large");
	return std::chrono::seconds(seconds);
}
Json Args::waitInfo() const {
	auto it = values.find("wait-info");
	if (it == values.end()) return nullptr;
	std::ifstream input(it->second);
	if (!input) return nullptr;
	auto json = Json::parse(input, nullptr, false);
	return json.is_discarded() ? Json(nullptr) : json;
}

uint64_t unixTime() {
	auto now = std::chrono::system_clock::now().time_since_epoch();
	return static_cast<uint64_t>(
		std::max<int64_t>(0, std::chrono::duration_cast<std::chrono::seconds>(now).count()));
}
void writeJson(const std::string& path, const Json& value) {
	std::ofstream out(path);
	out << value.dump(2, ' ', false, Json::error_handler_t::replace);
	out.close();
	if (!out) throw std::runtime_error("cannot write " + path);
}
const char* transport(const Client& c) {
	return c.transport == Transport::Bus ? "bus" : "peer-to-peer";
}
Json PeerToPeer::json() const {
	return {{"address_offered", addressOffered}, {"connect_s", maybe(connectSeconds)},
		{"fell_back", maybe(fellBack)}};
}
Target::Target(const Args& args)
	: timeouts{args.duration("method-timeout-ms", 30s), args.duration("connect-timeout-ms", 10s)},
	  address(discovery::findBusAddress(timeouts)), bus(discovery::connectBus(address.address, timeouts)),
	  appBus(app::findApp(bus, args.value("app", "Firefox"), args.timeout())), owner(app::owner(bus, appBus)),
	  pid(owner.pid) {}

Client Target::busClient() const {
	auto client = Client::bus(bus, appBus);
	client.measureReplyBytes();
	return client;
}
std::optional<Client> Target::peerClient(const std::string& offered, PeerToPeer& result) const {
	result.addressOffered = !offered.empty();
	if (offered.empty()) return {};
	auto start = Clock::now();
	try {
		auto conn = discovery::connectP2p(offered, owner, timeouts);
		result.connectSeconds = elapsed(start);
		auto client = Client::p2p(std::move(conn), appBus);
		client.measureReplyBytes();
		return client;
	} catch (const Error& e) {
		std::cerr << "linda-bench: using the bus, peer to peer failed: " << e.what() << '\n';
		result.fellBack = e.what();
		return {};
	}
}
Json Target::info(const std::string& title) const {
	auto c = busClient();
	auto property = [&](const char* name) {
		try {
			return app::propertyString(c, ROOT_PATH, IFACE_APPLICATION, name);
		} catch (const Error&) {
			return std::string{};
		}
	};
	std::optional<std::string> doc;
	try {
		doc = app::findDocument(c, title);
	} catch (const Error&) {
	}
	using enum discovery::Source;
	auto source = address.source == Environment		  ? "environment"
				  : address.source == X11RootProperty ? "x11-root-property"
													  : "session-bus";
	Json counted = Json::array();
	for (auto p : processTree(pid))
		counted.push_back(Json::array({p, comm(p)}));
	return {{"bus_discovery", source}, {"bus_addresses_refused", address.refused}, {"app_bus_name", appBus},
		{"pid", pid}, {"process_name", comm(pid)}, {"counted_processes", counted},
		{"toolkit", property("ToolkitName")}, {"toolkit_version", property("Version")},
		{"document", maybe(doc)}, {"method_timeout_ms", timeouts.method.count()},
		{"connect_timeout_ms", timeouts.connect.count()}};
}

void wait(const Args& args) {
	auto start = Clock::now();
	const auto& title = args.get("title");
	auto mode = args.value("mode", "cold");
	if (mode != "cold" && mode != "warm") throw std::runtime_error("--mode " + mode + ": not cold or warm");
	Target target(args);
	auto appSeconds = elapsed(start);
	auto client = target.busClient();
	auto deadline = start + args.timeout();
	std::optional<std::string> doc;
	for (;;) {
		try {
			doc = app::findDocument(client, title);
			if (doc) {
				auto states = client.request(*doc, IFACE_ACCESSIBLE, "GetState");
				if (!hasState(decode::states(states.get()), STATE_BUSY)) break;
			}
		} catch (const Error&) {
		}
		if (Clock::now() > deadline) throw std::runtime_error("no loaded document titled " + title);
		std::this_thread::sleep_for(250ms);
	}
	auto docSeconds = elapsed(start);
	Json objects, quiet;
	if (mode == "warm") {
		size_t last = 0, stable = 0;
		while (stable < 2 && Clock::now() < deadline) {
			auto n = fetch::walk(client, *doc, 64, fetch::WalkFields::structure(), {}, WALK_LIMITS)
						 .tree.nodes.size();
			stable = n == last ? stable + 1 : 0;
			last = n;
			std::this_thread::sleep_for(500ms);
		}
		objects = last;
	} else {
		std::this_thread::sleep_for(args.duration("settle-ms", 3s));
		size_t idle = 0;
		while (idle < 2 && Clock::now() < deadline) {
			auto before = treeCpu(target.pid);
			std::this_thread::sleep_for(500ms);
			idle = treeCpu(target.pid) - before <= .02 ? idle + 1 : 0;
		}
		quiet = idle >= 2;
	}
	Json result{{"mode", mode}, {"app_bus_name", target.appBus}, {"pid", target.pid}, {"document", *doc},
		{"t_app_s", appSeconds}, {"t_document_s", docSeconds}, {"t_settled_s", elapsed(start)},
		{"quiet", quiet}, {"document_objects", objects}};
	std::cout << result.dump() << '\n';
}
} // namespace bench
