"""What the Wayland-session tests share, so that no test file imports another: the children that run
the Wayland route and the owner's X session in the X rig, Linda beside the GTK 4 key probe with the
windows probe plugin, Linda on the Wayland route through the stand-in for linda-keyd, the walk through
the usable page in a browser, and typing into the GTK 3 text fixture.
"""

import contextlib
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import desktopSession
import harness
import keydStandIn
import keysPage as browseKeys
import pytest
from desktopSession import DesktopSession, findField
from keydStandIn import StandIn, code

SESSION_CONFIG = harness.HERE / "fixtures" / "sessionConfig" / "nvda.ini"
KEY_PROBE = harness.HERE / "fixtures" / "apps" / "waylandKeyProbe.py"
#: Seconds from starting Linda to its first words; a start under the rig takes about five.
STARTUP_BOUND = 60.0
#: Seconds Linda has to say what a key asked for.
STEP_BOUND = 5.0
#: Seconds to wait for anything more after what a key was expected to do.
SETTLE = 0.5
#: Seconds Linda has to exit on SIGTERM before it is killed.
EXIT_BOUND = 10.0
#: Seconds the menu window has from PopupMenu to being activated, as the package asks.
ACTIVATION_BOUND = 1.0
#: The title of NVDA's menu window.
MENU_TITLE = "Linda"
#: Typed into a program in every test, and never to be found in Linda's log.
MARKER = "kqzmxjwv"
#: What the kernel source's route logs once the helper holds the keyboard for it.
KERNEL_ROUTE = "Keys come from the kernel through linda-keyd: linda-keyd admitted NVDA and holds the keyboard"
#: The rescue hint, said at the first capture of a run.
HINT = "If typing stops reaching programs, hold Backspace, Escape and Enter together."
LOST = "NVDA has lost the keyboard and takes it again as soon as linda-keyd lets it."
NO_SENDER = "NVDA cannot type into programs here."
#: The owner's own session, results/owner-session.txt of the Wayland work: the variables it has, and
#: those it does not.
OWNER_SESSION = {
	"XDG_SESSION_TYPE": "x11",
	"XDG_CURRENT_DESKTOP": "MATE",
	"DISPLAY": ":0",
	"WAYLAND_DISPLAY": None,
	"LINDA_SESSION_TYPE": None,
	"GAMESCOPE_WAYLAND_DISPLAY": None,
}
#: A Wayland session as Linda is told of it in the X rig, on a desktop with no feed of its own.
WAYLAND = {"LINDA_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": None, "XKB_DEFAULT_LAYOUT": "pl"}
#: Seconds from Linda's start, or the program's, to the page's buffer being built and browse mode's keys
#: captured.
BUFFER_BOUND = 60.0
#: The GTK 3 text fixture's window.
WINDOW_TITLE = "TextFixture"
#: Seconds for the application to insert what was typed and NVDA to compare it.
INSERT_SETTLE = 1.5


def lindaSays(text: str) -> str:
	return text.replace("NVDA", "Linda")


# Children in the X rig: the Wayland route, and the owner's X session.

