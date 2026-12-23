#pragma once

#include "async.hpp"
#include "render.hpp"

#include <nlohmann/json.hpp>
#include <atomic>
#include <condition_variable>
#include <future>
#include <map>

namespace vbuf {
using Json = nlohmann::json;
template <class T> using Ptr = std::shared_ptr<T>;
using Message = Ptr<GDBusMessage>;
using mirror::Milliseconds;
using mirror::Transport;
using mirror::decode::Event;

inline constexpr size_t MAX_BATCHES = 4096;
inline constexpr size_t MAX_SIGNALS = 4096;
inline constexpr size_t MAX_HINTS = 256;
inline constexpr size_t MAX_EARLY = 4096;
inline constexpr size_t FIRST_PART_OBJECTS = 2000;
inline constexpr Milliseconds RECONCILE_DELAYS[] = {150ms, 450ms, 900ms, 2000ms};
inline constexpr size_t STEADY = std::size(RECONCILE_DELAYS) - 1;

// On a large page, try to expose the first lines before the normal 300 ms
// slice expires. Completed objects can be out of order, so check the actual
// rendered prefix too. If it is too short, wait for more work before retrying.
class FirstPaint {
	static constexpr size_t PROBE_EVERY = 40;
	size_t nextProbe = PROBE_EVERY;

  public:
	optional<size_t> minimumNodes(size_t discovered, size_t complete, double seconds) {
		if (complete >= FIRST_PART_OBJECTS || seconds >= 0.3) return 0;
		if (discovered < 1000 || complete < nextProbe) return {};
		nextProbe = complete + PROBE_EVERY;
		return 8;
	}
};

struct Batch {
	optional<Words> stream;
	string info;
};
struct Output {
	std::mutex mutex;
	std::condition_variable ready;
	std::deque<Batch> batches;
	bool shutdown = false;
	uint64_t epoch = 0;
	void push(uint64_t source, Batch batch);
	int next(Milliseconds timeout, Batch& batch);
};

enum class Operation { Render, Unwatch, Reconcile, Resync, Cancel };
struct Request {
	Operation op;
	string bus, path;
	int32_t handle = 0;
	uint32_t flags = 0;
	Cancel cancel;
	Ptr<std::promise<Batch>> reply;
	Request(Operation op, string bus, string path) : op(op), bus(std::move(bus)), path(std::move(path)) {}
};
// Producers are the C entry points and the bus I/O thread. Only the engine
// thread drains the queues, runs callbacks and edits applications/documents.
struct Inbox {
	Ptr<GMainContext> context{g_main_context_new(), g_main_context_unref};
	std::mutex mutex;
	std::deque<Request> requests;
	std::deque<Message> signals;
	bool overflow = false;
	std::atomic<bool> stopping{}, exited{};
	std::promise<void> done;
	bool send(Request request);
	void signal(GDBusMessage* msg);
};
struct AppHint {
	string name, toolkit;
	Transport transport = Transport::Bus;
	bool p2pFailed = false, primed = false, actionsPrimed = false, noteEmitted = false;
};
struct App : AppHint {
	Ptr<Client> client;
	Strings rules;
	Json note;
	bool gecko() const { return !g_ascii_strcasecmp(toolkit.c_str(), "gecko"); }
	bool chromium() const { return !g_ascii_strcasecmp(toolkit.c_str(), "chromium"); }
	void takeNote(Json& info);
	void setNote(const string& why);
};
struct AppHints {
	std::unordered_map<string, AppHint> hints;
	std::deque<string> order;
	void insert(const string& bus, const AppHint& hint);
	void remove(const string& bus);
};
struct Doc {
	uint64_t id;
	string bus, root, url;
	int32_t handle;
	bool reuse;
	optional<string> frame;
	Objects objects;
	Cancel cancel;
	bool walking = true, updating = false, reconciling = false;
	bool urlCheck = false, loadComplete = false, resync = false;
	bool truncated = false, unsupported = false;
	Attributes early;
	Strings why;
	Paths invalid;
	optional<Instant> since, reconcileDue;
	Instant lastChange{};
	size_t changes = 0;
	size_t stage = 0;
	optional<std::pair<size_t, uint64_t>> fingerprint;

