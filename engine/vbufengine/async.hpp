#pragma once

#include "walk.hpp"

#include <exception>
#include <functional>

namespace vbuf {
using mirror::Client;
using mirror::Connection;
using mirror::Reply;
using mirror::Variant;
using Cancel = std::shared_ptr<GCancellable>;
inline Cancel cancellation() {
	return {g_cancellable_new(), g_object_unref};
}
struct Aborted {};
inline void check(GCancellable* cancel) {
	if (g_cancellable_is_cancelled(cancel)) throw Aborted{};
}

// A task is owned by its awaiting coroutine. Both live on the engine's private
// GMainContext until the operation (including cancellation) has completed.
template <class T> class Task {
  public:
	struct promise_type {
		optional<T> result;
		std::exception_ptr error;
		std::coroutine_handle<> parent;
		Task get_return_object() { return Task(*this); }
		std::suspend_always initial_suspend() noexcept { return {}; }
		struct Return {
			bool await_ready() const noexcept { return false; }
			std::coroutine_handle<> await_suspend(std::coroutine_handle<promise_type> h) noexcept {
				return h.promise().parent;
			}
			void await_resume() const noexcept {}
		};
		Return final_suspend() noexcept { return {}; }
		void unhandled_exception() noexcept { error = std::current_exception(); }
		void return_value(T value) { result.emplace(std::move(value)); }
	};
	Task(const Task&) = delete;
	~Task() { handle.destroy(); }
	bool await_ready() const noexcept { return false; }
	std::coroutine_handle<> await_suspend(std::coroutine_handle<> parent) noexcept {
		handle.promise().parent = parent;
		return handle;
	}
	T await_resume() {
		auto& p = handle.promise();
		if (p.error) std::rethrow_exception(p.error);
		return std::move(*p.result);
	}

  private:
	std::coroutine_handle<promise_type> handle;
	explicit Task(promise_type& promise) : handle(decltype(handle)::from_promise(promise)) {}
};

// Only the scheduler starts detached tasks. It drains them before the engine
// and its context are destroyed. Each handles errors at its request boundary.
struct Running {
	struct promise_type {
		Running get_return_object() const { return {}; }
		std::suspend_never initial_suspend() const noexcept { return {}; }
		std::suspend_never final_suspend() const noexcept { return {}; }
		void return_void() const noexcept {}
		void unhandled_exception() const noexcept {}
	};
};

struct CountTask {
	size_t& tasks;
	explicit CountTask(size_t& n) : tasks(n) { ++tasks; }
	~CountTask() { --tasks; }
};

// Discovery, authentication and peer credential checks have blocking phases.
// Run those off the engine thread and resume on its own context.
class Background {
	std::function<void()> work;
	std::coroutine_handle<> resume;
	std::exception_ptr error;

  public:
	explicit Background(std::function<void()> work) : work(std::move(work)) {}
	bool await_ready() const noexcept { return false; }
	void await_suspend(std::coroutine_handle<> continuation) {
		resume = continuation;
		auto* task = g_task_new(
			nullptr, nullptr,
			[](GObject*, GAsyncResult*, gpointer p) { static_cast<Background*>(p)->resume.resume(); }, this);
		g_task_set_task_data(task, this, nullptr);
		g_task_run_in_thread(task, [](GTask* task, gpointer, gpointer data, GCancellable*) {
			auto* self = static_cast<Background*>(data);
			try {
				self->work();
			} catch (...) {
				self->error = std::current_exception();
			}
			g_task_return_boolean(task, TRUE);
		});
		g_object_unref(task);
	}
	void await_resume() {
		if (error) std::rethrow_exception(error);
	}
};

struct Delay {
	unsigned ms;
	bool await_ready() const noexcept { return false; }
	void await_suspend(std::coroutine_handle<> resume) const {
		auto* timer = g_timeout_source_new(ms);
		g_source_set_callback(
			timer,
			[](gpointer data) -> gboolean {
				std::coroutine_handle<>::from_address(data).resume();
				return G_SOURCE_REMOVE;
			},
			resume.address(), nullptr);
		g_source_attach(timer, g_main_context_get_thread_default());
		g_source_unref(timer);
	}
	void await_resume() const noexcept {}
};

// Enqueue the whole batch before yielding to the context. A request holds
// its argument tuple and borrows the client from the enclosing coroutine.
// Do not resume until all callbacks have drained, including on cancellation.
class Calls {
	struct Call {
		const Client* client;
		string path, iface, member;
		Variant args;
	};
	vector<Call> calls;
	vector<Reply> results;
	size_t pending = 0;
	GCancellable* cancel;
	std::exception_ptr error;

  public:
	explicit Calls(GCancellable* cancel) : cancel(cancel) {}
	void add(
		const Client& client, const string& path, string iface, string member, GVariant* args = nullptr) {
		Variant body;
		if (args) body = {g_variant_ref_sink(args), g_variant_unref};
		calls.push_back({&client, path, std::move(iface), std::move(member), std::move(body)});
	}
	bool await_ready() const {
		check(cancel);
		return calls.empty();
	}
	bool await_suspend(std::coroutine_handle<> resume) {
		results.resize(calls.size());
		try {
			for (size_t i = 0; i < calls.size(); ++i) {
				auto& q = calls[i];
				q.client->callAsync(
					q.path, q.iface, q.member, q.args.get(),
					[this, i, resume](Reply r) {
						results[i] = std::move(r);
						if (!--pending) resume.resume();
					},
					cancel);
				++pending;
			}
		} catch (...) {
			error = std::current_exception();
		}
		return pending != 0;
	}
	vector<Reply> await_resume() {
		check(cancel);
		if (error) std::rethrow_exception(error);
		return std::move(results);
	}
};
inline Task<Reply> ask(const Client& client, GCancellable* cancel, const string& path, const char* iface,
	const char* method, GVariant* args = nullptr) {
	Calls batch(cancel);
	batch.add(client, path, iface, method, args);
	auto replies = co_await batch;
	co_return std::move(replies.front());
}

} // namespace vbuf
