// The X11 AT_SPI_BUS root property takes only setup, InternAtom and
// GetProperty. Keep the whole exchange under one deadline, including an X
// server which accepts connections but never completes protocol setup.
#include "local.hpp"

#include <charconv>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/utsname.h>
#include <unistd.h>

namespace mirror::detail::x11 {
namespace {
constexpr std::string_view COOKIE = "MIT-MAGIC-COOKIE-1";
constexpr uint32_t ATOM_STRING = 31;
constexpr size_t MAX_REPLY = 1 << 20;
constexpr size_t MAX_AUTHORITY = 4 << 20;

template <class T> bool decimal(std::string_view value, T& out) {
	if (value.empty()) return false;
	auto end = value.data() + value.size();
	auto parsed = std::from_chars(value.data(), end, out);
	return parsed.ec == std::errc{} && parsed.ptr == end;
}

bool readField(std::string_view& data, std::string_view& value) {
	if (data.size() < 2) return false;
	size_t count = (static_cast<uint8_t>(data[0]) << 8) | static_cast<uint8_t>(data[1]);
	data.remove_prefix(2);
	if (count > data.size()) return false;
	value = data.substr(0, count);
	data.remove_prefix(count);
	return true;
}

// The home directory may be on a slow filesystem. Work on a pool thread,
// sharing no stack state with the caller if its deadline expires.
void readFile(GTask* task, gpointer, gpointer data, GCancellable* cancel) noexcept {
	int fd = open(static_cast<const char*>(data), O_RDONLY | O_CLOEXEC | O_NONBLOCK);
	struct stat st{};
	GBytes* bytes = nullptr;
	if (fd >= 0 && fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_size > 0 &&
		static_cast<uint64_t>(st.st_size) <= MAX_AUTHORITY) {
		auto size = static_cast<size_t>(st.st_size);
		auto buffer = static_cast<char*>(g_malloc(size));
		size_t used = 0;
		while (used < size && !g_cancellable_is_cancelled(cancel)) {
			auto got = read(fd, buffer + used, size - used);
			if (got < 0 && errno == EINTR) continue;
			if (got <= 0) break;
			used += static_cast<size_t>(got);
		}
		bytes = g_bytes_new_take(buffer, used);
	}
	if (fd >= 0) close(fd);
	g_task_return_pointer(task, bytes, [](gpointer p) {
		if (p) g_bytes_unref(static_cast<GBytes*>(p));
	});
}

std::optional<std::string> authority(Attempt& attempt, uint32_t number) {
	std::string file;
	if (auto path = std::getenv("XAUTHORITY"); path && *path)
		file = path;
	else if (auto home = std::getenv("HOME"))
		file = std::string(home) + "/.Xauthority";
	else
		return {};
	auto task = own(g_task_new(nullptr, attempt.token(), Attempt::ready, &attempt));
	g_task_set_task_data(task.get(), g_strdup(file.c_str()), g_free);
	g_task_set_return_on_cancel(task.get(), true);
	g_task_run_in_thread(task.get(), readFile);
	auto result = attempt.wait();
	std::unique_ptr<GBytes, decltype(&g_bytes_unref)> bytes(
		static_cast<GBytes*>(g_task_propagate_pointer(G_TASK(result.get()), nullptr)), g_bytes_unref);
	attempt.remaining();
	utsname host{};
	if (!bytes || uname(&host) != 0) return {};
	gsize size;
	auto* data = static_cast<const char*>(g_bytes_get_data(bytes.get(), &size));
	return cookie({data, size}, host.nodename, number);
}

[[noreturn]] void malformed(std::string what) {
	throw Error("refused: the X server " + what, FailureKind::Refused);
}

using Bytes = std::vector<uint8_t>;

uint16_t u16(const Bytes& data, size_t i) {
	if (i >= data.size() || data.size() - i < 2) malformed("sent a short reply");
	return static_cast<uint16_t>(data[i] | (data[i + 1] << 8));
}
uint32_t u32(const Bytes& data, size_t i) {
	return u16(data, i) | (static_cast<uint32_t>(u16(data, i + 2)) << 16);
}
void append16(Bytes& data, uint16_t n) {
	data.push_back(static_cast<uint8_t>(n));
	data.push_back(static_cast<uint8_t>(n >> 8));
}
void append32(Bytes& data, uint32_t n) {
	append16(data, static_cast<uint16_t>(n));
	append16(data, static_cast<uint16_t>(n >> 16));
}
size_t paddedSize(size_t len) {
	return (len + 3) & ~size_t{3};
}
void padded(Bytes& data, std::string_view field) {
	data.insert(data.end(), field.begin(), field.end());
	data.resize(paddedSize(data.size()));
}

uint32_t rootWindow(const Bytes& setup, size_t screen) {
	if (setup.size() < 32 || screen >= setup[20]) malformed("sent no such screen");
	size_t at = 32 + paddedSize(u16(setup, 16)) + 8 * setup[21];
	for (size_t s = 0; s < screen; ++s) {
		if (at >= setup.size() || setup.size() - at < 40) malformed("sent a short screen");
		auto depths = setup[at + 39];
		at += 40;
		for (size_t depth = 0; depth < depths; ++depth)
			at += 8 + 24 * u16(setup, at + 2);
	}
	return u32(setup, at);
}

struct Channel {
	Attempt& attempt;
	GSocket* socket;
	void transfer(Bytes& bytes, size_t offset, bool writing) const {
		while (offset < bytes.size()) {
			GError* error = nullptr;
			if (!g_socket_condition_timed_wait(
					socket, writing ? G_IO_OUT : G_IO_IN, attempt.remaining(), attempt.token(), &error))
				attempt.fail(error);
			char* buf = reinterpret_cast<char*>(bytes.data() + offset);
			auto remaining = bytes.size() - offset;
			auto n = writing ? g_socket_send(socket, buf, remaining, attempt.token(), &error)
							 : g_socket_receive(socket, buf, remaining, attempt.token(), &error);
			if (n < 0 && g_error_matches(error, G_IO_ERROR, G_IO_ERROR_WOULD_BLOCK)) {
				g_error_free(error);
				continue;
			}
			if (n <= 0) attempt.fail(error);
			offset += static_cast<size_t>(n);
		}
	}
	void send(Bytes data) const { transfer(data, 0, true); }
	Bytes read(size_t len) const {
		Bytes result(len);
		transfer(result, 0, false);
		return result;
	}
	Bytes reply(uint16_t sequence) const {
		for (;;) {
			auto r = read(32);
			if (!r[0])
				malformed(
					"answered request " + std::to_string(sequence) + " with error " + std::to_string(r[1]));
			// Skip unsolicited events. GenericEvent has additional data.
			if (r[0] != 1 && (r[0] & 0x7f) != 35) continue;
			auto words = u32(r, 4);
			if (words > MAX_REPLY / 4) malformed("sent a reply too long to read");
			r.resize(32 + 4 * words);
			transfer(r, 32, false);
			if (r[0] != 1) continue;
			if (u16(r, 2) != sequence) malformed("sent a reply out of order");
			return r;
		}
	}
};
} // namespace

std::optional<Display> parseDisplay(std::string_view input) {
	if (input.starts_with("unix:"))
		input.remove_prefix(5);
	else if (input.starts_with(':'))
		input.remove_prefix(1);
	else
		return {};
	Display result;
	auto dot = input.find('.');
	if (!decimal(input.substr(0, dot), result.number)) return {};
	if (dot != input.npos && !decimal(input.substr(dot + 1), result.screen)) return {};
	return result;
}

std::optional<std::string> cookie(std::string_view file, std::string_view host, uint32_t number) {
	auto display = std::to_string(number);
	while (file.size() >= 2) {
		unsigned family = (static_cast<uint8_t>(file[0]) << 8) | static_cast<uint8_t>(file[1]);
		file.remove_prefix(2);
		std::string_view address, selector, name, data;
		if (!readField(file, address) || !readField(file, selector) || !readField(file, name) ||
			!readField(file, data))
			break;
		if ((family == 65535 || (family == 256 && address == host)) &&
			(selector.empty() || selector == display) && name == COOKIE)
			return std::string(data);
	}
	return {};
}

std::optional<std::string> exchange(
	Attempt& attempt, GSocket* socket, std::optional<std::string> auth, size_t screen) {
	g_socket_set_blocking(socket, false);
	Channel channel{attempt, socket};
	Bytes request{'l', 0, 11, 0, 0, 0};
	if (auth && auth->size() > UINT16_MAX) throw Error("oversized X11 cookie", FailureKind::Refused);
	append16(request, auth ? COOKIE.size() : 0);
	append16(request, auth ? static_cast<uint16_t>(auth->size()) : 0);
	append16(request, 0);
	if (auth) {
		padded(request, COOKIE);
		padded(request, *auth);
	}
	channel.send(std::move(request));
	auto header = channel.read(8);
	auto setup = channel.read(4 * u16(header, 6));
	if (header[0] != 1) {
		std::string reason(setup.begin(), setup.begin() + std::min<size_t>(header[1], setup.size()));
		reason.erase(reason.find_last_not_of(" \r\n\t") + 1);
		malformed("refused the connection: " + reason);
	}
	auto root = rootWindow(setup, screen);
	Bytes intern{16, 1, 5, 0, 10, 0, 0, 0};
	padded(intern, "AT_SPI_BUS");
	channel.send(std::move(intern));
	auto atom = u32(channel.reply(1), 8);
	if (!atom) return {};
	Bytes get{20, 0, 6, 0};
	for (uint32_t word : {root, atom, ATOM_STRING, 0u, 4096u})
		append32(get, word);
	channel.send(std::move(get));
	auto r = channel.reply(2);
	if (r[1] != 8 || u32(r, 8) != ATOM_STRING) return {};
	auto length = u32(r, 16);
	if (length > r.size() - 32) malformed("sent a short property");
	while (length && !r[31 + length])
		--length;
	if (!length) return {};
	return std::string(reinterpret_cast<const char*>(r.data() + 32), length);
}

std::optional<std::string> rootProperty(std::string_view input, Milliseconds limit, GCancellable* cancel) {
	auto display = parseDisplay(input);
	if (!display) throw Error("refused: DISPLAY is not a local display", FailureKind::Refused);
	Attempt attempt(limit, cancel, "reading the X server's root window");
	UnixAddress address{"/tmp/.X11-unix/X" + std::to_string(display->number), true, {}};
	auto connection = own<GSocketConnection>(nullptr);
	try {
		connection = attempt.connect(address);
	} catch (const Error& e) {
		if (e.failure.kind != FailureKind::Connection) throw;
		address.abstract = false;
		connection = attempt.connect(address);
	}
	return exchange(attempt, g_socket_connection_get_socket(connection.get()),
		authority(attempt, display->number), display->screen);
}

} // namespace mirror::detail::x11
