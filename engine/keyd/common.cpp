#include "common.hpp"
#include <cerrno>
#include <cstdlib>
#include <cstring>
#include <poll.h>
#include <sys/socket.h>

namespace keyd {
ServiceFiles serviceFiles() {
	auto variable = [](const char *name) {
		const char *value = std::getenv(name);
		return std::string_view(value ? value : "");
	};
	if (variable("LISTEN_PID") != std::to_string(getpid())) {
		return {};
	}
	// OpenFile= uses the socket activation API too. Only the specifically named descriptor
	// may be the pointer. Preserve legacy activation with a single unnamed listening socket.
	auto count = variable("LISTEN_FDS");
	auto names = variable("LISTEN_FDNAMES");
	constexpr std::string_view pointerName = "linda-pointer";
	if (count == "1") {
		return names == pointerName ? ServiceFiles{-1, 3} : ServiceFiles{3, -1};
	}
	if (count == "2") {
		auto split = names.find(':');
		if (split != names.npos && names.find(':', split + 1) == names.npos) {
			bool first = names.substr(0, split) == pointerName;
			bool second = names.substr(split + 1) == pointerName;
			if (first != second) {
				return first ? ServiceFiles{4, 3} : ServiceFiles{3, 4};
			}
		}
	}
	return {};
}

bool Log::writeNow(std::string_view text) noexcept {
	ssize_t n = send(fd, text.data(), text.size(), MSG_NOSIGNAL | MSG_DONTWAIT);
	if (n < 0 && errno == ENOTSOCK) {
		pollfd p{fd, POLLOUT, 0};
		if (poll(&p, 1, 0) == 1 && (p.revents & POLLOUT)) {
			n = write(fd, text.data(), text.size());
		}
	}
	if (n >= 0 && size_t(n) < text.size()) {
		cut = true;
	}
	return n >= 0 && size_t(n) == text.size();
}
void Log::line(std::string_view text) noexcept {
	if (cut) {
		if (!writeNow("\n")) {
			return;
		}
		cut = false;
	}
	constexpr std::string_view prefix = "linda-keyd: ";
	char line[512];
	size_t n = std::min(text.size(), sizeof(line) - prefix.size() - 1);
	std::memcpy(line, prefix.data(), prefix.size());
	if (n) {
		std::memcpy(line + prefix.size(), text.data(), n);
	}
	line[prefix.size() + n] = '\n';
	writeNow(std::string_view(line, prefix.size() + n + 1));
}
void log(std::string_view text) noexcept {
	static Log out(STDERR_FILENO);
	out.line(text);
}
std::string printable(std::string_view input) {
	std::string result;
	for (size_t i = 0, n = 0; i < input.size() && n < 160; ++n) {
		auto c = static_cast<uint8_t>(input[i]);
		size_t width = c < 0x80 ? 1 : c < 0xc2 ? 0 : c <= 0xdf ? 2 : c <= 0xef ? 3 : c <= 0xf4 ? 4 : 0;
		bool valid = width && i + width <= input.size();
		for (size_t j = 1; valid && j < width; ++j) {
			valid = (input[i + j] & 0xc0) == 0x80;
		}
		if (valid && width > 1) {
			auto b = static_cast<uint8_t>(input[i + 1]);
			valid = !(c == 0xe0 && b < 0xa0) && !(c == 0xed && b >= 0xa0) && !(c == 0xf0 && b < 0x90) &&
					!(c == 0xf4 && b >= 0x90);
		}
		if (!valid || c < 0x20 || c == 0x7f || (c == 0xc2 && static_cast<uint8_t>(input[i + 1]) < 0xa0)) {
			result += '?';
		} else {
			result += input.substr(i, width);
		}
		i += valid ? width : 1;
	}
	return result;
}
} // namespace keyd
