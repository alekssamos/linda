#include "evdev.hpp"
#include <charconv>
#include <cstring>
#include <fcntl.h>
#include <filesystem>
#include <fstream>
#include <linux/uinput.h>
#include <stdexcept>
#include <sys/inotify.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <thread>

namespace keyd {
namespace fs = std::filesystem;
constexpr int READS_PER_TURN = 16;
Grabs::Grabs()
	: Grabs([](int fd) { ioctl(fd, EVIOCREVOKE, 0); }, [](int fd) { ioctl(fd, UI_DEV_DESTROY, 0); }) {
}
Grabs::Grabs(Operation revoke, Operation destroy) {
	pthread_attr_t attr{};
	if (pthread_attr_init(&attr)) {
		throw std::runtime_error("worker attributes");
	}
	if (!pthread_attr_setstacksize(&attr, 128 * 1024)) {
		for (auto &worker : workers) {
			worker.owner = this;
			worker.operation = started < MAX_GRABBED ? revoke : destroy;
			if (pthread_create(&worker.thread, &attr, run, &worker)) {
				break;
			}
			++started;
		}
	}
	pthread_attr_destroy(&attr);
	if (started != workers.size()) {
		stop();
		throw std::runtime_error("cannot start emergency workers");
	}
}
Grabs::~Grabs() {
	stop();
}
void Grabs::stop() {
	{
		std::lock_guard lock(mutex);
		stopped = true;
	}
	cv.notify_all();
	for (size_t i = 0; i < started; ++i) {
		pthread_join(workers[i].thread, nullptr);
	}
}
void *Grabs::run(void *arg) {
	auto &worker = *static_cast<Worker *>(arg);
	auto &g = *worker.owner;
	{
		std::unique_lock lock(g.mutex);
		g.cv.wait(lock, [&] { return g.fired || g.stopped; });
		if (!g.fired) {
			return nullptr;
		}
	}
	if (int fd = worker.fd.load(); fd >= 0) {
		worker.operation(fd);
	}
	++g.done;
	return nullptr;
}
std::optional<size_t> Grabs::add(int fd) {
	for (size_t slot = 0; slot < MAX_GRABBED; ++slot) {
		int empty = -1;
		if (workers[slot].fd.compare_exchange_strong(empty, fd)) {
			return slot;
		}
	}
	return {};
}
bool Grabs::holding() const {
	if (virtualHeld || workers.back().fd >= 0) {
		return true;
	}
	for (size_t i = 0; i < MAX_GRABBED; ++i) {
		if (workers[i].fd >= 0) {
			return true;
		}
	}
	return false;
}
void Grabs::releaseAll() {
	{
		std::lock_guard lock(mutex);
		fired = true;
	}
	cv.notify_all();
	auto end = Clock::now() + 100ms;
	while (done < workers.size() && Clock::now() < end) {
		std::this_thread::sleep_for(1ms);
	}
}

// OpenFile= supplies a second independent open, at fd 3 for this unit. A dup of the
// keyboard's open would share its device. Never reopen the path with extra privileges.
static Fd takePointerInput() {
	int fd = serviceFiles().pointer;
	if (fd < 0) {
		return {};
	}
	struct stat st{};
	int flags = fcntl(fd, F_GETFL);
	if (flags < 0 || (flags & O_ACCMODE) != O_RDWR || fstat(fd, &st) || !S_ISCHR(st.st_mode) ||
		st.st_rdev != makedev(10, 223)) {
		return {};
	}
	Fd file(fd);
	if (fcntl(fd, F_SETFD, FD_CLOEXEC) || fcntl(fd, F_SETFL, flags | O_NONBLOCK)) {
		return {};
	}
	return file;
}

bool Evdev::keepUinput() {
	pointerInput = takePointerInput();
	struct stat st{};
	if (fstat(STDIN_FILENO, &st) || !S_ISCHR(st.st_mode) || st.st_rdev != makedev(10, 223)) {
		uinput.reset(::open("/dev/uinput", O_CLOEXEC | O_NONBLOCK | O_RDWR));
		return bool(uinput);
	}
	// systemd opened stdin and stdout on the same uinput file description.
	Fd file(fcntl(STDIN_FILENO, F_DUPFD_CLOEXEC, 3));
	Fd null(::open("/dev/null", O_RDWR | O_CLOEXEC));
	int flags = fcntl(file.get(), F_GETFL);
	if (!file || !null || flags < 0 || fcntl(file.get(), F_SETFL, flags | O_NONBLOCK) < 0 ||
		dup2(null.get(), STDIN_FILENO) < 0 || dup2(null.get(), STDOUT_FILENO) < 0) {
		return false;
	}
	uinput = std::move(file);
	return true;
}

std::optional<KeySet> parseBits(std::string_view text, size_t width) {
	if (!width || width > 64) {
		return {};
	}
	KeySet result;
	// sysfs lists the most significant native word first.
	while (!text.empty()) {
		auto at = text.find_first_not_of(" \t\r\n");
		if (at == text.npos) {
			break;
		}
		text.remove_prefix(at);
		uint64_t word = 0;
		auto [end, ec] = std::from_chars(text.data(), text.data() + text.size(), word, 16);
		if (ec != std::errc{} || (width < 64 && word >> width)) {
			return {};
		}
		text.remove_prefix(end - text.data());
		result = (result << width) | KeySet(word);
	}
	return result;
}
namespace {
template <typename T> std::optional<T> number(std::string_view s) {
	T n{};
	auto [end, ec] = std::from_chars(s.data(), s.data() + s.size(), n);
	if (ec != std::errc{} || end != s.data() + s.size()) {
		return {};
	}
	return n;
}
std::optional<uint32_t> inputNumber(std::string_view name) {
	if (!name.starts_with("input")) {
		return {};
	}
	return number<uint32_t>(name.substr(5));
}
std::optional<std::string> firstLine(const fs::path &path) {
	std::ifstream in(path);
	std::string line;
	if (!std::getline(in, line)) {
		return {};
	}
	return line;
}
std::optional<std::string> devNumber(const fs::path &dir) {
	auto id = firstLine(dir / "dev");
	if (!id) {
		return {};
	}
	auto split = id->find(':');
	if (split == std::string::npos || !number<unsigned>(id->substr(0, split)) ||
		!number<unsigned>(id->substr(split + 1))) {
		return {};
	}
	return id;
}
bool otherSeat(const std::string &id) {
	std::ifstream in("/run/udev/data/c" + id);
	for (std::string s; std::getline(in, s);) {
		if (s.starts_with("E:ID_SEAT=")) {
			return s != "E:ID_SEAT=seat0";
		}
	}
	return false;
}
uint64_t lowBits(const KeySet &bits) {
	return (bits & KeySet(UINT64_MAX)).to_ullong();
}
template <size_t N> std::bitset<N> unpack(const unsigned long *words) {
	std::bitset<N> bits;
	constexpr size_t width = sizeof(unsigned long) * 8;
	for (size_t i = 0; i < N; ++i) {
		bits[i] = words[i / width] & (1ul << (i % width));
	}
	return bits;
}
constexpr auto SYS_VIRTUAL_INPUT = "/sys/devices/virtual/input";
std::optional<Found> describe(const fs::path &node, std::optional<uint32_t> own, bool controllers) {
	auto path = fs::path("/sys/class/input") / node.filename();
	std::error_code ec;
	auto dir = fs::canonical(path, ec).parent_path();
	if (ec) {
		return {};
	}
	auto n = inputNumber(dir.filename().string());
	auto id = devNumber(path), name = firstLine(dir / "name");
	if (!n || !id || !name || own == n) {
		return {};
	}
	auto read = [&](auto kind) -> std::optional<KeySet> {
		auto s = firstLine(dir / "capabilities" / kind);
		if (!s) {
			return {};
		}
		return parseBits(*s, sizeof(unsigned long) * 8);
	};
	auto ev = read("ev"), key = read("key"), rel = read("rel"), abs = read("abs");
	if (!ev || !key || !rel || !abs) {
		return {};
	}
	Description d{*name,		 uint32_t(lowBits(*ev)), *key,
				  lowBits(*rel), lowBits(*abs),			 dir.parent_path() == SYS_VIRTUAL_INPUT,
				  otherSeat(*id)};
	auto assessment = assess(d);
	if (controllers ? !isController(d) : (!assessment.keyboard && !assessment.ignored)) {
		return {};
	}
	return Found{*n, node.string(), printable(*name), assessment};
}
// Recheck identity, seat and capabilities on the opened descriptor. An event
// number can be recycled between scanning /sys and opening /dev/input.
std::optional<Description> verify(int fd, uint32_t expected, std::optional<uint32_t> own) {
	struct stat st{};
	if (fstat(fd, &st) || !S_ISCHR(st.st_mode) || own == expected) {
		return {};
	}
	auto id = std::to_string(major(st.st_rdev)) + ":" + std::to_string(minor(st.st_rdev));
	std::error_code ec;
	auto dir = fs::canonical("/sys/dev/char/" + id, ec).parent_path();
	if (ec || inputNumber(dir.filename().string()) != expected) {
		return {};
	}
	unsigned long ev{}, key[KEY_CNT / (sizeof(unsigned long) * 8)]{}, rel[8 / sizeof(unsigned long)]{},
		abs[8 / sizeof(unsigned long)]{};
	if (ioctl(fd, EVIOCGBIT(0, sizeof(ev)), &ev) < 0 || ioctl(fd, EVIOCGBIT(EV_KEY, sizeof(key)), key) < 0 ||
		ioctl(fd, EVIOCGBIT(EV_REL, sizeof(rel)), rel) < 0 ||
		ioctl(fd, EVIOCGBIT(EV_ABS, sizeof(abs)), abs) < 0) {
		return {};
	}
	return Description{{},
					   uint32_t(ev),
					   unpack<KEY_CNT>(key),
					   unpack<64>(rel).to_ullong(),
					   unpack<64>(abs).to_ullong(),
					   dir.parent_path() == SYS_VIRTUAL_INPUT,
					   otherSeat(id)};
}
} // namespace
std::optional<std::vector<Found>> Evdev::scan(bool controllers) {
	std::vector<Found> found;
	std::error_code ec;
	for (fs::directory_iterator it("/dev/input", ec); !ec && it != fs::directory_iterator();
		 it.increment(ec)) {
		auto &node = it->path();
		if (!node.filename().string().starts_with("event")) {
			continue;
		}
		if (auto f = describe(node, own, controllers)) {
			found.push_back(std::move(*f));
		}
	}
	if (ec) {
		return {};
	}
	return found;
}
bool Evdev::watch(bool on) {
	if (!on) {
		inotify.reset();
	} else if (!inotify) {
		Fd fd(inotify_init1(IN_CLOEXEC | IN_NONBLOCK));
		if (!fd ||
			inotify_add_watch(fd.get(), "/dev/input", IN_CREATE | IN_ATTRIB | IN_DELETE | IN_MOVED_TO) < 0) {
			return false;
		}
		inotify = std::move(fd);
	}
	return true;
}
bool Evdev::watchDrain() {
	bool any = false;
	char buf[4096];
	for (int i = 0; i < READS_PER_TURN && read(inotify.get(), buf, sizeof(buf)) > 0; ++i) {
		any = true;
	}
	return any;
}
bool readEvents(int fd, Events &out) {
	input_event events[64];
	for (int i = 0; i < READS_PER_TURN; ++i) {
		ssize_t bytes = read(fd, events, sizeof(events));
		if (bytes < 0 && errno == EINTR) {
			continue;
		}
		if (bytes <= 0) {
			return !bytes || errno == EAGAIN;
		}
		if (bytes % sizeof(input_event)) {
			return false;
		}
		for (size_t j = 0; j < size_t(bytes) / sizeof(input_event); ++j) {
			auto &e = events[j];
			out.push_back({e.type, e.code, e.value});
		}
	}
	return true;
}
bool writeFrame(int fd, std::span<const InputEvent> events) {
	if (events.empty()) {
		return true;
	}
	std::vector<input_event> frame(events.size() + 1);
	for (size_t i = 0; i < events.size(); ++i) {
		frame[i].type = events[i].kind;
		frame[i].code = events[i].code;
		frame[i].value = events[i].value;
	}
	frame.back().type = EV_SYN;
	frame.back().code = SYN_REPORT;
	auto size = frame.size() * sizeof(input_event);
	return write(fd, frame.data(), size) == ssize_t(size);
}
namespace {
class EvKeyboard final : public Keyboard {
	Fd file;
	Grabs &grabs;
	std::optional<size_t> slot;
	unsigned long lights;
	Range volume;

