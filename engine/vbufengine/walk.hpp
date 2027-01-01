#pragma once

#include "model.hpp"

#include <chrono>
#include <coroutine>
#include <exception>
#include <functional>
#include <queue>

namespace vbuf {
using Clock = std::chrono::steady_clock;
using Instant = Clock::time_point;
using namespace std::chrono_literals;
inline double elapsed(Instant t) {
	return std::chrono::duration<double>(Clock::now() - t).count();
}
inline constexpr auto MAX_WALK_TIME = 120s;
inline constexpr size_t MAX_OBJECTS = 500'000;
inline constexpr char IFACE_ACTION[] = "org.a11y.atspi.Action";
GVariant* matches(int32_t limit);
GVariant* treeQuery();
void decodeInto(Object& obj, Field field, GVariant* body);
optional<double> variantNumber(GVariant* v);
string_view fieldName(Field f);

struct Outer {
	const Objects& objects;
	Paths dirty;
	bool reuse;
};

// All requests run on the engine context. No references into this walk escape
// its final callback, even when cancellation races a method reply.
class Walk {
  public:
	Walk(const mirror::Client& client, GCancellable* cancel, optional<Outer> outer = {},
		size_t maxObjects = MAX_OBJECTS, Clock::duration maxTime = MAX_WALK_TIME);
	Walk(const Walk&) = delete;
	void start(const string& path, Key key = {});
	bool await_ready() const noexcept { return false; }
	bool await_suspend(std::coroutine_handle<> continuation);
	void await_resume();

	bool chromium = false, subtrees = false;
	Objects objects;
	size_t complete = 0, calls = 0, errors = 0, timeouts = 0, foreign = 0;
	bool truncated = false;
	Paths reused;
	Strings gone;
	optional<string> firstLink;
	double slowest = 0;
	optional<Field> slowestField;
	string slowestPath;
	std::function<void()> progress;
	double seconds() const { return elapsed(started); }
	bool reusable(const string& child, const string& parent) const;
	void followups(const string& path);
	void tree(const string& path, GVariant* body);

  private:
	struct Work {
		Key key;
		Field field;
		const string* path;
		bool retry = false;
		bool operator>(const Work& other) const {
			if (auto cmp = key <=> other.key; cmp != 0) return cmp > 0;
			if (field != other.field) return field > other.field;
			return *path > *other.path;
		}
	};
	using Heap = std::priority_queue<Work, vector<Work>, std::greater<>>;
	const mirror::Client& client;
	GCancellable* cancel;
	optional<Outer> outer;
	Heap heap, heavy;
	std::queue<Work> retries;
	bool heavyInFlight = false;
	size_t normalInFlight = 0, inFlight = 0;
	size_t maxObjects;
	Instant started = Clock::now(), deadline;
	Paths starts;
	std::coroutine_handle<> resume;
	std::exception_ptr error;

	void admit(const string& path, optional<string> parent, Key key, uint32_t fields);
	void queue(const string& path, uint32_t fields);
	void pump();
	void issue(Work work);
	void receive(Work work, Instant sent, mirror::Reply r) noexcept;
	void reply(Work work, const mirror::Reply& r);
	void finish(Object& obj, Field field);
	void children(const string& path, GVariant* body);
	const string* linkAncestor(const string& path) const;
};
} // namespace vbuf
