#include "evdev.hpp"
#include "session.hpp"
#include <csignal>
#include <cstdio>
#include <dbus/dbus.h>
#include <sys/prctl.h>

int main(int argc, char **argv) {
	using namespace keyd;
	// Never unwind or dump input buffers on a worker failure. Exiting also
	// closes every grab and the virtual keyboard even if a driver is wedged.
	std::set_terminate([] { _exit(1); });
	signal(SIGPIPE, SIG_IGN);
	if (prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) < 0) {
		log("cannot disable kernel dumps");
	}
	if (argc > 1 && std::string_view(argv[1]) == "--version") {
		std::puts("linda-keyd 0.1.0");
		return 0;
	}
	if (!getuid() || !geteuid()) {
		log("linda-keyd runs as a system user of its own, with access to the input devices, never as root");
		return 1;
	}
	if (!dbus_threads_init_default()) {
		return 1;
	}
	auto fd = listener(SOCKET_PATH);
	if (!fd) {
		log("cannot open the listening socket");
		return 1;
	}
	Evdev devices;
	if (!devices.keepUinput()) {
		log("cannot open /dev/uinput");
	}
	Notices notices;
	Progress progress;
	Admitter admission(notices, admitProcess);
	auto watchdog = startWatchdog(progress, devices.guard, [] { _exit(70); });
	Server server(devices, std::move(fd), notices, admission, progress, Notifier::fromEnv());
	// These watchers live until the process exits, as do the notice queue
	// and all device owners. No watcher runs on an input or watchdog thread.
	std::thread(watchFront, std::ref(notices)).detach();
	std::thread(watchSleep, std::ref(notices)).detach();
	std::thread(watchConsole, std::ref(notices)).detach();
	log("listening on /run/linda-keyd/socket");
	server.run();
	_exit(0);
}
