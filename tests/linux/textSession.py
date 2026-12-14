"""The text fixture, tests/linux/fixtures/apps/textapp.py, in one toolkit with NVDA reading it, and NVDA's
caret, review and say all scripts run as their keys would: from keys pressed on the rig's display when
Linda has a key source, and without one by a test plugin that runs each script as that key would.
"""

import time
from pathlib import Path

import desktopSession
import harness
from desktopSession import DesktopSession

BOOT_CONFIG = harness.HERE / "fixtures" / "bootConfig" / "nvda.ini"
#: Whether NVDA reads keys from the X server, so that a key pressed on the display runs its script.
HAS_KEY_SOURCE = (harness.SOURCE / "linuxPlatform" / "keys" / "x11.py").is_file()
#: Seconds from starting NVDA to its first words; a start under the rig takes about three.
STARTUP_BOUND = 60.0
WINDOW_TITLE = "TextFixture"
#: The key that runs each script in NVDA's desktop layout, pressed when there is a key source; a caret
#: script's key is given where it runs.
SCRIPT_KEYS = {
	"caret_moveByLine": None,
	"caret_moveByCharacter": None,
	"caret_moveByWord": None,
	"sayAll": "Insert+Down",
	"review_top": "shift+KP_Home",
	"review_nextLine": "KP_Prior",
	"review_startOfLine": "shift+KP_End",
	"review_nextWord": "KP_Right",
}

DRIVER_PLUGIN = '''
"""Runs NVDA scripts a test asks for, one per line of the file LINDA_TEXT_DRIVER names, and
counts the lines it has run in that file with ".done" appended.

A line is "focus SCRIPT", a script of the focus object, or "global SCRIPT", one of globalCommands.
Each gets a gesture whose send does nothing: the test has pressed the key already.

If the AT-SPI handler does not hand text changes to linuxPlatform.atspi.typedChars, this does.
"""

import os

import api
import core
import globalCommands
import globalPluginHandler

COMMANDS = os.environ.get("LINDA_TEXT_DRIVER")


class Gesture:
	wasInSayAll = False
	script = None
	isModifier = False
	speechEffectWhenExecuted = None

	def send(self):
		pass


def _onTextChange(event):
	from linuxPlatform.atspi import handler, typedChars

	try:
		node = handler.client().node(event.source)
		isPassword = event.source.get_role_name() == "password text"
		obj = handler.eventObject(node)
	except Exception:
		return
	kind = "insert" if event.type.startswith("object:text-changed:insert") else "delete"
	text = None if isPassword or not isinstance(event.any_data, str) else event.any_data
	typedChars.handleTextChange(obj, kind, event.detail1, event.detail2, text)


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def __init__(self):
		super().__init__()
		self.running = bool(COMMANDS)
		if not self.running:
			return
		self.done = 0
		self.listener = None
		from linuxPlatform.atspi import handler

		with open(handler.__file__, encoding="utf-8") as f:
			if "typedChars" not in f.read():
				import gi

				gi.require_version("Atspi", "2.0")
				from gi.repository import Atspi

				self.listener = Atspi.EventListener.new(_onTextChange)
				self.listener.register("object:text-changed")
		core.callLater(100, self.poll)

	def poll(self):
		if not self.running:
			return
		with open(COMMANDS, encoding="utf-8") as f:
			lines = f.read().splitlines()
		for line in lines[self.done:]:
			kind, script = line.split()
			if kind == "focus":
				getattr(api.getFocusObject(), f"script_{script}")(Gesture())
			else:
				getattr(globalCommands.commands, f"script_{script}")(Gesture())
			self.done += 1
		# Written on the first poll too, which is NVDA's main loop running.
		with open(COMMANDS + ".done", "w", encoding="utf-8") as f:
			f.write(str(self.done))
		core.callLater(50, self.poll)

	def terminate(self):
		self.running = False
		if self.listener is not None:
			self.listener.deregister("object:text-changed")
		super().terminate()
'''