  public:
	EvKeyboard(Fd f, Grabs &g, unsigned long led, Range v)
		: file(std::move(f)), grabs(g), lights(led), volume(v) {}
	~EvKeyboard() override {
		if (!ungrab()) {
			file.reset();
			grabs.remove(*slot);
		}
	}
	int fd() const override { return file.get(); }
	bool read(Events &events) override {
		auto start = events.size();
		bool ok = readEvents(fd(), events);
		for (size_t i = start; i < events.size(); ++i) {
			auto &ev = events[i];
			if (ev.kind == EV_ABS && ev.code == ABS_VOLUME) {
				ev.value = scaleVolume(ev.value, volume.first, volume.second);
			}
		}
		return ok;
	}
	std::optional<KeySet> keysDown() const override {
		unsigned long words[KEY_CNT / (sizeof(unsigned long) * 8)]{};
		if (ioctl(fd(), EVIOCGKEY(sizeof(words)), words) < 0) {
			return {};
		}
		return unpack<KEY_CNT>(words);
	}
	Grab grab() override {
		if (slot) {
			return Grab::Held;
		}
		auto registered = grabs.add(fd());
		if (!registered) {
			return Grab::Error;
		}
		if (ioctl(fd(), EVIOCGRAB, 1) < 0) {
			int error = errno;
			grabs.remove(*registered);
			return error == EBUSY ? Grab::Busy : error == ENODEV ? Grab::Gone : Grab::Error;
		}
		slot = registered;
		return Grab::Held;
	}
	bool ungrab() override {
		if (!slot) {
			return true;
		}
		if (ioctl(fd(), EVIOCGRAB, 0) < 0) {
			return false;
		}
		grabs.remove(*slot);
		slot.reset();
		return true;
	}
	std::optional<uint16_t> leds() const override {
		unsigned long state{};
		if (ioctl(fd(), EVIOCGLED(sizeof(state)), &state) < 0) {
			return {};
		}
		return uint16_t(state);
	}
	bool setLeds(uint16_t state) override {
		Events frame;
		for (auto c : LEDS) {
			if (lights & (1u << c)) {
				frame.push_back({EV_LED, c, bool(state & (1u << c))});
			}
		}
		return writeFrame(fd(), frame);
	}
};
class EvController final : public Controller {
	Fd file;
	std::array<std::optional<Range>, 64> axes;