#: The route in a child, built by createSource, its NVDA keeping every captured press and recording each
#: event. The keys package may not open the X display: Display raises when called from it, and records
#: the call; so does building an X source. The stand-in is the child's own, on a NullSink in the pl
#: layout, unless STAND_IN is None.
ROUTE_CHILD = r"""
import logging, os, sys, tempfile, threading, time
sys.path.insert(0, str(harness.HERE))
import Xlib.display

_display = Xlib.display.Display
opened = []


def guarded(*args, **kwargs):
	caller = sys._getframe(1).f_globals.get("__name__", "")
	if caller.startswith("linuxPlatform.keys"):
		opened.append(caller)
		raise OSError("the keys package is not to open the X display")
	return _display(*args, **kwargs)


Xlib.display.Display = guarded
from keydStandIn import NullSink, StandIn, code
from logHandler import log
from linuxPlatform import displayServer, testHooks
import linuxPlatform.keys as keys
from linuxPlatform.keys import x11

built = []
_x11Init = x11.X11KeySource.__init__


def recordX(self, *args, **kwargs):
	built.append(True)
	_x11Init(self, *args, **kwargs)


x11.X11KeySource.__init__ = recordX


class Lines(logging.Handler):
	def __init__(self):
		super().__init__(logging.DEBUG)
		self.lines = []

	def emit(self, record):
		self.lines.append(record.getMessage())


logged = Lines()
log.addHandler(logged)
log.setLevel(logging.DEBUG)
socketDir = tempfile.mkdtemp(prefix="keyd", dir="/tmp")
path = socketDir + "/socket"
sink = NullSink(layout="pl")
keyboard = None


def standIn(**kwargs):
	global keyboard
	keyboard = StandIn(path, sink=sink, **{**(STAND_IN or {}), **kwargs}).start()
	return keyboard


if STAND_IN is not None:
	standIn()
delivered = []
said = []
keep = lambda event: True


def deliver(event):
	delivered.append(
		{
			"vk": event.vkCode,
			"up": event.isUp,
			"repeat": event.repeat,
			"captured": event.captured,
			"nvda": event.nvdaKeyGrab,
			"reached": event.reachedApplication,
			"text": event.text,
			"t": time.monotonic(),
		}
	)
	if event.isUp or not event.captured:
		return True
	return not keep(event)


testHooks.keydSocketPath = lambda: path


def startRoute(route="auto", waitForKernel=True, consumed=x11.EXTENDED_INSERT | x11.CAPS_LOCK):
	source = keys.createSource(route, said.append)
	source.start(deliver, lambda: "off")
	source.setConsumed(consumed, True)
	if waitForKernel:
		wait(lambda: source.isKernel, 10, "the route did not take the helper's keys")
	time.sleep(0.2)
	return source


def wait(condition, timeout, what):
	deadline = time.monotonic() + timeout
	while not condition():
		assert time.monotonic() < deadline, what
		time.sleep(0.01)


def downs(vk=None):
	return [e for e in delivered if not e["up"] and not e["repeat"] and (vk is None or e["vk"] == vk)]


def admissions():
	return [e[1] for e in keyboard.events if e[1] in ("admitted", "refused")]
"""


def runRouteChild(
	tmp_path: Path,
	code: str,
	*,
	standIn: dict | None = None,
	env: dict | None = None,
	timeout: float = 120,
) -> dict:
	done = harness.runChild(
		tmp_path,
		f"STAND_IN = {standIn!r}\n" + ROUTE_CHILD + code,
		env={**WAYLAND, **(env or {})},
		timeout=timeout,
	)
	assert done.error is None, f"{done.error}\n{done.stderr[-6000:]}"
	return done.value


OWNER_CHILD = r"""
import os, sys
from logHandler import log
import logging
import NVDAHelper  # noqa: F401
import inputCore
from linuxPlatform import displayServer
from linuxPlatform.atspi import typedChars
import linuxPlatform.keys as keys
from linuxPlatform.keys import route

#: The modules of the Wayland session alone, none of which the owner's session imports.
WAYLAND_MODULES = (
	"waylandRoute",
	"waylandEnvironment",
	"atspiCapture",
	"desktopLayout",
	"deliveryWatch",
	"swayLayout",
	"waylandKeymap",
)
lines = []
handler = logging.Handler(logging.DEBUG)
handler.emit = lambda record: lines.append(record.getMessage())
log.addHandler(handler)
log.setLevel(logging.DEBUG)
built = keys.createSource("auto", lambda message: None)
reason = displayServer.reason()
# Started on the rig's own display, which the owner's ":0" is not; the rest of their environment stays.
displayServer._decision.cache_clear()
os.environ["DISPLAY"] = RIG_DISPLAY
started = keys.createSource("auto", lambda message: None)
started.start(lambda event: True)
time.sleep(0.5)
started.stop()
result = {
	"type": f"{type(built).__module__}.{type(built).__qualname__}",
	"startedType": f"{type(started).__module__}.{type(started).__qualname__}",
	"reason": reason,
	"lines": [line for line in lines if line.startswith("Keys ")],
	"watch": hasattr(started, "_watch"),
	"modules": sorted(
		name
		for name in sys.modules
		if name.rsplit(".", 1)[-1] in WAYLAND_MODULES or name.split(".")[0] == "pywayland"
	),
	"layoutCheck": typedChars._layoutCheck is None,
	"layoutMatches": typedChars.layoutMatches(),
	"keyHandlers": sorted(
		getattr(handler, "__qualname__", repr(handler)) for handler in inputCore.decide_handleRawKey.handlers
	),
}
"""


