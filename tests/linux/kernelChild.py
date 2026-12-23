"""The kernel key source in a child, behind the route NVDA uses, with keydStandIn standing in for
linda-keyd, as the kernel key tests and those of other files that hold it to the X route run it, so that
no test file imports another.
"""

import shutil
import tempfile
import threading
import time
from pathlib import Path

import harness
from desktopSession import DesktopSession
from keydStandIn import StandIn

#: What NVDA says after the emergency chord.
LET_GO_MESSAGE = (
	"NVDA has let go of the keyboard, and now reads keys from the X display. "
	"Use the command to take the keyboard back when you want it to take them again"
)

#: The kernel key source in a child, behind the route NVDA uses, and a window of the child's own that
#: records each key the X display gives it. Its NVDA keeps every captured press, unless keep says
#: otherwise, and records each event as it comes. The stand-in is the child's own unless SOCKET names
#: one the test runs.
KERNEL_CHILD = r"""
import os, sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, str(harness.HERE))
from Xlib import X, XK, Xatom, display
from keydStandIn import StandIn, code, virtualKeyboardName
from linuxPlatform.keys import route, x11

if SOCKET is None:
	socketDir = tempfile.mkdtemp(prefix="keyd", dir="/tmp")
	path = socketDir + "/socket"
	keyboard = StandIn(path, **STAND_IN).start()
else:
	path = SOCKET
	keyboard = None
delivered = []
said = []
keep = lambda event: True


def deliver(event):
	delivered.append(
		{
			"vk": event.vkCode,
			"up": event.isUp,
			"repeat": event.repeat,
			"reached": event.reachedApplication,
			"captured": event.captured,
			"nvda": event.nvdaKeyGrab,
			"injected": event.injected,
			"text": event.text,
			"t": time.monotonic(),
		}
	)
	if event.isUp or not event.captured:
		return True
	return not keep(event)


mode = {"now": "off"}
app = display.Display()
root = app.screen().root
pidAtom = app.intern_atom("_NET_WM_PID")


def makeWindow():
	window = root.create_window(
		0, 0, 200, 200, 0, app.screen().root_depth, event_mask=X.KeyPressMask | X.KeyReleaseMask
	)
	window.change_property(pidAtom, Xatom.CARDINAL, 32, [1])
	window.map()
	app.sync()
	time.sleep(0.3)
	window.set_input_focus(X.RevertToParent, X.CurrentTime)
	app.sync()
	time.sleep(0.2)
	return window


def focusDocument():
	# Marco may have focused a second window when it was mapped. Start the focus round trip
	# on the document so its browse-mode grabs belong to the right window.
	window.set_input_focus(X.RevertToParent, X.CurrentTime)
	app.sync()
	assert app.get_input_focus().focus == window


def windowKeys():
	keys = []
	while app.pending_events():
		event = app.next_event()
		if event.type in (X.KeyPress, X.KeyRelease):
			keys.append([event.detail - 8, event.type == X.KeyPress])
	return keys


def presses(vk=None):
	return [e for e in delivered if not e["up"] and not e["repeat"] and (vk is None or e["vk"] == vk)]


def startSource(routeName="auto", consumed=x11.EXTENDED_INSERT | x11.CAPS_LOCK, waitForKernel=True):
	source = route.RoutedKeySource(routeName, path, said.append, virtualKeyboardName())
	source.start(deliver, lambda: mode["now"])
	source.setConsumed(consumed, True)
	if routeName != "x11" and waitForKernel:
		# Keys come from X until the helper holds the keyboard.
		deadline = time.monotonic() + 10
		while not source.isKernel and time.monotonic() < deadline:
			time.sleep(0.02)
	time.sleep(0.3)
	return source


def signal(name):
	(Path(FLAGS) / name).touch()


def awaitSignal(name, timeout=60):
	deadline = time.monotonic() + timeout
	while not (Path(FLAGS) / name).exists():
		assert time.monotonic() < deadline, f"no {name} from the test"
		time.sleep(0.01)


window = makeWindow()
windowKeys()
"""


def runKernelChild(tmp_path: Path, code: str, standIn: dict | None = None, timeout: float = 90) -> dict:
	"""Run code after KERNEL_CHILD, with the stand-in in the child."""
	with DesktopSession(tmp_path / "desktop", windowManager=False):
		done = harness.runChild(
			tmp_path,
			f"STAND_IN = {standIn or {}!r}\nSOCKET = None\nFLAGS = None\n" + KERNEL_CHILD + code,
			timeout=timeout,
		)
	assert done.error is None, f"{done.error}\n{done.stderr[-6000:]}"
	return done.value


def runBesideStandIn(tmp_path: Path, code: str, drive, standIn: dict | None = None) -> dict:
	"""Run code after KERNEL_CHILD with the stand-in in this process, so that whatever loads the child
	holds up only the client, as the helper is a process of its own. drive(standIn, signal, awaitSignal)
	presses the keys; the child and it wait for each other through flag files."""
	socketDir = Path(tempfile.mkdtemp(prefix="keyd", dir="/tmp"))
	flags = tmp_path / "flags"
	flags.mkdir()

	def signal(name: str) -> None:
		(flags / name).touch()

	def awaitSignal(name: str, timeout: float = 60) -> None:
		deadline = time.monotonic() + timeout
		while not (flags / name).exists():
			assert time.monotonic() < deadline, f"no {name} from the child"
			assert child.is_alive(), "the child ended"
			time.sleep(0.01)

	outcome = {}
	try:
		with (
			DesktopSession(tmp_path / "desktop", windowManager=False),
			StandIn(socketDir / "socket", **(standIn or {})) as keyboard,
		):
			prelude = f"STAND_IN = None\nSOCKET = {str(socketDir / 'socket')!r}\nFLAGS = {str(flags)!r}\n"
			child = threading.Thread(
				target=lambda: outcome.update(
					done=harness.runChild(tmp_path, prelude + KERNEL_CHILD + code, timeout=120)
				)
			)
			child.start()
			try:
				drive(keyboard, signal, awaitSignal)
			finally:
				signal("done")
				child.join(180)
	finally:
		shutil.rmtree(socketDir, ignore_errors=True)
	done = outcome["done"]
	assert done.error is None, f"{done.error}\n{done.stderr[-6000:]}"
	return done.value