  public:
	EvController(Fd f, uint64_t abs) : file(std::move(f)) {
		for (int c = 0; c < 64; ++c) {
			if ((abs & (uint64_t{1} << c)) && controllerAxis(c)) {
				input_absinfo info{};
				if (ioctl(fd(), EVIOCGABS(c), &info) >= 0) {
					axes[c].emplace(info.minimum, info.maximum);
				}
			}
		}
	}
	int fd() const override { return file.get(); }
	bool read(Events &events) override { return readEvents(fd(), events); }
	std::optional<Range> axisRange(uint16_t code) const override {
		return code < axes.size() ? axes[code] : std::optional<Range>{};
	}
};
bool virtualAppeared(const fs::path &directory) {
	std::error_code ec;
	for (fs::directory_iterator it(directory, ec); !ec && it != fs::directory_iterator();
		 it.increment(ec)) {
		if (!it->path().filename().string().starts_with("event")) {
			continue;
		}
		if (auto id = devNumber(it->path())) {
			return fs::exists("/run/udev/data/c" + *id, ec);
		}
	}
	return false;
}

class EvPointer final : public VirtualOutput {
	Fd &file;
	Grabs &grabs;
	KeySet down;

  public:
	fs::path directory;
	EvPointer(Fd &f, Grabs &g) : file(f), grabs(g) {}
	~EvPointer() override {
		if (ioctl(file.get(), UI_DEV_DESTROY, 0) < 0) {
			file.reset();
		}
		grabs.setHeldPointer(-1);
	}
	std::optional<bool> appeared() override { return virtualAppeared(directory); }
	bool emitFrame(std::span<const InputEvent> events) override {
		// If a write stalls, destroy this device independently of keyboard recovery.
		for (auto e : events) {
			if (e.kind == EV_KEY && e.value) {
				grabs.setHeldPointer(file.get());
			}
		}
		if (!writeFrame(file.get(), events)) {
			return false;
		}
		for (auto e : events) {
			if (e.kind == EV_KEY) {
				down[e.code] = e.value != 0;
			}
		}
		if (down.none()) {
			grabs.setHeldPointer(-1);
		}
		return true;
	}
};

class EvVirtual final : public VirtualKeyboard {
	Fd file;
	Grabs &grabs;
	Fd &kept;
	Lights lights;
	KeySet down;
	bool takeLeds() {
		Events events;
		if (!readEvents(fd(), events)) {
			return false;
		}
		for (auto e : events) {
			if (e.kind == EV_LED) {
				lights.event(e.code, e.value != 0);
			}
		}
		return true;
	}