# Linda beside the GTK 4 key probe, with the windows probe plugin.

#: A global plugin that takes commands from files a test writes, and records what NVDA's own code sees,
#: as JSON lines with the monotonic clock every process shares.
PLUGIN = """\
import json
import os
import time

import api
import appModuleHandler
import config
import globalPluginHandler
import globalVars
import gui
import wx
from gui import message
from linuxPlatform import ownGui

DIRECTORY = os.environ.get("LINDA_WINDOWS_PROBE")
PROFILE = "windowsProbe"


def describe(obj):
	if obj is None:
		return None
	return {"name": obj.name, "role": obj.role.name, "processID": obj.processID}


def record(kind, **fields):
	with open(os.path.join(DIRECTORY, "records.jsonl"), "a", encoding="utf-8") as out:
		out.write(json.dumps({"kind": kind, "t": time.monotonic(), **fields}) + "\\n")


def profiles():
	return [profile.name for profile in config.conf.profiles]


def shownWindow(title):
	for window in wx.GetTopLevelWindows():
		if window.IsShown() and window.GetTitle().startswith(title):
			return window
	return None


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def __init__(self):
		super().__init__()
		if not DIRECTORY:
			return
		self.focusAtMenu = None
		appID = os.environ.get("LINDA_WINDOWS_PROBE_APP")
		if appID:
			# A profile the probe's application triggers, which must not switch while NVDA's menu is open.
			appName = appModuleHandler.getAppNameFromProcessID(int(appID))
			if PROFILE not in config.conf.listProfiles():
				config.conf.createProfile(PROFILE)
			config.conf.triggersToProfiles[f"app:{appName}"] = PROFILE
		config.post_configProfileSwitch.register(self.onProfileSwitch)
		tray = gui.mainFrame.sysTrayIcon
		popUp = tray.PopupMenu

		def popupMenu(menu):
			self.focusAtMenu = api.getFocusObject()
			record("popupMenu", focus=describe(self.focusAtMenu), displayKind=ownGui.displayKind())
			try:
				return popUp(menu)
			finally:
				record("popupReturned")

		tray.PopupMenu = popupMenu
		popupSettings = gui.mainFrame.popupSettingsDialog

		def popupSettingsDialog(dialog, *args, **kwargs):
			prevFocus = gui.mainFrame.prevFocus
			record(
				"settingsHandler",
				menuOpen=gui._isNvdaMenuOpen,
				prevFocus=describe(prevFocus),
				prevFocusIsFocusAtMenu=prevFocus is not None and prevFocus is self.focusAtMenu,
				profiles=profiles(),
			)
			return popupSettings(dialog, *args, **kwargs)

		gui.mainFrame.popupSettingsDialog = popupSettingsDialog
		presentAgain = ownGui.presentAgain

		def presentAgainRecorded(window):
			record("presentAgain", title=window.GetTitle())
			presentAgain(window)

		ownGui.presentAgain = presentAgainRecorded
		raiseWindow = ownGui._upstreamRaise

		def raiseRecorded(window):
			record("upstreamRaise", title=window.GetTitle() if isinstance(window, wx.TopLevelWindow) else "")
			raiseWindow(window)

		ownGui._upstreamRaise = raiseRecorded
		self.timer = wx.Timer()
		self.timer.Bind(wx.EVT_TIMER, self.poll)
		self.timer.Start(50)
		record(
			"ready",
			pid=globalVars.appPid,
			displayKind=ownGui.displayKind(),
			keptGtk=ownGui._keptGtk is not None,
		)

	def onProfileSwitch(self, **kwargs):
		record("profileSwitch", profiles=profiles())

	def poll(self, evt):
		commands = os.path.join(DIRECTORY, "commands")
		for name in sorted(os.listdir(commands)):
			path = os.path.join(commands, name)
			with open(path, encoding="utf-8") as source:
				words = json.load(source)
			os.unlink(path)
			# After this handler, so that a command that blocks does not hold the timer.
			wx.CallAfter(self.run, *words)

	def run(self, command, *args):
		getattr(self, "do_" + command)(*args)

	def do_state(self, title=""):
		window = shownWindow(title) if title else None
		record(
			"state",
			focus=describe(api.getFocusObject()),
			foreground=describe(api.getForegroundObject()),
			menuOpen=gui._isNvdaMenuOpen,
			profiles=profiles(),
			shown=window is not None,
			active=window is not None and window.IsActive(),
			topLevels=[w.GetTitle() for w in wx.GetTopLevelWindows() if w.IsShown()],
		)

	def do_menu(self):
		gui.mainFrame.showGui()

	def do_closeMenu(self, title):
		window = shownWindow(title)
		if isinstance(window, wx.Dialog) and window.IsModal():
			window.EndModal(wx.ID_CANCEL)

	def do_settings(self):
		gui.mainFrame.onNVDASettingsCommand(None)

	def do_raise(self, title):
		window = shownWindow(title)
		record("raising", title=title, found=window is not None, active=bool(window and window.IsActive()))
		window.Raise()

	def do_setFocus(self, title):
		window = shownWindow(title)
		record("focusing", title=title, found=window is not None, active=bool(window and window.IsActive()))
		window.SetFocus()

	def do_focusBlocking(self):
		message.MessageDialog.focusBlockingInstances()

	def do_messageBox(self, caption):
		record("messageShown", caption=caption)
		answer = gui.messageBox("The windows probe asks.", caption, wx.OK | wx.CANCEL)
		record("messageAnswered", caption=caption, answer=answer, ok=answer == wx.OK)
"""

