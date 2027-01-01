#pragma once
#include "server.hpp"

namespace keyd {
struct Session {
	std::string id;
	uint32_t uid;
	std::string seat;
	bool active, remote;
	std::string kind;
};
struct Login {
	virtual ~Login() = default;
	virtual std::optional<std::string> sessionOf(uint32_t pid) = 0;
	virtual std::optional<std::string> displayOf(uint32_t uid) = 0;
	virtual Session session(const std::string &path) = 0;
	virtual Front front() = 0;
	virtual std::optional<std::string> frontPath() = 0;
	virtual bool authorized(Peer peer, uint64_t start, int pidfd) = 0;
};
struct Group {
	std::optional<std::string> unit, sandbox;
};
Group groups(std::string_view text);
std::optional<uint32_t> parseConsole(std::string_view text);
std::optional<uint64_t> startTime(std::string_view stat);
using ReadProc = std::function<std::optional<std::string>(uint32_t, std::string_view)>;
ReadProc boundedRead(ReadProc read);
Admission admit(Login &login, Peer peer, const Process &process, const ReadProc &read);
Admission admitProcess(Peer peer, const Process &process);
void watchFront(Notices &notices);
void watchSleep(Notices &notices);
void watchConsole(Notices &notices);
} // namespace keyd
