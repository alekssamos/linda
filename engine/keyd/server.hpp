#pragma once
#include "core.hpp"
#include "watchdog.hpp"
#include <condition_variable>
#include <functional>
#include <mutex>

namespace keyd {
struct Process {
	Fd pidfd;
	bool dead = false;
	static Process of(int socket);
	bool ended() const;
};
struct Admitted {
	ConnId id;
	Admission result;
};
struct Sleep {
	bool asleep;
	Fd inhibitor{};
};
using Notice = std::variant<Front, uint32_t, Admitted, Sleep, std::monostate>;
class Notices {
	Fd wake;
	std::mutex mutex;
	std::deque<Notice> queue;

  public:
	Notices();
	int fd() const { return wake.get(); }
	void post(Notice notice);
	std::deque<Notice> drain();
};
using Decide = std::function<Admission(Peer, const Process &)>;
struct Question {
	ConnId conn;
	Peer peer;
	std::shared_ptr<Process> process;
	std::shared_ptr<std::atomic<bool>> gone;
};
class Admitter {
	std::mutex mutex;
	std::condition_variable_any cv;
	std::deque<Question> queue;
	std::jthread worker;

  public:
	Admitter(Notices &notices, Decide decide);
	void ask(Question question);
};
Fd listener(const std::string &path, bool systemd = true);
class Server {
	struct Conn {
		Fd fd;
		std::deque<Packet> backlog;
		std::shared_ptr<Process> process;
		std::shared_ptr<std::atomic<bool>> gone = std::make_shared<std::atomic<bool>>(false);
		explicit Conn(Fd file)
			: fd(std::move(file)), process(std::make_shared<Process>(Process::of(fd.get()))) {}
		~Conn() { *gone = true; }
	};
	Core core;
	Fd socket;
	std::map<ConnId, Conn> conns;
	ConnId nextConn = 1;
	Notices &notices;
	Admitter &admit;
	Progress &progress;
	Notifier notifier;
	std::atomic<bool> stopped{false};
	bool waking = false;

	void wakeWhenTold(Time now);
	void handleNotices(Time now);
	void accept(Time now);
	void receive(ConnId id, Time now);
	void gone(ConnId id, Time now);
	void flush(ConnId id, Time now);
	void carryOut(Time now);

  public:
	Server(Devices &d, Fd fd, Notices &n, Admitter &a, Progress &p, Notifier notify = {})
		: core(d), socket(std::move(fd)), notices(n), admit(a), progress(p), notifier(std::move(notify)) {}
	void stop();
	void run();
	void turn();
};
} // namespace keyd