#: Prints, as JSON lines, every window activation and deactivation the accessibility bus carries, with
#: the process of the window's application.
LISTENER = """\
import json
import time

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi, GLib


def onEvent(event):
	try:
		processID = event.source.get_process_id()
		name = event.source.get_name()
	except Exception:
		processID, name = 0, ""
	print(json.dumps({"t": time.monotonic(), "type": event.type, "pid": processID, "name": name}), flush=True)


listener = Atspi.EventListener.new(onEvent)
listener.register("window:activate")
listener.register("window:deactivate")
print("ready", flush=True)
GLib.MainLoop().run()
"""


def holdInOrder(texts: tuple[str, ...], spoken: list[str]) -> bool:
	"""Whether each of texts is in a speak record after the one the text before it was in; a tree item
	says its level beside its name, before or after it."""
	records = iter(spoken)
	return all(any(text in record for record in records) for text in texts)


class Lines:
	"""A child process whose standard output is read line by line on a thread of its own."""

	def __init__(self, command: list[str], stderr: Path, env: dict[str, str] | None = None) -> None:
		with open(stderr, "w") as errors:
			self.process = subprocess.Popen(
				command,
				stdout=subprocess.PIPE,
				stderr=errors,
				text=True,
				env={**os.environ, **(env or {})},
			)
		self.lines: list[str] = []
		self._queue: queue.Queue[str] = queue.Queue()
		threading.Thread(target=self._read, daemon=True).start()

	def _read(self) -> None:
		for line in self.process.stdout:
			self.lines.append(line.rstrip("\n"))

	def waitFor(self, predicate: Callable[[str], bool], timeout: float, since: int = 0) -> str:
		deadline = time.monotonic() + timeout
		while time.monotonic() < deadline:
			for line in self.lines[since:]:
				if predicate(line):
					return line
			if self.process.poll() is not None:
				break
			time.sleep(0.05)
		raise AssertionError(
			f"{self.process.args} never printed what was waited for; it printed {self.lines}"
		)

	def stop(self) -> None:
		if self.process.poll() is None:
			self.process.terminate()
			try:
				self.process.wait(5)
			except subprocess.TimeoutExpired:
				self.process.kill()
				self.process.wait()