  public:
	fs::path directory;
	EvVirtual(Fd f, Grabs &g, Fd &keeper) : file(std::move(f)), grabs(g), kept(keeper) {
		grabs.setVirtual(fd());
	}
	~EvVirtual() override {
		if (ioctl(fd(), UI_DEV_DESTROY, 0) < 0) {
			kept.reset();
			file.reset();
		}
		grabs.setVirtual(-1);
		grabs.setVirtualHeld(false);
	}
	int fd() const override { return file.get(); }
	std::optional<bool> appeared() override {
		return virtualAppeared(directory);
	}
	bool emit(uint16_t code, int value) override {
		InputEvent e{EV_KEY, code, value};
		return emitFrame({&e, 1});
	}
	bool emitFrame(std::span<const InputEvent> events) override {
		// Publish a press before write, and a release only after a full write.
		for (auto e : events) {
			if (e.kind == EV_KEY && e.value == 1) {
				grabs.setVirtualHeld(true);
			}
		}
		if (!writeFrame(fd(), events)) {
			return false;
		}
		for (auto e : events) {
			if (e.kind == EV_KEY) {
				down[e.code] = e.value != 0;
			}
		}
		grabs.setVirtualHeld(down.any());
		return true;
	}
	bool readLeds(std::optional<uint16_t> &change) override {
		if (!takeLeds()) {
			return false;
		}
		change = lights.read();
		return true;
	}
	bool setOwnLeds(uint16_t state) override {
		return takeLeds() && writeFrame(fd(), lights.own(state, LEDS));
	}
};
} // namespace
Probe newProbe() {
	Probe probe(libevdev_new(), libevdev_free);
	if (probe) {
		// A null handler would fall back to libevdev's global logger.
		libevdev_set_device_log_function(
			probe.get(),
			[](const libevdev *, libevdev_log_priority, void *, const char *, int, const char *, const char *,
			   va_list) {},
			LIBEVDEV_LOG_ERROR, nullptr);
	}
	return probe;
}

std::optional<KeyboardCaps> keyboardCaps(const libevdev &probe, const Description &raw) {
	// Retain the kernel masks as a fail-closed check. A library built with
	// older input headers may omit codes that disqualify a mixed device.
	auto matches = [&](unsigned type, const auto &bits) {
		for (unsigned code = 0; code < bits.size(); ++code) {
			if (bool(libevdev_has_event_code(&probe, type, code)) != bits[code]) {
				return false;
			}
		}
		return true;
	};
	if (!libevdev_has_event_type(&probe, EV_KEY) || libevdev_has_event_type(&probe, EV_SW) ||
		!matches(EV_KEY, raw.keys) || !matches(EV_REL, std::bitset<64>(raw.rel)) ||
		!matches(EV_ABS, std::bitset<64>(raw.abs))) {
		return {};
	}
	KeyboardCaps result;
	for (auto code : LEDS) {
		if (libevdev_has_event_code(&probe, EV_LED, code)) {
			result.leds |= 1u << code;
		}
	}
	if (raw.abs & (uint64_t{1} << ABS_VOLUME)) {
		auto *volume = libevdev_get_abs_info(&probe, ABS_VOLUME);
		if (!volume) {
			return {};
		}
		result.volume = {volume->minimum, volume->maximum};
	}
	return result;
}

std::unique_ptr<Keyboard> Evdev::open(const Found &found) {
	Fd fd(::open(found.node.c_str(), O_RDWR | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW));
	if (!fd) {
		return {};
	}
	auto d = verify(fd.get(), found.number, own);
	if (!d || !assess(*d).keyboard) {
		return {};
	}
	// Probe only a verified keyboard on our seat, before the first grab.
	// libevdev borrows the descriptor. Discard its initial state and leave
	// all event reads and loss recovery to the raw, bounded input path.
	auto probe = newProbe();
	// Some versions return a positive errno on queue allocation failure.
	if (!probe || libevdev_set_fd(probe.get(), fd.get()) != 0) {
		return {};
	}
	auto caps = keyboardCaps(*probe, *d);
	if (!caps) {
		return {};
	}
	return std::make_unique<EvKeyboard>(std::move(fd), guard, caps->leds, caps->volume);
}
std::unique_ptr<Controller> Evdev::openController(const Found &found) {
	Fd fd(::open(found.node.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW));
	if (!fd) {
		return {};
	}
	auto d = verify(fd.get(), found.number, own);
	if (!d || !isController(*d)) {
		return {};
	}
	return std::make_unique<EvController>(std::move(fd), d->abs);
}
std::unique_ptr<VirtualOutput> Evdev::createPointer() {
	if (!pointerInput) {
		return {};
	}
	int fd = pointerInput.get();
	// Keep the kernel's absolute-mouse exclusion for joydev. No keyboard bits,
	// extra axes or other buttons belong on this device.
	for (int t : {EV_KEY, EV_ABS}) {
		if (ioctl(fd, UI_SET_EVBIT, t) < 0) {
			return {};
		}
	}
	for (int button : {BTN_LEFT, BTN_RIGHT, BTN_MIDDLE}) {
		if (ioctl(fd, UI_SET_KEYBIT, button) < 0) {
			return {};
		}
	}
	for (int code : {ABS_X, ABS_Y}) {
		uinput_abs_setup axis{};
		axis.code = code;
		axis.absinfo.maximum = POINTER_MAX;
		if (ioctl(fd, UI_ABS_SETUP, &axis) < 0) {
			return {};
		}
	}
	uinput_setup setup{};
	setup.id = {BUS_VIRTUAL, VIRTUAL_VENDOR, POINTER_PRODUCT, 1};
	std::strcpy(setup.name, POINTER_NAME);
	if (ioctl(fd, UI_DEV_SETUP, &setup) < 0 || ioctl(fd, UI_DEV_CREATE, 0) < 0) {
		return {};
	}
	auto device = std::make_unique<EvPointer>(pointerInput, guard);
	char name[64]{};
	if (ioctl(fd, UI_GET_SYSNAME(sizeof(name) - 1), name) < 0 || !inputNumber(name)) {
		return {};
	}
	device->directory = fs::path(SYS_VIRTUAL_INPUT) / name;
	return device;
}
std::unique_ptr<VirtualKeyboard> Evdev::createVirtual() {
	Fd file(uinput ? fcntl(uinput.get(), F_DUPFD_CLOEXEC, 3)
				   : ::open("/dev/uinput", O_CLOEXEC | O_NONBLOCK | O_RDWR));
	if (!file) {
		return {};
	}
	int fd = file.get();
	for (int t : {EV_KEY, EV_REL, EV_ABS, EV_LED, EV_REP}) {
		if (ioctl(fd, UI_SET_EVBIT, t) < 0) {
			return {};
		}
	}
	for (int c = 1; c <= KEY_MAX; ++c) {
		if ((isVirtualKey(c) || isConsumerControl(EV_KEY, c)) && ioctl(fd, UI_SET_KEYBIT, c) < 0) {
			return {};
		}
	}
	for (int c : {REL_HWHEEL, REL_HWHEEL_HI_RES}) {
		if (ioctl(fd, UI_SET_RELBIT, c) < 0) {
			return {};
		}
	}
	for (int c : LEDS) {
		if (ioctl(fd, UI_SET_LEDBIT, c) < 0) {
			return {};
		}
	}
	uinput_abs_setup volume{};
	volume.code = ABS_VOLUME;
	volume.absinfo.maximum = VOLUME_MAX;
	if (ioctl(fd, UI_ABS_SETUP, &volume) < 0) {
		return {};
	}
	uinput_setup setup{};
	setup.id = {BUS_VIRTUAL, VIRTUAL_VENDOR, VIRTUAL_PRODUCT, 1};
	std::strcpy(setup.name, VIRTUAL_NAME);
	if (ioctl(fd, UI_DEV_SETUP, &setup) < 0 || ioctl(fd, UI_DEV_CREATE, 0) < 0) {
		return {};
	}
	auto device = std::make_unique<EvVirtual>(std::move(file), guard, uinput);
	char name[64]{};
	if (ioctl(fd, UI_GET_SYSNAME(sizeof(name) - 1), name) < 0) {
		return {};
	}
	auto n = inputNumber(name);
	if (!n) {
		return {};
	}
	own = n;
	device->directory = fs::path(SYS_VIRTUAL_INPUT) / name;
	return device;
}
} // namespace keyd
