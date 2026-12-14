"""NVDA beside the applications of a rig desktop, given commands through a FIFO that a plugin reads and
runs as if NVDA had captured the keys, and listened to through the transcript synth; and the
applications started and given the keyboard."""

import os
import subprocess
import time
from pathlib import Path

import harness
from desktopSession import DesktopSession

#: Seconds from starting NVDA to its first words about the application.
STARTUP_TIMEOUT = 60.0
#: Seconds with nothing new spoken after which a step counts as finished.
QUIET = 0.6
#: What the watchdog logs when the main thread was stuck.
FREEZE_RECORD = "Recovered from freeze"

CONFIG = """\
schemaVersion = 25
[general]
	language = en
	playStartAndExitSounds = False
	showWelcomeDialogAtStartup = False
[speech]
	synth = transcript
[braille]
	display = noBraille
[featureFlag]
	playErrorSound = 2
[addonStore]
	automaticUpdates = disabled
	baseServerURL = http://127.0.0.1:1
"""

DRIVER_PLUGIN = '''\
"""Runs NVDA commands that a test writes to the FIFO LINDA_OBJECTS_FIFO names, one per line, on
NVDA's main thread: "gesture NAME" runs a key gesture through inputCore as if NVDA had captured the
keys, "script NAME" runs globalCommands' script_NAME, and "exit" asks NVDA to exit."""

import os
import threading

import core
import globalCommands
import globalPluginHandler
import inputCore
import keyboardHandler
import queueHandler
import scriptHandler
from logHandler import log


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def __init__(self):
		super().__init__()
		self._fifo = os.environ.get("LINDA_OBJECTS_FIFO")
		if self._fifo:
			threading.Thread(target=self._read, name="objectsDriver", daemon=True).start()

	def _read(self):
		with open(self._fifo, encoding="utf-8") as commands:
			for line in commands:
				command, _, argument = line.strip().partition(" ")
				queueHandler.queueFunction(queueHandler.eventQueue, self._run, command, argument)

	def _run(self, command, argument):
		log.info(f"objects driver: {command} {argument}")
		if command == "gesture":
			gesture = keyboardHandler.KeyboardInputGesture.fromName(argument)
			try:
				inputCore.manager.executeGesture(gesture)
			except inputCore.NoInputGestureAction:
				log.info(f"objects driver: no script for {argument}")
		elif command == "script":
			gesture = keyboardHandler.KeyboardInputGesture.fromName("NVDA+tab")
			scriptHandler.executeScript(getattr(globalCommands.commands, f"script_{argument}"), gesture)
		elif command == "exit":
			core.triggerNVDAExit()
'''


class Reader:
	"""NVDA beside the applications of a desktop, given commands and listened to."""

	def __init__(self, desktop: DesktopSession, directory: Path, config: str = CONFIG) -> None:
		self.desktop = desktop
		hooks = directory / "hooks"
		(hooks / "globalPlugins").mkdir(parents=True)
		(hooks / "synthDrivers").symlink_to(harness.HERE / "synthDrivers")
		(hooks / "globalPlugins" / "objectsDriver.py").write_text(DRIVER_PLUGIN)
		self.fifo = directory / "commands.fifo"
		os.mkfifo(self.fifo)
		configPath = directory / "nvda.ini"
		configPath.write_text(config)
		self.launch = desktop.startNVDA(
			configPath,
			env={
				"LINDA_TEST_HOOKS_DIR": str(hooks),
				"LINDA_OBJECTS_FIFO": str(self.fifo),
			},
		)
		self._commands: int | None = None
		self.differences: list[str] = []

	def command(self, line: str) -> None:
		if self._commands is None:
			self._commands = self.launch.openFifo(self.fifo, STARTUP_TIMEOUT)
		os.write(self._commands, f"{line}\n".encode())

	def gesture(self, name: str) -> None:
		self.command(f"gesture {name}")

	def step(self, action, *expected: str, timeout: float = 5) -> list[str]:
		"""Run action, and require that NVDA then says exactly expected, record for record.

		A step that differs is noted and the run goes on, so that one run shows every difference;
		exitCleanly fails the test on any.
		"""
		mark = self.desktop.mark()
		action()
		if expected:
			try:
				self.desktop.expect(*expected, since=mark, timeout=timeout)
			except AssertionError:
				pass
		spoken = self.settle(mark)
		if spoken != list(expected):
			self.differences.append(f"expected {list(expected)}, NVDA said {spoken}")
		return spoken

	def settle(self, mark: int) -> list[str]:
		"""What NVDA said after mark, once it has said nothing new for QUIET seconds."""
		spoken = self.desktop.spokenSince(mark)
		quietSince = time.monotonic()
		while time.monotonic() - quietSince < QUIET:
			time.sleep(0.05)
			now = self.desktop.spokenSince(mark)
			if now != spoken:
				spoken = now
				quietSince = time.monotonic()
		return spoken

	def exitCleanly(self) -> None:
		self.command("exit")
		assert self.launch.waitForExit(20) == 0, self.launch.describe()
		os.close(self._commands)
		self._commands = None
		log = self.launch.text("nvda.log")
		assert FREEZE_RECORD not in log, log[-8000:]
		self.launch.assertClean(logNames=["nvda.log"])
		assert not self.differences, "\n".join(self.differences)


def focusedWindowName() -> str:
	return subprocess.run(
		["xdotool", "getwindowfocus", "getwindowname"],
		capture_output=True,
		text=True,
		check=False,
	).stdout.strip()


def giveKeyboard(title: str) -> None:
	"""Make sure the window named title has the keyboard: Qt and wx windows that marco mapped were
	sometimes active without the input focus, and every key went nowhere. GTK takes the focus
	itself."""
	deadline = time.monotonic() + 5
	while focusedWindowName() != title:
		assert time.monotonic() < deadline, (
			f"{title!r} never got the keyboard; {focusedWindowName()!r} has it"
		)
		subprocess.run(["wmctrl", "-a", title], check=False)
		time.sleep(0.2)
		if focusedWindowName() != title:
			# A marco started after another test's had quit left the focus on the root window.
			subprocess.run(["xdotool", "search", "--name", f"^{title}$", "windowfocus"], check=False)
			time.sleep(0.2)


def startApp(desktop: DesktopSession, fixture: str, title: str, *args: str) -> subprocess.Popen:
	app = desktop.startApp(desktop.fixture(fixture, *args), title=title)
	giveKeyboard(title)
	return app