class Listener(Lines):
	def __init__(self, directory: Path) -> None:
		super().__init__([sys.executable, "-c", LISTENER], directory / "listener.stderr.txt")
		self.waitFor(lambda line: line == "ready", 10)

	def events(self) -> list[dict]:
		return [json.loads(line) for line in self.lines if line.startswith("{")]

	def activation(self, predicate: Callable[[dict], bool], since: float, timeout: float = 5) -> dict:
		"""The first window:activate after since that predicate accepts."""
		deadline = time.monotonic() + timeout
		while True:
			for event in self.events():
				if event["type"] == "window:activate" and event["t"] >= since and predicate(event):
					return event
			assert time.monotonic() < deadline, f"no such activation; the bus carried {self.events()}"
			time.sleep(0.05)


class KeyProbe(Lines):
	"""The GTK 4 key probe, a native Wayland window, once it is active."""

	def __init__(self, directory: Path, name: str = "probe") -> None:
		super().__init__([sys.executable, str(KEY_PROBE)], directory / f"{name}.stderr.txt")
		self.waitFor(lambda line: line == "active", 15)


class Linda:
	"""Linda with the windows probe plugin: commands to it, what it recorded and what it spoke."""

	def __init__(
		self,
		directory: Path,
		*,
		appProcess: int | None = None,
		config: Path = SESSION_CONFIG,
		env: dict[str, str] | None = None,
	) -> None:
		self.directory = directory
		self.probe = directory / "probe"
		(self.probe / "commands").mkdir(parents=True)
		(self.probe / "records.jsonl").touch()
		hooks = directory / "hooks"
		(hooks / "globalPlugins").mkdir(parents=True, exist_ok=True)
		(hooks / "globalPlugins" / "windowsProbe.py").write_text(PLUGIN, encoding="utf-8")
		(hooks / "synthDrivers").symlink_to(harness.HERE / "synthDrivers")
		configDir = directory / "config"
		configDir.mkdir()
		(configDir / "nvda.ini").write_text(config.read_text(encoding="utf-8"), encoding="utf-8")
		env = {"LINDA_TEST_HOOKS_DIR": str(hooks), "LINDA_WINDOWS_PROBE": str(self.probe), **(env or {})}
		if appProcess is not None:
			env["LINDA_WINDOWS_PROBE_APP"] = str(appProcess)
		self.launch = harness.startLauncher(
			directory / "run",
			"-c",
			str(configDir),
			"-f",
			str(directory / "run" / "nvda.log"),
			"--debug-logging",
			env=env,
		)
		self._count = 0
		self.ready = self.waitFor("ready", timeout=STARTUP_BOUND)

	def command(self, *words: str) -> float:
		"""Give the plugin a command; the time it was given."""
		self._count += 1
		path = self.probe / "commands" / f"{self._count:04d}"
		temporary = self.probe / f"command-{self._count:04d}"
		temporary.write_text(json.dumps(words), encoding="utf-8")
		given = time.monotonic()
		temporary.rename(path)
		return given

	def records(self, kind: str | None = None, since: float = 0) -> list[dict]:
		text = (self.probe / "records.jsonl").read_text(encoding="utf-8")
		records = [json.loads(line) for line in text.splitlines() if line.strip()]
		return [r for r in records if (kind is None or r["kind"] == kind) and r["t"] >= since]

	def waitFor(
		self,
		kind: str,
		predicate: Callable[[dict], bool] = lambda record: True,
		since: float = 0,
		timeout: float = 10,
	) -> dict:
		deadline = time.monotonic() + timeout
		while True:
			exited = self.launch.process.poll() is not None
			for record in self.records(kind, since):
				if predicate(record):
					return record
			if exited or time.monotonic() >= deadline:
				raise AssertionError(
					f"no {kind} record as waited for; records: {self.records(since=since)}\n{self.launch.describe()}"
				)
			time.sleep(0.05)

	def state(self, title: str = "") -> dict:
		since = self.command("state", title)
		return self.waitFor("state", since=since)

	def waitForState(self, predicate: Callable[[dict], bool], title: str = "", timeout: float = 10) -> dict:
		deadline = time.monotonic() + timeout
		while True:
			state = self.state(title)
			if predicate(state):
				return state
			assert time.monotonic() < deadline, f"the state never held: {state}\n{self.launch.describe()}"
			time.sleep(0.2)

	def spoken(self) -> list[str]:
		return self.launch.spokenTexts()

	def expect(self, *texts: str, since: int, timeout: float = 5) -> None:
		"""Wait until Linda has spoken a record holding each of texts, in this order, after since."""
		deadline = time.monotonic() + timeout
		while not holdInOrder(texts, self.spoken()[since:]):
			assert self.launch.process.poll() is None and time.monotonic() < deadline, (
				f"Linda did not speak {list(texts)} in order; it spoke {self.spoken()[since:]}\n"
				f"{self.launch.describe()}"
			)
			time.sleep(0.05)

	def stop(self) -> None:
		process = self.launch.process
		if process.poll() is None:
			process.send_signal(signal.SIGTERM)
			try:
				process.wait(EXIT_BOUND)
			except subprocess.TimeoutExpired:
				process.kill()
				process.wait()