class TextSession:
	"""The text fixture in one toolkit, NVDA reading it, and the scripts a test runs in NVDA."""

	def __init__(self, desktop: DesktopSession, directory: Path, toolkit: str) -> None:
		self.desktop = desktop
		self.toolkit = toolkit
		self.app = desktop.startApp(desktop.fixture("textapp", toolkit), title=WINDOW_TITLE)
		hooks = directory / "hooks"
		(hooks / "globalPlugins").mkdir(parents=True)
		(hooks / "synthDrivers").symlink_to(harness.HERE / "synthDrivers")
		(hooks / "globalPlugins" / "textDriver.py").write_text(DRIVER_PLUGIN, encoding="utf-8")
		self.commands = directory / "commands.txt"
		self.commands.write_text("", encoding="utf-8")
		self.sent = 0
		config = directory / "nvda.ini"
		text = BOOT_CONFIG.read_text(encoding="utf-8")
		text = text.replace("[general]\n", "[general]\n\tshowWelcomeDialogAtStartup = False\n", 1)
		# Without a key source NVDA cannot read the Caps Lock state this beep needs.
		text += "[keyboard]\n\tbeepForLowercaseWithCapslock = False\n"
		config.write_text(text, encoding="utf-8")
		self.nvda = desktop.startNVDA(
			config,
			env={
				"LINDA_TEST_HOOKS_DIR": str(hooks),
				"LINDA_TEXT_DRIVER": str(self.commands),
			},
		)
		self._waitForDriver(0, "start", STARTUP_BOUND)
		if toolkit != "gtk4":
			# The entry has the focus when the fixture starts. NVDA finds no focus in GTK 4 at start.
			self.expect("entry edit…", since=0)

	def focus(self, name: str, *expected: str) -> None:
		"""Move the focus to the field named name, and wait for NVDA to speak expected."""
		mark = self.desktop.mark()
		if self.toolkit == "gtk4":
			# GTK 4 has no GrabFocus; the multi-line field follows the entry.
			assert name == "multi", name
			self.desktop.press("Tab")
		else:
			Atspi = desktopSession._atspi()
			assert Atspi.Component.grab_focus(_named(WINDOW_TITLE, name)), name
		self.expect(*expected, since=mark)

	def run(self, script: str, keys: str | None = None) -> int:
		"""Run an NVDA script as its key would, keys naming that key for a caret script, and return the
		mark from before it."""
		mark = self.desktop.mark()
		if HAS_KEY_SOURCE:
			self.desktop.press(keys or SCRIPT_KEYS[script])
			return mark
		kind = "focus" if script.startswith("caret_") else "global"
		if keys:
			self.desktop.press(keys, gap=0)
		with open(self.commands, "a", encoding="utf-8") as f:
			f.write(f"{kind} {script}\n")
		self.sent += 1
		self._waitForDriver(self.sent, script, 5)
		return mark

	def _waitForDriver(self, count: int, what: str, timeout: float) -> None:
		done = self.commands.with_name(self.commands.name + ".done")
		deadline = time.monotonic() + timeout
		while not (done.exists() and int(done.read_text() or 0) >= count):
			assert time.monotonic() < deadline, f"NVDA did not run {what}\n{self.nvda.describe()}"
			assert self.nvda.process.poll() is None, self.nvda.describe()
			time.sleep(0.02)

	def waitFor(self, isDone, what: str, *, since: int, timeout: float = 5) -> None:
		"""Wait until isDone holds of the texts NVDA spoke since the mark since."""
		deadline = time.monotonic() + timeout
		while not isDone(spoken := self.desktop.spokenSince(since)):
			assert time.monotonic() < deadline, f"NVDA did not speak {what}; it spoke {spoken}"
			time.sleep(0.05)

	def expect(self, *texts: str, since: int, timeout: float = 5) -> None:
		"""Wait until NVDA has spoken texts in this order since the mark since, with runs of spaces read
		as one; a text starting or ending with "…" matches the end or the start of what was spoken."""

		def matches(expected: str, spoken: str) -> bool:
			spoken = " ".join(spoken.split())
			if expected.endswith("…"):
				return spoken.startswith(expected[:-1])
			if expected.startswith("…"):
				return spoken.endswith(expected[1:])
			return spoken == expected

		def inOrder(spoken: list[str]) -> bool:
			records = iter(spoken)
			return all(any(matches(text, record) for record in records) for text in texts)

		self.waitFor(inOrder, str(list(texts)), since=since, timeout=timeout)

	def finish(self) -> None:
		self.desktop.close()
		assert self.nvda.process.returncode == 0, self.nvda.describe()
		self.nvda.assertClean(logNames=("nvda.log",))


def _named(windowTitle: str, name: str):
	Atspi = desktopSession._atspi()
	desktop = Atspi.get_desktop(0)
	for appIndex in range(desktop.get_child_count()):
		app = desktop.get_child_at_index(appIndex)
		for index in range(app.get_child_count() if app else 0):
			window = app.get_child_at_index(index)
			if window is not None and window.get_name() == windowTitle:
				found = _find(window, name)
				assert found is not None, f"{windowTitle!r} has nothing named {name!r}"
				return found
	raise AssertionError(f"no window {windowTitle!r}")


def _find(node, name: str):
	if node.get_name() == name:
		return node
	for index in range(node.get_child_count()):
		child = node.get_child_at_index(index)
		if child is not None and (found := _find(child, name)) is not None:
			return found
	return None