	explicit Doc(const Request& request);
	~Doc() { named.pruneDoc(id); }
	optional<Instant> due(Instant now) const;
	void trigger();
	void schedule(size_t stage);
	void checkUrl();
	void requestResync();
	bool aborted() const { return g_cancellable_is_cancelled(cancel.get()); }
	void reason(string why);
};

struct Plan {
	struct Run {
		size_t start, end;
		optional<string> prev, next;
	};
	Paths invalid;
	vector<Run> runs;
	optional<std::pair<string, string>> reorder;
	bool empty() const { return invalid.empty() && runs.empty() && !reorder; }
};
Plan planReconcile(const Objects& objects, const string& root, const Strings& live);
string lca(const Objects& objects, const optional<string>& a, const optional<string>& b, const string& root);
optional<string> targetFor(const Objects& objects, const string& path, const string& root);
bool parentCycle(const Objects& objects, const string& path);
Strings trailingSpine(const Objects& objects, const string& root);
std::pair<Strings, Paths> targets(const Objects& objects, const Paths& invalid);
Strings merge(Objects& objects, Objects& found, const Strings& roots, const Paths& kept);
bool routeChanged(string_view oldUrl, string_view newUrl);
bool bySubtrees();
Task<optional<string>> parentOf(const Client& client, GCancellable* cancel, const string& path);
Strings matchRules(const string& bus);
void unsubscribe(const Connection& bus, const Strings& rules);

// One epoch owns one private event loop. App connections can outlive an
// unwatch while outstanding operations drain. Only the current epoch may
// publish output. No blocking RPC or join runs under a queue lock.
class Engine {
	using Key = std::pair<string, string>;
	std::map<Key, Ptr<Doc>> docs;
	std::unordered_map<string, Ptr<App>> apps;
	AppHints hints;
	Ptr<Inbox> inbox;
	Ptr<Output> output;
	uint64_t epoch;
	size_t tasks = 0;
	Cancel stopping = cancellation();
	Connection bus;
	string address;
	guint filter = 0;
	bool registered = false;

	void installBus(Connection conn, string address);
	Task<Ptr<Client>> busClient(const Doc& d);
	Task<bool> fallback(const Doc& d, App& app, const Ptr<Client>& lost, const string& why);
	Task<Ptr<App>> connect(const Doc& d, Json& info);
	Ptr<App> findApp(const string& bus);
	bool chromium(const string& bus);
	void cleanup(const string& bus);
	vector<Ptr<Doc>> docsOf(const string& bus);
	Ptr<Doc> doc(const string& bus, const string& path);
	void drop(Ptr<Doc> d);
	void emit(const string& bus, const string& path, const Strings& events, optional<Words> stream = {},
		Json info = Json::object());
	void invalidate(const string& bus, const string& path, const string& why);
	void onSignal(GDBusMessage* msg);
	void onEvent(const Event& e);
	void loadComplete(const string& bus, const string& path);
	Running checkFrame(string bus, string path, Ptr<Client> client);
	void appGone(const string& bus);
	void replay(Doc& d);
	void dispatch(Request request, vector<std::pair<Ptr<Doc>, Request>>& renders);
	optional<Instant> due();
	Running render(Ptr<Doc> d, Request request);
	Task<bool> renderDoc(Doc& d, const Request& request, Json& info, bool& sent);
	Running update(Ptr<Doc> d, Ptr<App> app);
	Task<bool> updateDoc(Doc& d, App& app);
	Task<optional<Words>> rewalk(Doc& d, App& app, Json& info);
	Task<optional<Words>> partial(Doc& d, App& app, const Paths& invalid, Json& info);
	Running reconcile(Ptr<Doc> d, Ptr<App> app);
	Task<size_t> reconcileDoc(Doc& d, App& app);

  public:
	Engine(Ptr<Inbox> inbox, Ptr<Output> output, uint64_t epoch)
		: inbox(std::move(inbox)), output(std::move(output)), epoch(epoch) {}
	void run();
};

} // namespace vbuf