class WaylandSession:
	"""The listener, the GTK 4 probe holding the keyboard, and Linda beside it with its focus there."""

	def __init__(self, directory: Path) -> None:
		directory.mkdir(parents=True, exist_ok=True)
		self.directory = directory
		self._children: list[Lines] = []
		self.listener = self.start(Listener(directory))
		self.probe = self.start(KeyProbe(directory))
		self.linda = Linda(directory / "linda", appProcess=self.probe.process.pid)
		self.lindaID = self.linda.ready["pid"]
		assert self.linda.ready["displayKind"] == "wayland", self.linda.ready
		# On a Wayland display the map hook no longer asks gi for Gtk at each map.
		assert self.linda.ready["keptGtk"], self.linda.ready

	def start(self, child: Lines) -> Lines:
		self._children.append(child)
		return child

	def probeHasFocus(self) -> dict:
		"""Wait until Linda's focus is in the probe and the probe's profile is on; Linda's state then."""
		probeID = self.probe.process.pid
		return self.linda.waitForState(
			lambda state: (
				(state["focus"] or {}).get("processID") == probeID and state["profiles"][-1] == "windowsProbe"
			),
			timeout=20,
		)

	def press(self, *chords: str) -> float:
		import waylandKeyboard

		pressed = time.monotonic()
		waylandKeyboard.press(*chords)
		return pressed

	def close(self) -> None:
		self.linda.stop()
		for child in reversed(self._children):
			child.stop()


# Linda on the Wayland route, through the stand-in for linda-keyd.


def assertKernelRouteAlone(log: str) -> None:
	"""Linda's log names the kernel route and nothing of an X display."""
	assert KERNEL_ROUTE in log, log[-6000:]
	named = [line for line in log.splitlines() if "X display" in line]
	assert not named, named


