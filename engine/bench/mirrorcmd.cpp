#include "repairs.hpp"

#include <algorithm>
#include <condition_variable>
#include <mutex>

namespace bench {
namespace {
using Message = std::shared_ptr<GDBusMessage>;
using Batch = std::vector<Message>;

// GDBus dispatches this filter in its I/O thread. Own each queued message,
// keep the callback independent of the lifetime of the consumer and leave
// all decoding, signal accounting and repairs to the benchmark thread.
class Signals {
	struct Inbox {
		std::string sender;
		std::mutex mutex;
		std::condition_variable ready;
		Batch batch;
		size_t dropped = 0;
		explicit Inbox(std::string sender) : sender(std::move(sender)) {}

		void receive(GDBusMessage* msg) {
			auto name = g_dbus_message_get_sender(msg);
			if (!name || name != sender) return;
			std::lock_guard lock(mutex);
			if (batch.size() >= (1u << 20)) {
				++dropped;
				return;
			}
			batch.emplace_back(G_DBUS_MESSAGE(g_object_ref(msg)), g_object_unref);
			if (batch.size() == 1) ready.notify_one();
		}
	};
	using State = std::shared_ptr<Inbox>;
	Connection bus;
	State inbox;
	guint filter;
	static GDBusMessage* dispatch(
		GDBusConnection*, GDBusMessage* msg, gboolean incoming, gpointer data) noexcept {
		if (incoming && g_dbus_message_get_message_type(msg) == G_DBUS_MESSAGE_TYPE_SIGNAL) {
			try {
				(*static_cast<State*>(data))->receive(msg);
			} catch (...) { /* Never unwind through GLib's I/O thread. */
			}
		}
		return msg;
	}

public:
	explicit Signals(const Target& target) : bus(target.bus), inbox(std::make_shared<Inbox>(target.appBus)) {
		if (!g_dbus_is_unique_name(target.appBus.c_str()))
			throw std::runtime_error("expected a unique application name");
		auto rule = "type='signal',sender='" + target.appBus + "'";
		filter = g_dbus_connection_add_filter(
			bus.get(), dispatch, new State(inbox), [](gpointer data) { delete static_cast<State*>(data); });
		try {
			Client::bus(bus, "org.freedesktop.DBus")
				.request("/org/freedesktop/DBus", "org.freedesktop.DBus", "AddMatch",
					g_variant_new("(s)", rule.c_str()));
		} catch (...) {
			g_dbus_connection_remove_filter(bus.get(), filter);
			throw;
		}
	}
	Signals(const Signals&) = delete;
	~Signals() { g_dbus_connection_remove_filter(bus.get(), filter); }

