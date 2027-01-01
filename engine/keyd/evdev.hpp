#pragma once
#include "device.hpp"
#include <condition_variable>
#include <libevdev/libevdev.h>
#include <mutex>
#include <pthread.h>

namespace keyd {
constexpr auto VIRTUAL_NAME = "Linda virtual keyboard";
constexpr uint16_t VIRTUAL_VENDOR = 0x4c69, VIRTUAL_PRODUCT = 0x6e64;
constexpr size_t MAX_GRABBED = 64;
constexpr auto POINTER_NAME = "Linda virtual pointer";
constexpr uint16_t POINTER_PRODUCT = 0x6e65;

struct KeyboardCaps {
	uint16_t leds = 0;
	Range volume{};
};
using Probe = std::unique_ptr<libevdev, decltype(&libevdev_free)>;
Probe newProbe();
std::optional<KeyboardCaps> keyboardCaps(const libevdev &probe, const Description &raw);

// Publish each FD before the grab ioctl. A stalled driver must not prevent
// revocation of any other keyboard. Each worker is started before capture
// so emergency release needs neither memory allocation nor new threads.
class Grabs final : public Guard {
	using Operation = void (*)(int);
	struct Worker {
		Grabs *owner = nullptr;
		pthread_t thread{};
		std::atomic<int> fd{-1};
		Operation operation = nullptr;
	};
	// One worker per physical grab and one for each independent uinput device.
	std::array<Worker, MAX_GRABBED + 2> workers;
	size_t started = 0;
	std::atomic<size_t> done{0};
	std::atomic<bool> virtualHeld{false};
	std::condition_variable cv;
	std::mutex mutex;
	bool fired = false, stopped = false;
	static void *run(void *arg);
	void stop();

  public:
	Grabs();
	Grabs(Operation revoke, Operation destroy);
	~Grabs() override;
	std::optional<size_t> add(int fd);
	void remove(size_t slot) { workers[slot].fd = -1; }
	void setVirtual(int fd) { workers[MAX_GRABBED].fd = fd; }
	void setHeldPointer(int fd) { workers.back().fd = fd; }
	void setVirtualHeld(bool held) { virtualHeld = held; }
	bool holding() const override;
	void releaseAll() override;
};

class Evdev final : public Devices {
	std::optional<uint32_t> own;
	Fd inotify, uinput, pointerInput;

  public:
	Grabs guard;
	bool keepUinput();
	std::optional<std::vector<Found>> scan(bool controllers) override;
	std::unique_ptr<Keyboard> open(const Found &found) override;
	std::unique_ptr<Controller> openController(const Found &found) override;
	std::unique_ptr<VirtualKeyboard> createVirtual() override;
	std::unique_ptr<VirtualOutput> createPointer() override;
	bool watch(bool on) override;
	int watchFd() const override { return inotify.get(); }
	bool watchDrain() override;
};
std::optional<KeySet> parseBits(std::string_view text, size_t width);
bool readEvents(int fd, Events &out);
bool writeFrame(int fd, std::span<const InputEvent> events);
} // namespace keyd