@dataclass
class WaylandLinda:
	"""The rig's compositor with the key probe, a stand-in for linda-keyd on the session's keyboard, and
	Linda once started."""

	desktop: DesktopSession
	keyboard: StandIn
	sink: object
	probe: KeyProbe | None
	directory: Path
	nvda: harness.Launch | None = None

	def start(
		self,
		config: Path = SESSION_CONFIG,
		*,
		plugins: dict[str, str] | None = None,
		env: dict[str, str | None] | None = None,
	) -> harness.Launch:
		"""Start Linda with the stand-in as its helper and the transcript synth, and wait for its words of
		the probe and the hint that it has the keyboard."""
		hooks = self.directory / f"hooks{len(self.desktop._launches)}"
		(hooks / "globalPlugins").mkdir(parents=True)
		(hooks / "synthDrivers").symlink_to(harness.HERE / "synthDrivers")
		for name, text in (plugins or {}).items():
			(hooks / "globalPlugins" / f"{name}.py").write_text(text, encoding="utf-8")
		self.nvda = self.desktop.startNVDA(
			config,
			env={
				"LINDA_TEST_HOOKS_DIR": str(hooks),
				"LINDA_TEST_KEYD_SOCKET": self.keyboard.path,
				# Read by the desktop's layout feed only where no compositor's own feed answers: rig Mutter
				# has no system bus for localed, and sway's feed reads sway.
				"XKB_DEFAULT_LAYOUT": "pl",
				**(env or {}),
			},
		)
		self.desktop.expect(lindaSays(HINT), since=0, timeout=STARTUP_BOUND)
		self.keyboard.waitFor(lambda: self.keyboard.capturing, STEP_BOUND)
		return self.nvda

	def step(self, chord: str, *expected: str, timeout: float = STEP_BOUND) -> int:
		mark = self.desktop.mark()
		self.desktop.press(chord)
		self.desktop.expect(*expected, since=mark, timeout=timeout)
		time.sleep(SETTLE)
		return mark

	def stepHolding(self, chord: str, *fragments: str, timeout: float = STEP_BOUND) -> None:
		"""step, for words that are each somewhere in a record, as a tree item says its level beside its
		name."""
		mark = self.desktop.mark()
		self.desktop.press(chord)
		deadline = time.monotonic() + timeout
		while not holdInOrder(fragments, self.desktop.spokenSince(mark)):
			assert time.monotonic() < deadline, (
				f"Linda did not say {list(fragments)} in order; it spoke {self.desktop.spokenSince(mark)}"
			)
			time.sleep(0.05)
		time.sleep(SETTLE)

	def passedMark(self) -> int:
		return len(self.sink.passed())

	def pressesPassed(self, since: int) -> list[int]:
		"""The evdev codes of the presses Linda passed on to the session since passedMark gave since."""
		return [evdev for evdev, down in self.sink.passed()[since:] if down]

	def answers(self, evdev: int, since: float) -> list[dict]:
		"""What became of each press of evdev the stand-in told Linda of after since: the verdicts Linda
		gave, whether its bound ran out first, and how long a WAIT held it."""
		keyboard = self.keyboard
		events = list(keyboard.events)
		return [
			{
				"seq": seq,
				"t": round(event[0] - since, 3),
				"given": keyboard.given.get(seq),
				"expired": any(e[1] == "expired" and e[2] == seq for e in events),
				"waited": [round(held, 3) for waited, held in keyboard.waits if waited == seq],
			}
			for event in events
			if event[1] == "key" and event[3] == evdev and event[4] == 1 and event[0] >= since
			for seq in (event[2],)
		]

	def probeLines(self) -> int:
		return len(self.probe.lines)

	def given(self, since: int) -> list[str]:
		"""The keys the probe was given since, by its own lines."""
		return [line for line in self.probe.lines[since:] if line.startswith(("pressed ", "released "))]

	def typeMarker(self) -> None:
		"""Type the marker into the probe through Linda and wait until the probe holds it."""
		since = self.probeLines()
		self.desktop.typeText(MARKER)
		self.probe.waitFor(lambda line: line.startswith("text ") and line.endswith(MARKER), STEP_BOUND, since)

	def quit(self) -> None:
		"""Stop Linda as the session's close would, and hold it to a clean exit and log, with the kernel
		route alone in it and nothing typed."""
		nvda = self.nvda
		assert nvda is not None
		nvda.process.terminate()
		nvda.waitForExit(20)
		nvda.assertClean(logNames=("nvda.log",))
		log = nvda.text("nvda.log")
		assertKernelRouteAlone(log)
		harness.assertMarkerAbsent(MARKER, {"nvda.log": log})


