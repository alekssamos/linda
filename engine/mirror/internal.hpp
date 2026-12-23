#pragma once

#include "mirror.hpp"
#include <algorithm>
#include <limits>

namespace mirror::detail {
template <class T> using Object = std::unique_ptr<T, decltype(&g_object_unref)>;
template <class T> Object<T> own(T* p) {
	return Object<T>(p, g_object_unref);
}
using GErrorPtr = std::unique_ptr<GError, decltype(&g_error_free)>;
using SourcePtr = std::unique_ptr<GSource, decltype(&g_source_unref)>;

inline int millis(Milliseconds timeout) {
	return static_cast<int>(std::clamp<int64_t>(timeout.count(), 1, std::numeric_limits<int>::max() - 1));
}

// Keep waited-for callbacks on a private context. Iterating another context
// here could dispatch an unrelated Python callback or re-enter the engine.
struct Context {
	GMainContext* const context = g_main_context_new();
	Context() { g_main_context_push_thread_default(context); }
	Context(const Context&) = delete;
	~Context() {
		g_main_context_pop_thread_default(context);
		g_main_context_unref(context);
	}
	void iterate() const { g_main_context_iteration(context, true); }
};

// Forward cancellation without cancelling the caller's other operations.
// The caller keeps its GCancellable alive through this scope.
struct Cancellation {
	GCancellable* const token = g_cancellable_new();
	GCancellable* const parent;
	const gulong id;
	static void forward(GCancellable*, gpointer data) {
		g_cancellable_cancel(static_cast<GCancellable*>(data));
	}
	explicit Cancellation(GCancellable* parent = nullptr)
		: parent(parent),
		  id(parent ? g_cancellable_connect(parent, G_CALLBACK(forward), token, nullptr) : 0) {}
	Cancellation(const Cancellation&) = delete;
	~Cancellation() {
		if (id) g_cancellable_disconnect(parent, id);
		g_object_unref(token);
	}
	void cancel() const { g_cancellable_cancel(token); }
};

inline constexpr char TIMEOUT_KEY[] = "linda-mirror-timeout-ms";

inline Error callError(const Client& c, const std::string& path, const std::string& iface,
	const std::string& member, const Failure& failure) {
	return Error(
		iface + "." + member + " on " + path + " of " + c.appBus + ": " + failure.describe(), failure);
}

template <class T>
T decodedRequest(const Client& client, const std::string& path, const std::string& iface,
	const std::string& member, T (*decode)(GVariant*), GVariant* args = nullptr,
	GCancellable* cancel = nullptr) {
	auto reply = client.request(path, iface, member, args, cancel);
	try {
		return decode(reply.get());
	} catch (const Error& e) {
		throw callError(client, path, iface, member, e.failure);
	}
}

} // namespace mirror::detail
