#pragma once

#include "../internal.hpp"

#include <chrono>
#include <functional>
#include <iostream>
#include <stdexcept>

namespace checks {
using namespace mirror;
using namespace std::chrono_literals;
#define CHECK(...)                                                                                           \
	do {                                                                                                     \
		if (!(__VA_ARGS__))                                                                                  \
			throw std::runtime_error(                                                                        \
				std::string(__FILE__) + ":" + std::to_string(__LINE__) + ": " #__VA_ARGS__);                 \
	} while (false)

template <typename F> void fails(FailureKind kind, F run) {
	try {
		run();
	} catch (const Error& e) {
		CHECK(e.failure.kind == kind);
		return;
	}
	throw std::runtime_error("expected a failure");
}

inline constexpr char APP[] = ":1.7";
using Server = std::function<void(GDBusConnection*, GDBusMessage*)>;
struct Fake {
	Connection server;
	Connection connection;
	Client client;
	explicit Fake(Server serve, Milliseconds limit = 1s);
};
void respond(GDBusConnection* conn, GDBusMessage* call, GVariant* body);
void reject(GDBusConnection* conn, GDBusMessage* call, const char* name);
void checkCodec();
void checkTrees();
void checkWalks();
void checkTransport();
} // namespace checks
