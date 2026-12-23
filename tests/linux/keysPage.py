"""The keys page and what the browse-mode key tests do on it: NVDA started on it, with browse mode's
keys captured and its probe plugin, the page's text field and key log read straight from Firefox, keys
pressed and what NVDA says to them, and NVDA's exit.
"""

import json
import re
import time
from pathlib import Path

import desktopSession
import harness
import webSession
from desktopSession import PREFIX_MARK, DesktopSession

#: Seconds from NVDA's start to the page's buffer being built.
BUFFER_BOUND = 60.0
#: Seconds for anything a key starts to settle before the next key.
SETTLE = 0.5
#: Seconds the test hook blocks NVDA's main thread for.
BLOCK_SECONDS = 5

#: A global plugin for these tests only: a command that blocks NVDA's main thread, and, in place of
#: Windows' default sound for a key browse mode traps, a log record.
PROBE_PLUGIN = f"""
import time
from pathlib import Path

import browseMode
import globalPluginHandler
import inputCore
import virtualBuffers.atspi
from logHandler import log
from scriptHandler import script


def _trap(self, gesture):
	log.info("Trapped a key in browse mode")


# On the buffer class too, which may have a sound of its own for it.
browseMode.BrowseModeTreeInterceptor.script_trapNonCommandGesture = _trap
virtualBuffers.atspi.AtSpiBuffer.script_trapNonCommandGesture = _trap


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def __init__(self):
		super().__init__()
		self.count = 0
		inputCore.decide_executeGesture.register(self._count)

	def terminate(self):
		inputCore.decide_executeGesture.unregister(self._count)

	def _count(self, gesture):
		# Only the number of test commands matters. Keep it out of Linda's log.
		if gesture.identifiers[-1] in ("kb:space", "kb:NVDA+f5", "kb:NVDA+control+f", "kb:control+NVDA+f"):
			self.count += 1
			Path(__file__).with_suffix(".count").write_text(str(self.count))
		return True

	@script(gesture="kb:NVDA+shift+f11")
	def script_blockMainThread(self, gesture):
		log.info("Blocking the main thread")
		time.sleep({BLOCK_SECONDS})
		log.info("The main thread is free again")
"""


def commandCount(directory: Path) -> int:
	"""How many of the synthetic commands the probe has seen so far."""
	path = directory / "hooks" / "globalPlugins" / "browseKeysProbe.count"
	return int(path.read_text()) if path.exists() else 0


def browseConfig(directory: Path) -> Path:
	"""webSession's browse configuration, without say all as a page loads, so that nothing reads while
	keys are pressed."""
	text = webSession.BROWSE_CONFIG.read_text()
	text = text.replace("[virtualBuffers]\n", "[virtualBuffers]\n\tautoSayAllOnPageLoad = False\n")
	assert "autoSayAllOnPageLoad" in text
	path = directory / "nvda.ini"
	path.write_text(text)
	return path


def probeHooks(directory: Path) -> dict[str, str]:
	"""The environment that gives NVDA the transcript synth and the probe plugin."""
	hooks = directory / "hooks"
	(hooks / "globalPlugins").mkdir(parents=True)
	(hooks / "synthDrivers").symlink_to(harness.HERE / "synthDrivers")
	(hooks / "globalPlugins" / "browseKeysProbe.py").write_text(PROBE_PLUGIN)
	return {"LINDA_TEST_HOOKS_DIR": str(hooks)}


def expect(desktop: DesktopSession, *texts: str, since: int, timeout: float = 5) -> None:
	"""desktop.expect, read again when it met a transcript line the synth was still writing."""
	for _ in range(50):
		try:
			return desktop.expect(*texts, since=since, timeout=timeout)
		except json.JSONDecodeError:
			time.sleep(0.01)
	return desktop.expect(*texts, since=since, timeout=timeout)


def step(desktop: DesktopSession, chord: str, *expected: str, timeout: float = 5) -> int:
	"""Press chord, wait for what NVDA says to it, and let it settle; returns the mark before it."""
	mark = desktop.mark()
	desktop.press(chord)
	expect(desktop, *expected, since=mark, timeout=timeout)
	time.sleep(SETTLE)
	return mark


def captureMode(nvda: harness.Launch) -> str | None:
	"""The keys NVDA captures now, as its log last said."""
	found = re.findall(r"Keys captured for (\w+) mode", nvda.text("nvda.log"))
	return found[-1] if found else None


def waitForCapture(nvda: harness.Launch, mode: str, timeout: float = 5) -> None:
	deadline = time.monotonic() + timeout
	while captureMode(nvda) != mode:
		assert time.monotonic() < deadline, f"NVDA did not capture {mode} mode's keys:\n{nvda.describe()}"
		time.sleep(0.05)


def _matches(Atspi, root, role):
	rule = Atspi.MatchRule.new(
		None,
		Atspi.CollectionMatchType.ALL,
		None,
		Atspi.CollectionMatchType.ALL,
		[role],
		Atspi.CollectionMatchType.ANY,
		None,
		Atspi.CollectionMatchType.ALL,
		False,
	)
	return Atspi.Collection.get_matches(root, rule, Atspi.CollectionSortOrder.CANONICAL, 0, True) or []


