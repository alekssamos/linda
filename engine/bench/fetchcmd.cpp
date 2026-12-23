#include "bench.hpp"

#include <algorithm>
#include <atomic>
#include <cmath>
#include <set>
#include <sstream>

namespace bench {
namespace {
enum class Kind { Walk, WalkItemFields, Items, Supplemented, GetTree, Latency };
struct Method {
	Kind kind;
	size_t window = 0;
	std::string label() const {
		std::string n = std::to_string(window);
		switch (kind) {
			case Kind::Walk:
				return "walk-" + n;
			case Kind::WalkItemFields:
				return "walk-itemfields-" + n;
			case Kind::Items:
				return "getitems";
			case Kind::Supplemented:
				return "getitems+attrs+text-" + n;
			case Kind::GetTree:
				return "gettree";
			case Kind::Latency:
				return "latency-" + n;
		}
		throw std::logic_error("unknown method");
	}
	Compared compared() const {
		if (kind == Kind::Items || kind == Kind::WalkItemFields) return Compared::item();
		if (kind == Kind::GetTree) return Compared::tree();
		return Compared::all();
	}
};

constexpr Method METHODS[] = {{Kind::Walk, 1}, {Kind::Walk, 2}, {Kind::Walk, 4}, {Kind::Walk, 8},
	{Kind::Walk, 16}, {Kind::Walk, 64}, {Kind::Walk, 256}, {Kind::WalkItemFields, 16}, {Kind::Items},
	{Kind::Supplemented, 16}, {Kind::GetTree}};

struct Probe {
	std::vector<double> samples;
	size_t errors = 0;
	std::exception_ptr failure;
	void run(const Client& c, std::stop_token stop = {}, size_t limit = SIZE_MAX) noexcept {
		try {
			while (!stop.stop_requested() && samples.size() + errors < limit) {
				auto start = Clock::now();
				if (c.call(ROOT_PATH, IFACE_ACCESSIBLE, "GetRole"))
					samples.push_back(elapsed(start));
				else
					++errors;
				std::this_thread::sleep_for(5ms);
			}
		} catch (...) {
			failure = std::current_exception();
		}
	}
	Json summary() {
		if (failure) std::rethrow_exception(failure);
		std::ranges::sort(samples);
		auto q = [&](double proportion) -> Json {
			if (samples.empty()) return nullptr;
			auto pos = static_cast<size_t>(std::round((samples.size() - 1) * proportion));
			return std::round(samples[pos] * 1e6) / 1e3;
		};
		return {{"calls", samples.size()}, {"errors", errors}, {"timer_failed", false}, {"median_ms", q(.5)},
			{"p90_ms", q(.9)}, {"p99_ms", q(.99)}, {"max_ms", q(1)}};
	}
};

struct Fetched {
	Tree tree;
	Counts errors;
	Json details = Json::object();
};

Fetched fetchBy(Method method, const Client& c, const Client* side) {
	Fetched result;
	auto& details = result.details;
	auto window = method.window;
	using fetch::WalkFields;
	switch (method.kind) {
		case Kind::Walk:
		case Kind::WalkItemFields: {
			auto fields = method.kind == Kind::Walk ? WalkFields::all() : WalkFields::item();
			auto r = fetch::walk(c, ROOT_PATH, window, fields, {}, WALK_LIMITS);
			result.errors = std::move(r.errors);
			details = {{"foreign_children", r.foreignChildren}, {"truncated", r.truncated},
				{"failures", failures(r.failures)}};
			result.tree = std::move(r.tree);
			break;
		}
		case Kind::Items:
		case Kind::Supplemented: {
			auto items = fetch::getItems(c);
			result.tree = Tree::fromItems(c.appBus, items);
			if (method.kind == Kind::Supplemented) {
				auto s = fetch::supplement(c, result.tree, window, WalkFields::all());
				result.errors = std::move(s.errors);
				details["failures"] = failures(s.failures);
			} else
				details["items"] = items.size();
			break;
		}
		case Kind::GetTree: {
			std::vector<const char*> properties{"Name", "Description", "Parent", "ChildCount", "Attributes"};
			auto entries = fetch::getTree(c, ROOT_PATH, properties);
			details["properties"] = properties;
			result.tree = Tree::fromTreeEntries(c.appBus, ROOT_PATH, entries);
			break;
		}
		case Kind::Latency: {
			if (!side) throw std::runtime_error("no second peer-to-peer connection for the probe");
			Probe idleSame, idleSide, same, other;
			idleSame.run(c, {}, 100);
			idleSide.run(*side, {}, 100);
			std::jthread a([&](std::stop_token stop) { same.run(c, stop); });
			std::jthread b([&](std::stop_token stop) { other.run(*side, stop); });
			auto r = fetch::walk(c, ROOT_PATH, window, WalkFields::all(), {}, WALK_LIMITS);
			a.request_stop();
			b.request_stop();
			a.join();
			b.join();
			result.tree = std::move(r.tree);
			result.errors = std::move(r.errors);
			details["truncated"] = r.truncated;
			details["probe"] = {{"call", "GetRole on the application root, one at a time"},
				{"idle_same_connection", idleSame.summary()}, {"idle_second_connection", idleSide.summary()},
				{"loaded_same_connection", same.summary()}, {"loaded_second_connection", other.summary()}};
			break;
		}
	}
	return result;
}

Json measure(Method method, const Client& client, uint32_t pid, const Client* side = nullptr,
	const Tree* reference = nullptr, Tree* keep = nullptr) {
	std::this_thread::sleep_for(300ms);
	Meter meter(pid, client.counters());
	std::optional<Fetched> data;
	Json error;
	try {
		data = fetchBy(method, client, side);
	} catch (const std::exception& e) {
		error = e.what();
	}
	auto cost = meter.stop(client.counters());
	Json report{{"method", method.label()}, {"window", method.window ? Json(method.window) : Json(nullptr)},
		{"transport", transport(client)}, {"cost", cost}, {"objects", 0}, {"text_objects", 0},
		{"call_errors", Json::object()}, {"same_objects_as_reference", nullptr},
		{"differences_from_reference", nullptr}, {"details", Json::object()}, {"error", error}};
	if (!data) return report;
	auto& tree = data->tree;
	report["objects"] = tree.nodes.size();
	report["text_objects"] =
		std::ranges::count_if(tree.nodes, [](const auto& entry) { return entry.second.text.has_value(); });
	report["call_errors"] = data->errors;
	if (method.kind == Kind::Items || method.kind == Kind::Supplemented) {
		data->details["child_count_minus_one"] = std::ranges::count_if(
			tree.nodes, [](const auto& entry) { return entry.second.childCount == -1; });
		data->details["unreachable_from_root"] = tree.nodes.size() - tree.reachable().size();
	}
	report["details"] = std::move(data->details);
	if (reference) {
		report["same_objects_as_reference"] = objectComparison(reference->sameObjects(tree));
		report["differences_from_reference"] = differences(diff(*reference, tree, method.compared()));
	}
	if (keep) *keep = std::move(tree);
	return report;
}

// SplitMix64 followed by Fisher-Yates. Preserve the same seed-to-method
// order so comparisons can use an earlier run's seed directly.
using Plan = std::vector<std::pair<Method, const Client*>>;
void shuffle(Plan& plan, uint64_t seed) {
	for (size_t i = plan.size(); i > 1; --i) {
		seed += 0x9e3779b97f4a7c15ULL;
		auto z = seed;
		z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
		z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
		z ^= z >> 31;
		std::swap(plan[i - 1], plan[z % i]);
	}
}
} // namespace

void runFetch(const Args& args) {
	const auto& title = args.get("title");
	const auto& page = args.get("page");
	const auto& out = args.get("out");
	auto run = args.number("run-index", 0);
	auto seed = args.number("seed", run + 1);
	auto wait = args.waitInfo();
	std::set<std::string> only;
	auto limited = args.values.contains("methods");
	if (limited) {
		std::istringstream input(args.get("methods"));
		for (std::string value; std::getline(input, value, ',');)
			only.insert(value);
	}
	Target target(args);
	auto info = target.info(title);
	auto bus = target.busClient();
	Meter total(target.pid, bus.counters()), activation(target.pid, bus.counters());
	auto address = app::activate(bus);
	auto activated = activation.stop(bus.counters());
	PeerToPeer p2p, second;
	auto peer = target.peerClient(address, p2p);
	const Client& client = peer ? *peer : bus;
	Meter firstMeter(target.pid, client.counters());
	auto first = Tree::fromItems(target.appBus, app::getItemsOnceActive(client, 10s));
	auto firstCost = firstMeter.stop(client.counters());
	auto totalCost = total.stop(bus.counters() + (peer ? peer->counters() : Counters{}));
	Json load{
		{"wait_mode", wait.contains("mode") && wait["mode"].is_string() ? wait["mode"] : Json("unknown")},
		{"total", totalCost}, {"activation", activated}, {"p2p_address_offered", p2p.addressOffered},
		{"p2p_connect_s", maybe(p2p.connectSeconds)}, {"p2p_fell_back", maybe(p2p.fellBack)},
		{"first_getitems", firstCost}, {"first_getitems_transport", transport(client)},
		{"first_getitems_objects", first.nodes.size()}, {"first_getitems_vs_reference", nullptr},
		{"first_getitems_differences", nullptr}};
	Json warmup = Json::array(), results = Json::array(), order = Json::array();
	Json objects, documentObjects;
	if (!only.contains("none")) {
		warmup.push_back(measure({Kind::Walk, 64}, client, target.pid));
		warmup.push_back(measure({Kind::Items}, client, target.pid));
		Tree reference;
		auto measured = measure({Kind::Walk, 1}, client, target.pid, nullptr, nullptr, &reference);
		if (!measured["error"].is_null()) throw std::runtime_error("the reference walk failed");
		results.push_back(std::move(measured));
		load["first_getitems_vs_reference"] = objectComparison(reference.sameObjects(first));
		load["first_getitems_differences"] = differences(diff(reference, first, Compared::item()));
		auto side = peer ? target.peerClient(address, second) : std::nullopt;
		Plan plan;
		auto add = [&](const Client& c) {
			for (auto m : METHODS) {
				if (m.kind == Kind::Walk && m.window == 1 && &c == &client) continue;
				plan.emplace_back(m, &c);
			}
		};
		if (peer) add(*peer);
		add(bus);
		if (peer)
			for (size_t w : {4, 16, 64, 256})
				plan.emplace_back(Method{Kind::Latency, w}, &*peer);
		if (limited)
			std::erase_if(plan, [&](const auto& pair) { return !only.contains(pair.first.label()); });
		shuffle(plan, seed);
		for (auto [method, c] : plan) {
			order.push_back(method.label() + " over " + transport(*c));
			results.push_back(measure(method, *c, target.pid, side ? &*side : nullptr, &reference));
		}
		objects = reference.nodes.size();
		if (info["document"].is_string())
			documentObjects = reference.subtree(info["document"].get<std::string>()).size();
	}
	writeJson(out,
		{{"schema", "linda-bench/fetch/2"}, {"page", page}, {"title", title}, {"run_index", run},
			{"seed", seed}, {"unix_time", unixTime()}, {"wait", wait}, {"target", info}, {"load", load},
			{"second_connection", second.json()}, {"warmup", warmup},
			{"reference", std::string("walk-1 over ") + transport(client)}, {"application_objects", objects},
			{"document_objects", documentObjects}, {"order", order}, {"methods", results}});
}
} // namespace bench
