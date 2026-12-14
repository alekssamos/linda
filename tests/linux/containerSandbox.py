"""A command run as a container runs it, for tests of programs NVDA reads in a sandbox: with a runtime
directory of its own, as pressure-vessel gives Steam's programs; with its accessibility bus reached
through xdg-dbus-proxy and Flatpak's filter; or both, as Flatpak runs a program.
"""

import os
import shlex
import subprocess
import tempfile
from pathlib import Path

#: Flatpak 1.18's filter on the accessibility bus (flatpak_run_add_a11y_dbus_args in
#: common/flatpak-run-dbus.c), which limits what the program may call on the bus, not what is called
#: on it.
FLATPAK_A11Y_FILTER = (
	"--filter",
	"--sloppy-names",
	"--broadcast=org.a11y.atspi.Registry=org.a11y.atspi.Registry.EventListenerRegistered@/org/a11y/atspi/registry",
	"--broadcast=org.a11y.atspi.Registry=org.a11y.atspi.Registry.EventListenerDeregistered@/org/a11y/atspi/registry",
	"--call=org.a11y.atspi.Registry=org.a11y.atspi.Socket.Embed@/org/a11y/atspi/accessible/root",
	"--call=org.a11y.atspi.Registry=org.a11y.atspi.Socket.Unembed@/org/a11y/atspi/accessible/root",
	"--call=org.a11y.atspi.Registry=org.a11y.atspi.Registry.GetRegisteredEvents@/org/a11y/atspi/registry",
	"--call=org.a11y.atspi.Registry=org.a11y.atspi.DeviceEventController.GetKeystrokeListeners@/org/a11y/atspi/registry/deviceeventcontroller",
	"--call=org.a11y.atspi.Registry=org.a11y.atspi.DeviceEventController.GetDeviceEventListeners@/org/a11y/atspi/registry/deviceeventcontroller",
	"--call=org.a11y.atspi.Registry=org.a11y.atspi.DeviceEventController.NotifyListenersSync@/org/a11y/atspi/registry/deviceeventcontroller",
	"--call=org.a11y.atspi.Registry=org.a11y.atspi.DeviceEventController.NotifyListenersAsync@/org/a11y/atspi/registry/deviceeventcontroller",
)
#: Seconds the proxy has to make its socket.
PROXY_BOUND = 10.0


def _a11yBusSocket() -> Path:
	"""The path of the accessibility bus's socket, as its launcher gives it."""
	reply = subprocess.run(
		[
			"dbus-send",
			"--session",
			"--print-reply=literal",
			"--dest=org.a11y.Bus",
			"/org/a11y/bus",
			"org.a11y.Bus.GetAddress",
		],
		capture_output=True,
		text=True,
		check=True,
	)
	address = reply.stdout.strip()
	assert address.startswith("unix:path="), address
	return Path(address.removeprefix("unix:path=").split(",")[0])


def sandboxed(command: list[str], *, privateRuntime: bool, proxied: bool) -> list[str]:
	"""command run as a container runs it: with a runtime directory of its own that holds only the
	accessibility bus's socket, as pressure-vessel gives Steam's programs; with its accessibility bus
	reached through xdg-dbus-proxy and Flatpak's filter; or both, as Flatpak runs a program."""
	runtime = Path(os.environ["XDG_RUNTIME_DIR"])
	busSocket = _a11yBusSocket()
	wrapped = ["bwrap", "--die-with-parent", "--dev-bind", "/", "/"]
	if privateRuntime:
		assert busSocket.is_relative_to(runtime), busSocket
		wrapped += ["--tmpfs", str(runtime), "--bind", str(busSocket.parent), str(busSocket.parent)]
	if not proxied:
		return [*wrapped, "--", *command]
	# Under the rig's own /tmp, outside the private runtime directory, as Flatpak binds the proxy's
	# socket in from outside; a path under the test's directory is too long for a socket.
	proxySocket = Path(tempfile.mkdtemp(prefix="a11y-bus-proxy-")) / "bus"
	wrapped += ["--setenv", "AT_SPI_BUS_ADDRESS", f"unix:path={proxySocket}"]
	proxy = shlex.join(["xdg-dbus-proxy", f"unix:path={busSocket}", str(proxySocket), *FLATPAK_A11Y_FILTER])
	# One process group, so that the session's close stops the proxy with the browser, and the browser
	# is started only once the proxy listens, as Flatpak waits for it.
	script = (
		f"{proxy} & "
		f"for _ in $(seq {int(PROXY_BOUND * 20)}); do [ -S {shlex.quote(str(proxySocket))} ] && break; sleep 0.05; done; "
		f"exec {shlex.join([*wrapped, '--', *command])}"
	)
	return ["sh", "-c", script]