def _byId(node, wanted: str, depth: int = 0):
	if (node.get_attributes() or {}).get("id") == wanted:
		return node
	if depth > 20:
		return None
	for index in range(node.get_child_count()):
		child = node.get_child_at_index(index)
		if child is not None and (found := _byId(child, wanted, depth + 1)) is not None:
			return found
	return None


class KeysPage:
	"""The keys page's text field and key log, found once and then read straight from Firefox.

	Nothing here asks another application anything once found, so it reads on while NVDA, whose own
	windows are on the accessibility desktop too, does not answer.
	"""

	def __init__(self) -> None:
		Atspi = self._Atspi = desktopSession._atspi()
		desktop = Atspi.get_desktop(0)
		desktop.clear_cache()
		for index in range(desktop.get_child_count()):
			app = desktop.get_child_at_index(index)
			if app is None or app.get_toolkit_name() != "Gecko":
				continue
			documents = [
				d for d in _matches(Atspi, app, Atspi.Role.DOCUMENT_WEB) if d.get_name() == "Keys page"
			]
			if documents:
				break
		else:
			raise AssertionError("no Firefox shows the keys page")
		self._field = next(
			e for e in _matches(Atspi, documents[0], Atspi.Role.ENTRY) if e.get_name() == "Field"
		)
		self._log = _byId(documents[0], "log")
		assert self._log is not None, "the keys page has no key log"
		self._focusLog = _byId(documents[0], "focusLog")
		assert self._focusLog is not None, "the keys page has no focus log"
		self._upLog = _byId(documents[0], "upLog")
		assert self._upLog is not None, "the keys page has no release log"
		# Firefox fills the text part of its cache the first time a client asks for it.
		self.log()
		self.field()
		self.focusLog()
		self.upLog()
		time.sleep(webSession.CACHE_FILL_SECONDS)

	def log(self) -> list[str]:
		"""Each key press that reached the page, in order: the key's name as the browser gives it ("a",
		"H", "Enter", "ArrowDown"), "Space" for the space bar, with "Control+", "Alt+" and "Meta+" before
		it for those held, and "Shift+" before a named key with Shift held. Modifiers pressed alone are
		not logged. Auto-repeated presses are."""
		return self._Atspi.Text.get_text(self._log, 0, -1).split()

	def field(self) -> str:
		return self._Atspi.Text.get_text(self._field, 0, -1)

	def focusLog(self) -> list[str]:
		"""Each time the page's window lost or gained the focus, or its document was hidden or shown."""
		return self._Atspi.Text.get_text(self._focusLog, 0, -1).split()

	def upLog(self) -> list[str]:
		"""Each key release that reached the page without its press."""
		return self._Atspi.Text.get_text(self._upLog, 0, -1).split()

	def waitForLog(self, expected: list[str], timeout: float = 3) -> float:
		"""Wait until the page has logged expected; returns when it had."""
		deadline = time.monotonic() + timeout
		while (logged := self.log()) != expected:
			assert time.monotonic() < deadline, f"the page logged {logged}, not {expected}"
			time.sleep(0.01)
		return time.monotonic()

	def waitForField(self, text: str, timeout: float = 3) -> float:
		deadline = time.monotonic() + timeout
		while (found := self.field()) != text:
			assert time.monotonic() < deadline, f"the field holds {found!r}, not {text!r}"
			time.sleep(0.01)
		return time.monotonic()


def startPage(desktop: DesktopSession, tmp_path: Path) -> tuple[harness.Launch, KeysPage]:
	"""Firefox on the keys page, then NVDA, with its buffer built and browse mode's keys captured."""
	webSession.requireBrowseLibraries()
	webSession.startFirefox(desktop, "keys.html")
	nvda = desktop.startNVDA(browseConfig(tmp_path), env=probeHooks(tmp_path))
	nvda.waitForLog("Buffer rendered", BUFFER_BOUND)
	waitForCapture(nvda, "browse", timeout=BUFFER_BOUND)
	time.sleep(SETTLE)
	page = KeysPage()
	assert page.log() == []
	return nvda, page


def quitNVDA(desktop: DesktopSession, nvda: harness.Launch, *, ignoring: tuple[str, ...] = ()) -> None:
	step(desktop, "Insert+q", "Exit Linda" + PREFIX_MARK)
	desktop.press("Return")
	nvda.waitForExit(10)
	nvda.assertClean(ignoring=ignoring, logNames=("nvda.log",))


def gtkEntryText() -> str:
	"""What the GTK fixture's text field holds."""
	Atspi = desktopSession._atspi()
	desktop = Atspi.get_desktop(0)
	for appIndex in range(desktop.get_child_count()):
		app = desktop.get_child_at_index(appIndex)
		for index in range(app.get_child_count() if app else 0):
			window = app.get_child_at_index(index)
			if window is not None and window.get_name() == "Fixture window":
				entries = _matches(Atspi, window, Atspi.Role.TEXT)
				assert entries, "the fixture has no text field"
				return Atspi.Text.get_text(entries[0], 0, -1)
	raise AssertionError("no fixture window")