	Batch take(Clock::time_point deadline, Milliseconds coalesce, LoopStats& stats) {
		std::unique_lock lock(inbox->mutex);
		inbox->ready.wait_until(lock, deadline, [&] { return !inbox->batch.empty(); });
		if (!inbox->batch.empty() && coalesce.count()) {
			lock.unlock();
			std::this_thread::sleep_until(std::min(deadline, Clock::now() + coalesce));
			lock.lock();
		}
		stats.undecodableSignals += std::exchange(inbox->dropped, 0);
		return std::exchange(inbox->batch, {});
	}
};

Json status(const Tree& tree) {
	for (const auto& [path, node] : tree.nodes)
		if (node.role == ROLE_HEADING && node.name && node.name->starts_with("Mutations ")) return *node.name;
	return nullptr;
}

size_t prime(const Client& client, const std::string& document) {
	for (size_t n = 1; n <= 50; ++n) {
		auto reply = client.call(document, IFACE_ACCESSIBLE, "GetAttributes");
		try {
			if (reply && !decode::attributes(reply.body.get()).empty()) return n;
		} catch (const Error&) {
		}
		std::this_thread::sleep_for(10ms);
	}
	return 50;
}

struct Drift {
	size_t objectsWith = 0, objectsWithout = 0;
	Counts with, without;
	void add(bool seen, const std::vector<std::string>& keys) {
		if (seen)
			++objectsWith;
		else
			++objectsWithout;
		for (const auto& key : keys)
			++(seen ? with : without)[key];
	}
	Json json() const {
		return {{"objects_with_signal", objectsWith}, {"objects_without_signal", objectsWithout},
			{"with_signal", with}, {"without_signal", without}};
	}
};
struct FieldDrift {
	Drift attributes, states;
	FieldDrift(const Tree& reference, const Tree& mirror, const LoopStats& stats) {
		for (const auto& [path, r] : reference.nodes) {
			auto* m = mirror.get(path);
			if (!m) continue;
			if (r.attributes && m->attributes && r.attributes != m->attributes) {
				bool seen =
					stats.signalled.contains(path) || (r.parent && stats.signalled.contains(*r.parent));
				std::map<std::string, std::string> a(r.attributes->begin(), r.attributes->end());
				std::map<std::string, std::string> b(m->attributes->begin(), m->attributes->end());
				std::vector<std::string> keys;
				for (const auto& [key, value] : a)
					if (!b.contains(key) || b.at(key) != value) keys.push_back(key);
				for (const auto& [key, value] : b)
					if (!a.contains(key)) keys.push_back(key);
				attributes.add(seen, keys);
			}
			if (r.states && m->states && r.states != m->states) {
				std::vector<std::string> keys;
				bool told = false;
				for (uint32_t bit = 0; bit < 64; ++bit) {
					if (hasState(*r.states, bit) == hasState(*m->states, bit)) continue;
					keys.emplace_back(stateName(bit));
					if (stats.stateSignals.contains({path, keys.back()})) told = true;
				}
				states.add(told, keys);
			}
		}
	}
	Json json() const { return {{"attributes", attributes.json()}, {"states", states.json()}}; }
};

Repairs applyBatch(const Batch& batch, Mirror& mirror, NaiveMirror& naive, LoopStats& stats) {
	mirror.startBatch();
	auto repairs = mirror.dueRetries();
	stats.retriesRun += repairs.size();
	++stats.batches;
	stats.largestBatch = std::max(stats.largestBatch, batch.size());
	stats.signals += batch.size();

	// Cache additions are hints available to every event in this batch,
	// including events that arrived before the corresponding hint.
	std::vector<std::variant<decode::Event, decode::ObjRef>> events;
	events.reserve(batch.size());
	for (const auto& message : batch) {
		auto* msg = message.get();
		auto* body = g_dbus_message_get_body(msg);
		const char* iface = g_dbus_message_get_interface(msg);
		const char* member = g_dbus_message_get_member(msg);
		const char* path = g_dbus_message_get_path(msg);
		auto* sender = g_dbus_message_get_sender(msg);
		if (!iface || !member || !path || !sender) {
			++stats.undecodableSignals;
			continue;
		}
		bool cache = std::string_view(iface) == IFACE_CACHE;
		std::string label = std::string(member) + " on " + path;
		try {
			if (cache && std::string_view(member) == "AddAccessible") {
				auto item = decode::addAccessible(body);
				stats.signalled.insert(item.object.path);
				if (stats.signalLog)
					label = "Cache.AddAccessible " + item.object.path + " parent " + item.parent.path +
							" index " + std::to_string(item.indexInParent) + " role " +
							std::to_string(item.role);
				naive.applyAddAccessible(item);
				mirror.applyAddAccessible(std::move(item));
			} else if (cache && std::string_view(member) == "RemoveAccessible") {
				auto ref = decode::removeAccessible(body);
				stats.signalled.insert(path);
				if (stats.signalLog) label = "Cache.RemoveAccessible " + ref.path;
				events.emplace_back(std::move(ref));
			} else if (auto event = decode::event(sender, path, iface, member, body)) {
				const auto& e = *event;
				if (e.minor != "accessible-parent") {
					if (e.member == "StateChanged") stats.stateSignals.emplace(e.path, e.minor);
					stats.signalled.insert(e.path);
					if (auto* object = std::get_if<decode::ObjRef>(&e.any))
						stats.signalled.insert(object->path);
				}
				// Text payloads can contain typed characters. Omit them even
				// in optional sandbox diagnostic logs.
				if (stats.signalLog)
					label = e.eventClass + "." + e.member + " " + e.minor + " " + std::to_string(e.detail1) +
							" " + std::to_string(e.detail2) + " on " + e.path;
				events.emplace_back(std::move(*event));
			} else
				stats.signalled.insert(path);
		} catch (const Error&) {
			++stats.undecodableSignals;
			stats.signalled.insert(path);
			label += " undecodable";
		}
		if (stats.signalLog)
			stats.signalLog->push_back("batch " + std::to_string(stats.batches) + ": " + label);
	}
	for (const auto& event : events) {
		if (auto* ref = std::get_if<decode::ObjRef>(&event)) {
			naive.applyRemoveAccessible(*ref);
			mirror.applyRemoveAccessible(*ref);
		} else {
			auto more = mirror.applyEvent(std::get<decode::Event>(event));
			for (auto& repair : more)
				repairs.push_back(std::move(repair));
		}
	}
	return repairs;
}
} // namespace

void runMirror(const Args& args) {
	const auto& title = args.get("title");
	const auto& out = args.get("out");
	auto watch = args.duration("watch-ms", 30s);
	auto run = args.number("run-index", 0);
	auto coalesce = args.duration("coalesce-ms", 0ms);
	auto deadline = Clock::now() + watch;
	Target target(args);
	auto info = target.info(title);
	Signals signals(target);
	for (auto category : {"object:", "window:", "focus:", "document:"})
		app::registerEvent(target.bus, category);
	auto bus = target.busClient();
	auto offered = app::activate(bus);
	PeerToPeer p2p;
	auto peer = target.peerClient(offered, p2p);
	const Client& client = peer ? *peer : bus;

	auto start = Clock::now();
	Meter build(target.pid, client.counters());
	size_t primed = info["document"].is_string() ? prime(client, info["document"].get<std::string>()) : 0;
	auto items = app::getItemsOnceActive(client, 10s);
	auto tree = Tree::fromItems(target.appBus, items);
	NaiveMirror naive{tree};
	auto pruned = tree.pruneUnreachable();
	auto supplemental = fetch::supplement(client, tree, REPAIR_WINDOW, fetch::WalkFields::all());
	auto buildCost = build.stop(client.counters());
	Json empty = Json::array();
	for (const auto& [path, n] : tree.nodes)
		if (n.attributes && n.attributes->empty()) empty.push_back(path);
	Json built{{"cost", buildCost}, {"objects", tree.nodes.size()}, {"getitems_items", items.size()},
		{"pruned_unreachable", pruned}, {"call_errors", supplemental.errors},
		{"failures", failures(supplemental.failures)}, {"attribute_priming_calls", primed},
		{"objects_with_empty_attributes", empty}, {"status", status(tree)}};
	Mirror mirror(std::move(tree));
	auto seconds = elapsed(start);
	LoopStats stats;
	if (args.values.contains("dump")) stats.signalLog.emplace();
	Meter maintenance(target.pid, client.counters());
	auto process = [&](const Batch& batch) {
		runRepairs(client, mirror, applyBatch(batch, mirror, naive, stats), stats);
	};
	while (Clock::now() < deadline) {
		auto batch = signals.take(deadline, coalesce, stats);
		if (batch.empty()) break;
		process(batch);
	}
	auto maintenanceCost = maintenance.stop(client.counters());
	auto late = signals.take(Clock::now(), 0ms, stats);
	if (!late.empty()) process(late);
	auto retries = mirror.dueRetries();
	auto finalCount = retries.size();
	stats.retriesRun += finalCount;
	runRepairs(client, mirror, std::move(retries), stats);
	std::this_thread::sleep_for(300ms);

	Meter referenceMeter(target.pid, client.counters());
	auto walked = fetch::walk(client, ROOT_PATH, REPAIR_WINDOW, fetch::WalkFields::all(), {}, WALK_LIMITS);
	auto referenceCost = referenceMeter.stop(client.counters());
	const auto& reference = walked.tree;
	auto fresh = Tree::fromItems(target.appBus, fetch::getItems(client));
	auto freshDiff = differences(diff(reference, fresh, Compared::item()));
	auto freshPruned = fresh.pruneUnreachable();
	auto comparison = diff(reference, mirror.tree, Compared::all());
	FieldDrift drift(reference, mirror.tree, stats);
	auto unexplained = comparison.total() - drift.attributes.objectsWithout - drift.states.objectsWithout;
	if (comparison.total() && stats.signalLog) {
		writeJson(args.get("dump"), {{"mirror", dumpTree(mirror.tree)}, {"walk", dumpTree(reference)},
										{"signals", *stats.signalLog}});
	}
	Json maintained{{"cost", maintenanceCost}, {"loop", stats.json()}, {"late_signals", late.size()},
		{"rules", rules(mirror.stats)}, {"pooled_items_never_admitted", mirror.poolLen()},
		{"final_retries_run", finalCount}, {"retries_still_pending", mirror.retriesPending()}};
	Json referenceInfo{{"cost", referenceCost}, {"objects", reference.nodes.size()},
		{"call_errors", walked.errors}, {"failures", failures(walked.failures)},
		{"truncated", walked.truncated}, {"status", status(reference)}};
	writeJson(
		out, {{"schema", "linda-bench/mirror/2"}, {"title", title}, {"run_index", run},
				 {"seed", args.number("seed", 0)}, {"interval_ms", args.number("interval-ms", 0)},
				 {"unix_time", unixTime()}, {"wait", args.waitInfo()}, {"target", info},
				 {"transport_for_calls", transport(client)}, {"peer_to_peer", p2p.json()},
				 {"events_over", "bus"}, {"build", built}, {"build_s", seconds}, {"watch_ms", watch.count()},
				 {"coalesce_ms", coalesce.count()}, {"maintenance", maintained},
				 {"reference_walk", referenceInfo}, {"mirror_vs_walk", differences(comparison)},
				 {"mirror_drift", drift.json()}, {"mirror_differences_unexplained", unexplained},
				 {"cache_signals_only_vs_walk", differences(diff(reference, naive.tree, Compared::item()))},
				 {"fresh_getitems_vs_walk", freshDiff},
				 {"fresh_getitems_pruned_vs_walk", differences(diff(reference, fresh, Compared::item()))},
				 {"fresh_getitems_pruned_count", freshPruned}});
}

} // namespace bench
