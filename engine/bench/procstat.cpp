#include "bench.hpp"

#include <charconv>
#include <cmath>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <unistd.h>

namespace bench {
namespace {
namespace fs = std::filesystem;
fs::path proc(uint32_t pid) {
	return fs::path("/proc") / std::to_string(pid);
}
std::vector<uint32_t> ids(const fs::path& dir) {
	std::vector<uint32_t> result;
	std::error_code error;
	for (fs::directory_iterator it(dir, error); !error && it != fs::directory_iterator{};
		it.increment(error)) {
		auto name = it->path().filename().string();
		uint32_t id;
		auto parsed = std::from_chars(name.data(), name.data() + name.size(), id);
		if (parsed.ec == std::errc{} && parsed.ptr == name.data() + name.size()) result.push_back(id);
	}
	return result;
}
struct Process {
	uint32_t parent;
	double seconds;
};
std::optional<Process> stat(uint32_t pid) {
	std::ifstream file(proc(pid) / "stat");
	std::string line;
	std::getline(file, line, '\0');
	auto end = line.rfind(')');
	if (end == line.npos) return {};
	// /proc/PID/stat starts with PID and (comm). utime and stime are
	// fields 14 and 15, with the CPU of exited threads included.
	std::istringstream input(line.substr(end + 1));
	std::string field;
	uint32_t parent;
	if (!(input >> field >> parent)) return {};
	for (int i = 5; i < 14; ++i)
		if (!(input >> field)) return {};
	double user, system;
	if (!(input >> user >> system)) return {};
	static const long ticks = sysconf(_SC_CLK_TCK);
	return Process{parent, (user + system) / (ticks > 0 ? ticks : 100)};
}
std::map<uint32_t, uint64_t> threadsCpuNs(uint32_t pid) {
	auto tasks = proc(pid) / "task";
	std::map<uint32_t, uint64_t> result;
	for (auto id : ids(tasks)) {
		std::ifstream input(tasks / std::to_string(id) / "schedstat");
		uint64_t ns;
		if (input >> ns) result[id] = ns;
	}
	return result;
}
double selfCpu() {
	timespec ts{};
	clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &ts);
	return ts.tv_sec + ts.tv_nsec * 1e-9;
}
double seconds(double value) {
	return std::round(value * 1e6) / 1e6;
}
} // namespace

std::string comm(uint32_t pid) {
	std::ifstream file(proc(pid) / "comm");
	std::string name;
	std::getline(file, name);
	return name;
}

std::vector<uint32_t> processTree(uint32_t pid) {
	std::map<uint32_t, std::vector<uint32_t>> children;
	for (auto id : ids("/proc"))
		if (auto p = stat(id)) children[p->parent].push_back(id);
	std::vector<uint32_t> out{pid};
	for (size_t i = 0; i < out.size(); ++i)
		if (auto kids = children.extract(out[i]))
			out.insert(out.end(), kids.mapped().begin(), kids.mapped().end());
	return out;
}

double treeCpu(uint32_t pid) {
	double sum = 0;
	for (auto id : processTree(pid))
		if (auto process = stat(id)) sum += process->seconds;
	return sum;
}

Meter::Meter(uint32_t pid, Counters counters) : pid(pid), counters(counters) {
	for (auto id : processTree(pid))
		if (auto p = stat(id)) tree[id] = p->seconds;
	threads = threadsCpuNs(pid);
	wall = Clock::now();
	client = selfCpu();
}
Json Meter::stop(Counters current) const {
	auto real = elapsed(wall);
	auto cpu = selfCpu() - client;
	double owner = 0, descendants = 0;
	for (const auto& [id, before] : tree) {
		if (auto now = stat(id)) {
			auto d = std::max(0., now->seconds - before);
			descendants += d;
			if (id == pid) owner = d;
		}
	}
	uint64_t totalNs = 0, mainNs = 0;
	for (const auto& [id, now] : threadsCpuNs(pid)) {
		auto it = threads.find(id);
		auto delta = it == threads.end() ? now : now - std::min(now, it->second);
		totalNs += delta;
		if (id == pid) mainNs = delta;
	}
	auto c = current - counters;
	return {{"wall_s", seconds(real)}, {"client_cpu_s", seconds(cpu)}, {"app_cpu_s", seconds(owner)},
		{"app_threads_cpu_s", seconds(totalNs * 1e-9)}, {"app_main_thread_cpu_s", seconds(mainNs * 1e-9)},
		{"app_tree_cpu_s", seconds(descendants)}, {"calls", c.calls}, {"reply_bytes", c.replyBytes},
		{"errors", c.errors}, {"timeouts", c.timeouts}};
}
} // namespace bench
