#include "../repairs.hpp"
#include "../../mirror/tests/check.hpp"

#include <sys/wait.h>

namespace {
using namespace bench;
using namespace checks;
using enum Operation;
Mirror fixture() {
	Tree tree(APP, ROOT_PATH);
	auto add = [&](const char* path, std::optional<std::string> parent, std::vector<std::string> kids = {}) {
		auto& node = tree.nodes[path];
		node.parent = std::move(parent);
		node.childCount = static_cast<int32_t>(kids.size());
		node.children = std::move(kids);
		node.role = 1;
		node.name = "held";
	};
	add(ROOT_PATH, {}, {"/doc"});
	add("/doc", ROOT_PATH, {"/a", "/b"});
	add("/a", "/doc", {"/a1"});
	add("/a1", "/a");
	add("/b", "/doc");
	tree.renumberAll();
	return Mirror(std::move(tree));
}

void objectGone() {
	Fake peer(
		[](auto* conn, auto* call) {
			std::string_view path = g_dbus_message_get_path(call);
			if (std::string_view(g_dbus_message_get_member(call)) != "GetChildren") return;
			if (path == "/a") reject(conn, call, "org.freedesktop.DBus.Error.Failed");
			if (path == "/b" || path == "/a1") reject(conn, call, "org.freedesktop.DBus.Error.UnknownObject");
		},
		200ms);
	auto m = fixture();
	LoopStats stats;
	runRepairs(peer.client, m,
		{{RefetchChildren, "/a"}, {RefetchChildren, "/b"}, {RefetchChildren, "/doc"}, {FetchSubtree, "/a1"},
			{FetchSubtree, "/a"}},
		stats);
	CHECK(m.tree.get("/a") && !m.tree.get("/b") && !m.tree.get("/a1"));
	CHECK(m.tree.nodes.at("/doc").children == std::vector<std::string>{"/a"});
	CHECK(stats.subtreeRootsGone == 1 && stats.subtreeRootsNotAnswered == 1 && m.retriesPending() == 2);
}

void limits() {
	Fake parents([](auto* conn, auto* call) {
		auto n = std::stoi(std::string(g_dbus_message_get_path(call)).substr(2));
		auto parent = "/o" + std::to_string(n + 1);
		respond(conn, call, g_variant_new("(v)", g_variant_new("(so)", APP, parent.c_str())));
	});
	auto m = fixture();
	LoopStats stats;
	runRepairs(parents.client, m, {{Locate, "/o0"}}, stats, {10000, 5});
	CHECK(stats.locateChainsCut == 1 && parents.client.counters().calls == 6);

	Fake budget([](auto* conn, auto* call) { respond(conn, call, g_variant_new("(a{ss})", nullptr)); });
	LoopStats bounded;
	Repairs requests;
	for (auto* path : {ROOT_PATH, "/doc", "/a", "/a1", "/b"})
		requests.push_back({RefetchAttributes, path});
	runRepairs(budget.client, m, std::move(requests), bounded, {3, 64});
	CHECK(bounded.repairsRun == 3 && bounded.repairsDeferredOverBudget == 2);
	CHECK(budget.client.counters().calls == 3 && m.retriesPending() == 2);
}

void malformed() {
	Fake peer([](auto* conn, auto* call) { respond(conn, call, g_variant_new("(u)", 7u)); });
	auto m = fixture();
	LoopStats stats;
	runRepairs(peer.client, m, {{RefetchChildren, "/a"}}, stats);
	CHECK(stats.repairUndecodableReplies == 1 && stats.repairFailures.size() == 1);
	CHECK(stats.repairFailures.front() ==
		  "org.a11y.atspi.Accessible.GetChildren on /a of :1.7: reply of signature u, expected a(so)");
	CHECK(m.tree.nodes.at("/a").children == std::vector<std::string>{"/a1"} && !m.retriesPending());
}

// Even a broken guard could only reach usage parsing with this command.
void guard(char* program, bool rigVariable, int code) {
	char invalid[] = "no-such-command";
	char* args[]{program, invalid, nullptr};
	auto** env = g_get_environ();
	env = rigVariable ? g_environ_setenv(env, "LINDA_RIG", "1", true) : g_environ_unsetenv(env, "LINDA_RIG");
	int status;
	char *output = nullptr, *error = nullptr;
	auto ok = g_spawn_sync(
		nullptr, args, env, G_SPAWN_DEFAULT, nullptr, nullptr, &output, &error, &status, nullptr);
	g_strfreev(env);
	std::unique_ptr<char, decltype(&g_free)> stdoutText(output, g_free), stderrText(error, g_free);
	CHECK(ok && WIFEXITED(status) && WEXITSTATUS(status) == code && !*output);
	std::string_view message(error);
	CHECK(!message.empty() && message.find('\n') == message.size() - 1);
	if (code == 2) CHECK(message.find("tests/linux/rig") != message.npos);
}
} // namespace

void checkCommands(std::string program);

int main(int argc, char** argv) try {
	if (argc == 3 && std::string_view(argv[1]) == "--guard") {
		guard(argv[2], false, 2);
		guard(argv[2], true, bench::insideRig() ? 1 : 2);
		return 0;
	}
	CHECK(argc == 2 && bench::insideRig());
	guard(argv[1], false, 2);
	guard(argv[1], true, 1);
	objectGone();
	limits();
	malformed();
	checkCommands(argv[1]);
	std::cout << "benchmark checks passed\n";
	return 0;
} catch (const std::exception& e) {
	std::cerr << e.what() << '\n';
	return 1;
}
