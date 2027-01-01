#pragma once
#include <atomic>
#include <memory>
#include <string>
#include <string_view>
#include <unistd.h>
#include <utility>

namespace keyd {
// Service manager descriptors are borrowed until the listener or Evdev takes ownership.
struct ServiceFiles {
	int listener = -1;
	int pointer = -1;
	bool operator==(const ServiceFiles &) const = default;
};
ServiceFiles serviceFiles();

class Fd {
	int fd = -1;

  public:
	Fd() = default;
	explicit Fd(int n) : fd(n) {}
	~Fd() { reset(); }
	Fd(const Fd &) = delete;
	Fd &operator=(const Fd &) = delete;
	Fd(Fd &&other) noexcept : fd(std::exchange(other.fd, -1)) {}
	Fd &operator=(Fd &&other) noexcept {
		if (this != &other) {
			reset(std::exchange(other.fd, -1));
		}
		return *this;
	}
	void reset(int n = -1) noexcept {
		if (fd >= 0) {
			::close(fd);
		}
		fd = n;
	}
	int get() const { return fd; }
	explicit operator bool() const { return fd >= 0; }
};

// Only lifecycle diagnostics and sanitized metadata. Never log input events or packet contents.
class Log {
	std::atomic<bool> cut{false};
	int fd;
	bool writeNow(std::string_view text) noexcept;

  public:
	explicit Log(int fd) : fd(fd) {}
	void line(std::string_view text) noexcept;
};
std::string printable(std::string_view input);
void log(std::string_view text) noexcept;
} // namespace keyd