@pytest.fixture
def socketDir() -> Iterator[Path]:
	# Under the rig's own /tmp: a path under pytest's directory is too long for a socket.
	directory = Path(tempfile.mkdtemp(prefix="keyd", dir="/tmp"))
	try:
		yield directory
	finally:
		shutil.rmtree(directory, ignore_errors=True)


@contextlib.contextmanager
def waylandLinda(directory: Path, socketDir: Path, *, probe: bool = True) -> Iterator[WaylandLinda]:
	"""The stand-in, the desktop session pressing keys on it, and the key probe unless probe is False;
	Linda is started by the test."""
	harness.requireRig()
	sink = keydStandIn.compositorSink()
	with (
		StandIn(socketDir / "socket", sink=sink) as keyboard,
		DesktopSession(directory / "desktop", standIn=keyboard) as desktop,
	):
		keyProbe = KeyProbe(directory) if probe else None
		try:
			yield WaylandLinda(desktop, keyboard, sink, keyProbe, directory)
		finally:
			desktop.close()
			if keyProbe is not None:
				keyProbe.stop()


# A browser's usable page.

#: The walk through the usable page: each step a chord and the start of what Linda says to it. The
#: letters among them are browse mode's, and the last steps reach the page's end, which only a whole
#: buffer has.
USABLE_WALK = (
	("control+Home", "heading level 1 Welcome"),
	("k", "the news same page link"),
	("k", "the second page link"),
	("h", "News heading level 2"),
	("h", "Contact heading level 2"),
	("shift+h", "News heading level 2"),
	("control+End", "Write to us."),
	("shift+h", "Contact heading level 2"),
)


def sessionName() -> str:
	"""The rig's session as the gate names it."""
	return harness.rigSession() + ("-xwayland" if harness.rigHasXwayland() else "")


def processNamed(name: str) -> list[int]:
	found = []
	for entry in os.scandir("/proc"):
		try:
			if entry.name.isdecimal() and Path(entry.path, "comm").read_text().strip() == name:
				found.append(int(entry.name))
		except OSError:
			continue
	return found


def waitForTheWholePage(session: WaylandLinda, top: tuple[str, str]) -> None:
	"""Press the walk's first chord until Linda says what it says at the page's top: a buffer rendered
	while the browser was still exposing the page can read it as one line, its heading without its
	level, until the browser's changes come in."""
	chord, said = top
	deadline = time.monotonic() + BUFFER_BOUND / 4
	while True:
		mark = session.desktop.mark()
		session.desktop.press(chord, gap=browseKeys.SETTLE * 2)
		spoken = session.desktop.spokenSince(mark)
		if any(said in text for text in spoken):
			return
		assert time.monotonic() < deadline, f"the page's top was never read as {said!r}: {spoken}"


def lettersKept(session: WaylandLinda, walk: tuple[tuple[str, str], ...]) -> None:
	"""Walk the page, each step's words anywhere in what Linda says to it; no letter of a step reaches
	the session."""
	for chord, said in walk:
		passed = session.passedMark()
		pressed = time.monotonic()
		session.stepHolding(chord, said, timeout=browseKeys.BUFFER_BOUND / 4)
		letter = chord.rsplit("+", 1)[-1]
		if len(letter) == 1:
			assert code(letter) not in session.pressesPassed(passed), (
				chord,
				session.sink.passed()[passed:],
				session.answers(code(letter), pressed),
			)


# The GTK 3 text fixture.


def typeInto(keyboard: StandIn, name: str, text: str) -> None:
	field = findField(WINDOW_TITLE, name)
	assert desktopSession._atspi().Component.grab_focus(field)
	time.sleep(0.5)
	keyboard.type(text)
	time.sleep(INSERT_SETTLE)
