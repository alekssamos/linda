"""Browse mode's keys on a web page: NVDA takes them alone in browse mode, and gives them to the page in
focus mode, through synchronous grabs on the rig's display, which a slow or stopped NVDA must never
hold for long.

LINDA_VBUF_LIB=ROOT/engine/target/vbuf/libnvdaVbuf.so \
LINDA_VBUF_ENGINE=ROOT/engine/target/release/libbre_vbuf.so \
LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_browseKeys.py
"""

import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import chromiumSession
import desktopSession
import harness
import pytest
import webSession
from desktopSession import PREFIX_MARK, DesktopSession
from keySession import Keyboard
from keysPage import (
	BLOCK_SECONDS,
	BUFFER_BOUND,
	SETTLE,
	KeysPage,
	_byId,
	_matches,
	browseConfig,
	captureMode,
	expect,
	gtkEntryText,
	probeHooks,
	quitNVDA,
	startPage,
	step,
	waitForCapture,
)
from Xlib import XK, X, display
from Xlib.ext import xinput

#: Seconds the X server held a captured key for before it was replayed without NVDA's answer, as the
#: key source has it, and how much later a key may arrive than that.
CAPTURE_TIMEOUT = 0.1
ARRIVAL_SLACK = 0.15
#: How Firefox's address bar is announced, as far as it is always the same: its name comes first, and
#: Firefox names the search engine in it, "Search with Google or enter address", only once it has
#: loaded its search engines.
ADDRESS_BAR = "Search"


#: A GTK entry that prints each change of its text with the time it came, for the X-only test.
ENTRY_APP = """
import time
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
window = Gtk.Window(title="Held keys entry")
entry = Gtk.Entry()
window.add(entry)
entry.connect("changed", lambda e: print(f"{time.monotonic()} {e.get_text()}", flush=True))
window.connect("destroy", Gtk.main_quit)
window.show_all()
print("ready", flush=True)
Gtk.main()
"""

#: Run with the key source alone: a decider that takes 300 ms over each captured key, then one that
#: answers at once, dropping x and passing y.
SLOW_DECIDER_CHILD = r"""
import subprocess
import time

from linuxPlatform.keys import x11

decided = []
slow = {"on": True}


def deliver(event):
	if not event.captured:
		return True
	decided.append(event.vkCode)
	if slow["on"]:
		time.sleep(0.3)
		return False
	return chr(event.vkCode) != "X"


source = x11.X11KeySource()
source.start(deliver)
source.setCapture("browse")
time.sleep(0.5)
pressed = []
for key in "hjk":
	pressed.append(time.monotonic())
	subprocess.run(["xdotool", "key", key], check=True)
	time.sleep(0.5)
subprocess.run(["xdotool", "type", "--delay", "20", "abc"], check=True)
time.sleep(1.5)
slow["on"] = False
subprocess.run(["xdotool", "key", "x", "y"], check=True)
time.sleep(0.5)
source.stop()
result = {"pressed": pressed, "decided": [chr(vk) for vk in decided]}
"""


def enterField(desktop: DesktopSession, nvda: harness.Launch) -> None:
	"""From the top of the page, Tab into its text field, which turns focus mode on."""
	mark = step(desktop, "Tab", "Field edit" + PREFIX_MARK, "Focus mode")
	waitForCapture(nvda, "focus")
	# A grab that took the focus from Firefox, however briefly, would have NVDA announce its window.
	spoken = desktop.spokenSince(mark)
	assert not [text for text in spoken if "Mozilla Firefox" in text], spoken


def test_heldKeysAreReplayedWithoutAnAnswer(desktop: DesktopSession, tmp_path: Path):
	app = tmp_path / "entry.py"
	app.write_text(ENTRY_APP)
	entry = desktop.startApp([sys.executable, str(app)], title="Held keys entry")
	assert entry.stdout.readline().strip() == "ready"
	desktopSession.activate("Held keys entry")
	result = harness.runChild(tmp_path, SLOW_DECIDER_CHILD, prepare="config", timeout=60)
	result.assertClean()
	os.set_blocking(entry.stdout.fileno(), False)
	changes = [line.split(" ", 1) for line in (entry.stdout.read() or "").splitlines()]
	texts = [text for _when, text in changes]
	assert texts == ["h", "hj", "hjk", "hjka", "hjkab", "hjkabc", "hjkabcy"], texts
	for (when, _text), pressed in zip(changes, result.value["pressed"]):
		late = float(when) - pressed
		assert CAPTURE_TIMEOUT <= late <= CAPTURE_TIMEOUT + ARRIVAL_SLACK, (
			f"replayed {late:.3f} s after the press"
		)
	# b and c reached the entry while the decider was still over a, so it never asked about them.
	assert result.value["decided"] == list("HJKAXY")


def test_browseAndFocusModeKeys(desktop: DesktopSession, tmp_path: Path):
	nvda, page = startPage(desktop, tmp_path)

	enterField(desktop, nvda)
	desktop.typeText("ab")
	page.waitForLog(["a", "b"])
	page.waitForField("ab")
	step(desktop, "Escape", "Browse mode")
	waitForCapture(nvda, "browse")

	step(desktop, "control+Home", "heading level 1 Keys page")
	step(desktop, "Down", "Every key that reaches this page is written to the log at its end.")
	step(desktop, "h", "Field and link heading level 2")
	# Space activates the heading, which does nothing to be heard; that NVDA had it, the page not, is
	# what counts.
	typed = nvda.text("nvda.log").count("Input: kb(desktop):(typing key)")
	desktop.press("space", gap=SETTLE)
	assert nvda.text("nvda.log").count("Input: kb(desktop):(typing key)") == typed + 1
	step(desktop, "1", "No next heading at level 1")
	assert page.log() == ["a", "b"]
	assert page.field() == "ab"

	# Control tapped to stop speech, then held again with Home: xdotool releases Control twice, the
	# second time with only a raw event, which must not reach NVDA between Control and Home.
	mark = desktop.mark()
	subprocess.run(
		["xdotool", "key", "Control_L", "sleep", "0.005", "keydown", "Control_L", "sleep", "0.02"]
		+ ["key", "Home", "keyup", "Control_L"],
		check=True,
	)
	expect(desktop, "heading level 1 Keys page", since=mark)
	time.sleep(SETTLE)
	step(desktop, "h", "Field and link heading level 2")

	mark = desktop.mark()
	subprocess.run(["xdotool", "keydown", "Down"], check=True)
	time.sleep(1)
	subprocess.run(["xdotool", "keyup", "Down"], check=True)
	time.sleep(SETTLE)
	assert len(desktop.spokenSince(mark)) >= 3, desktop.spokenSince(mark)
	assert page.log() == ["a", "b"]

	step(desktop, "Insert+shift+space", "Single letter navigation off")
	desktop.press("h")
	page.waitForLog(["a", "b", "h"])
	step(desktop, "Insert+shift+space", "Single letter navigation on")
	assert page.log() == ["a", "b", "h"]

	step(desktop, "control+l", ADDRESS_BAR + PREFIX_MARK)
	waitForCapture(nvda, "off")
	# Firefox shows a page the shortcuts it does not reserve before acting on them, as it does with no
	# screen reader running; once is right.
	assert page.log() == ["a", "b", "h", "Control+l"]
	quitNVDA(desktop, nvda)


@pytest.mark.parametrize("browser", ["firefox", "chromium"])
@pytest.mark.parametrize("lateRelease", [False, True])
def test_headingAfterLeavingAnEditField(
	desktop: DesktopSession, tmp_path: Path, browser: str, lateRelease: bool
):
	"""A browse command after a manual switch must never type into the focused field (#223)."""
	webSession.requireBrowseLibraries()
	nvda = desktop.startNVDA(browseConfig(tmp_path))
	nvda.waitForLog("NVDA initialized", BUFFER_BOUND)
	start = webSession.startFirefox if browser == "firefox" else chromiumSession.startChromium
	start(desktop, "usable.html")
	waitForCapture(nvda, "browse", timeout=BUFFER_BOUND)
	step(desktop, "ctrl+Home", "heading level 1 Welcome")
	# While the browser's Find bar has focus, another X client takes a shortcut on the window.
	# It still owns that combination when Linda takes the document's keys again.
	desktop.press("ctrl+f")
	waitForCapture(nvda, "off")
	with closing(display.Display()) as holder:
		window = holder.get_input_focus().focus
		for device in holder.xinput_query_device(xinput.AllMasterDevices).devices:
			if device.use == xinput.MasterKeyboard:
				reply = window.xinput_grab_keycode(
					device.deviceid,
					X.CurrentTime,
					holder.keysym_to_keycode(XK.XK_h),
					xinput.GrabModeAsync,
					xinput.GrabModeAsync,
					False,
					xinput.KeyPressMask,
					[0],
				)
				assert not reply.modifiers
		desktop.press("Escape")
		waitForCapture(nvda, "browse")
		step(desktop, "ctrl+Home", "heading level 1 Welcome")
		step(desktop, "e", "Your name edit…" if browser == "firefox" else "form Your name edit…")
		step(desktop, "Return", "Focus mode")
		field = desktopSession.findField("Usable page", "Your name")
		text = desktopSession._atspi().Text
		desktop.typeText("abc")
		time.sleep(SETTLE)
		assert text.get_text(field, 0, -1) == "abc"
		if lateRelease:
			# The other client still owns the shortcut when Linda switches modes.
			step(desktop, "Insert+space", "Browse mode")
			waitForCapture(nvda, "browse")
	# The shortcut is free again. Check both the refused grab and the one with Shift that worked
	# all along. Hearing the headings alone does not tell us whether the field also got the keys.
	if lateRelease:
		time.sleep(0.8)
	else:
		step(desktop, "Insert+space", "Browse mode")
	step(desktop, "h", "Contact heading level 2")
	step(desktop, "shift+h", "News heading level 2")
	assert text.get_text(field, 0, -1) == "abc"
	quitNVDA(desktop, nvda)


def test_altTabLeavesThePageItsKeys(desktop: DesktopSession, tmp_path: Path):
	webSession.requireBrowseLibraries()
	desktop.startApp(desktop.fixture("gtkFixture"), title="Fixture window")
	desktopSession.activate("Fixture window")
	# To the text field, which holds "Alice".
	desktop.press("Tab", "Tab", "Tab", "Tab")
	nvda, page = startPage(desktop, tmp_path)

	step(desktop, "alt+Tab", "Fixture window" + PREFIX_MARK)
	waitForCapture(nvda, "off")
	desktop.typeText("x")
	deadline = time.monotonic() + 3
	while "x" not in (text := gtkEntryText()):
		assert time.monotonic() < deadline, f"x did not reach the fixture's field, which holds {text!r}"
		time.sleep(0.05)

	step(desktop, "alt+Tab", "Keys page" + PREFIX_MARK)
	waitForCapture(nvda, "browse")
	step(desktop, "control+Home", "heading level 1 Keys page")
	step(desktop, "h", "Field and link heading level 2")
	assert page.log() == []

	# The first key after Alt+Tab is the new window's, though NVDA's focus follows the window only once
	# its application has told it: typing in the fixture, and NVDA's on the page.
	mark = desktop.mark()
	subprocess.run(["xdotool", "key", "alt+Tab", "sleep", "0.03", "key", "y"], check=True)
	expect(desktop, "Fixture window" + PREFIX_MARK, since=mark)
	waitForCapture(nvda, "off")
	deadline = time.monotonic() + 3
	while "y" not in (text := gtkEntryText()):
		assert time.monotonic() < deadline, f"y did not reach the fixture's field, which holds {text!r}"
		time.sleep(0.05)
	time.sleep(SETTLE)
	mark = desktop.mark()
	subprocess.run(["xdotool", "key", "alt+Tab", "sleep", "0.03", "key", "h"], check=True)
	expect(desktop, "no next heading", since=mark)
	time.sleep(SETTLE)
	assert page.log() == []
	quitNVDA(desktop, nvda)


def test_keysFollowTheFocusToAnotherProgramsPage(desktop: DesktopSession, tmp_path: Path):
	"""A page in another program, such as an Electron program beside Firefox, has its keys captured once
	NVDA's focus is in it, though the page left before still holds its window. A second Firefox is a
	process of its own."""
	webSession.requireBrowseLibraries()
	webSession.startFirefox(desktop, "usable.html")
	nvda = desktop.startNVDA(browseConfig(tmp_path), env=probeHooks(tmp_path))
	nvda.waitForLog("Buffer rendered", BUFFER_BOUND)
	waitForCapture(nvda, "browse", timeout=BUFFER_BOUND)
	mark = desktop.mark()
	webSession.startFirefox(desktop, "keys.html")
	expect(desktop, "Keys page" + PREFIX_MARK, since=mark, timeout=BUFFER_BOUND)
	page = KeysPage()
	step(desktop, "control+Home", "heading level 1 Keys page")
	step(desktop, "h", "Field and link heading level 2")
	assert captureMode(nvda) == "browse", nvda.describe()
	assert page.log() == []
	quitNVDA(desktop, nvda)


def inputs(log: harness.Launch | str, *names: str) -> int:
	"""How many times NVDA's log says a gesture was input, by any of its names: the order of the
	modifiers in a name is the order they were pressed in."""
	text = log.text("nvda.log") if isinstance(log, harness.Launch) else log
	return sum(text.count(f"Input: kb(desktop):{name}\n") for name in names)


def test_nvdaKeyOnAPage(desktop: DesktopSession, tmp_path: Path):
	nvda, page = startPage(desktop, tmp_path)
	enterField(desktop, nvda)
	desktop.typeText("ab")
	page.waitForLog(["a", "b"])
	step(desktop, "Escape", "Browse mode")
	waitForCapture(nvda, "browse")

	find = ("control+NVDA+f", "NVDA+control+f")
	for mode in ("browse", "focus"):
		# NVDA+space turns focus mode on and off.
		step(desktop, "Insert+space", "Focus mode")
		waitForCapture(nvda, "focus")
		if mode == "browse":
			step(desktop, "Insert+space", "Browse mode")
			waitForCapture(nvda, "browse")
			log = nvda.text("nvda.log")
			# F5 reaching Firefox would load the page again, and empty its log. In focus mode NVDA+F5 has
			# no command, and Firefox has F5, as on Windows.
			desktop.press("Insert+F5", gap=1)
			assert inputs(nvda, "NVDA+f5") == inputs(log, "NVDA+f5") + 1
		step(desktop, "Insert+t", "Keys page" + PREFIX_MARK)
		if mode == "focus":
			step(desktop, "Insert+space", "Browse mode")
			waitForCapture(nvda, "browse")
		assert page.log() == ["a", "b"]

	# Last, as closing NVDA's find dialog destroys it from inside its own modal loop, which wxGTK
	# survives only some of the time; NVDA is stopped with it open instead.
	log = nvda.text("nvda.log")
	mark = desktop.mark()
	desktop.press("Insert+control+f")
	expect(desktop, "Find dialog" + PREFIX_MARK, since=mark)
	assert inputs(nvda, *find) == inputs(log, *find) + 1
	assert page.log() == ["a", "b"]
	nvda.process.terminate()
	nvda.waitForExit(20)
	# Opening the dialog has GTK complain of a window that is not one; the dialog's own, and nothing to
	# do with keys.
	nvda.assertClean(ignoring=("stderr",), logNames=("nvda.log",))
	unexpected = harness.unexpectedStandardError(nvda.text("stderr.txt"))
	assert all(
		"gtk_window_set_modal: assertion 'GTK_IS_WINDOW (window)' failed" in line
		for line in unexpected.splitlines()
		if line.strip()
	), unexpected


@pytest.fixture
def keyboard() -> Iterator[Keyboard]:
	board = Keyboard()
	yield board
	board.close()


def stepOn(keyboard: Keyboard, desktop: DesktopSession, chord: str, *expected: str) -> None:
	"""step, with the chord typed on the rig's keyboard rather than by xdotool."""
	mark = desktop.mark()
	keyboard.press(chord)
	expect(desktop, *expected, since=mark)
	time.sleep(SETTLE)


@pytest.mark.parametrize("key", ("Insert", "Caps_Lock"))
def test_nvdaSpaceLetGoOfNVDAKeyFirst(desktop: DesktopSession, keyboard: Keyboard, tmp_path: Path, key: str):
	"""NVDA+Space with the NVDA key let go of first: the release of Space, which a video player acts on,
	stays NVDA's, as its press was."""
	nvda, page = startPage(desktop, tmp_path)
	stepOn(keyboard, desktop, "control+Home", "heading level 1 Keys page")
	for spoken, mode in (("Focus mode", "focus"), ("Browse mode", "browse")):
		mark = desktop.mark()
		keyboard.down(key)
		keyboard.down("space")
		time.sleep(0.2)
		keyboard.up(key)
		time.sleep(0.05)
		keyboard.up("space")
		expect(desktop, spoken, since=mark)
		waitForCapture(nvda, mode)
		time.sleep(SETTLE)
	assert page.upLog() == []
	assert page.log() == []
	assert not desktopSession.capsLockIsOn()
	# The keys go on as before: a letter of browse mode is NVDA's, and NVDA+t too.
	stepOn(keyboard, desktop, "h", "Field and link heading level 2")
	stepOn(keyboard, desktop, f"{key}+t", "Keys page" + PREFIX_MARK)
	assert page.log() == [] and page.upLog() == []
	quitNVDA(desktop, nvda)


def test_keysNVDAPassesReachThePage(desktop: DesktopSession, keyboard: Keyboard, tmp_path: Path):
	nvda, page = startPage(desktop, tmp_path)
	stepOn(keyboard, desktop, "control+Home", "heading level 1 Keys page")

	# Passed through, a letter browse mode would take reaches the page instead.
	stepOn(keyboard, desktop, "Insert+F2", "Pass next key through")
	keyboard.press("h")
	page.waitForLog(["h"])
	# A chord with the NVDA key that NVDA has no command for reaches the page without the NVDA key.
	keyboard.press("Insert+z")
	page.waitForLog(["h", "z"])
	keyboard.press("Insert+control+y")
	page.waitForLog(["h", "z", "Control+y"])
	stepOn(keyboard, desktop, "Down", "Every key that reaches this page is written to the log at its end.")
	logged = page.log()

	# The NVDA key twice reaches the page as itself.
	keyboard.press("Insert")
	time.sleep(0.15)
	keyboard.press("Insert")
	logged.append("Insert")
	page.waitForLog(logged)

	# Escape in browse mode is sent on to the page by NVDA's script for it, once the key is let go.
	keyboard.press("Escape")
	logged.append("Escape")
	page.waitForLog(logged)

	# In focus mode, Escape passed through stays with the page.
	enterField(desktop, nvda)
	stepOn(keyboard, desktop, "Insert+F2", "Pass next key through")
	mark = desktop.mark()
	keyboard.press("Escape")
	logged.append("Escape")
	page.waitForLog(logged)
	time.sleep(SETTLE)
	assert "Browse mode" not in desktop.spokenSince(mark)
	stepOn(keyboard, desktop, "Escape", "Browse mode")
	waitForCapture(nvda, "browse")
	assert page.log() == logged
	quitNVDA(desktop, nvda)


def test_keyUnderAHeldBrowseKeyIsDecidedByItself(desktop: DesktopSession, keyboard: Keyboard, tmp_path: Path):
	nvda, page = startPage(desktop, tmp_path)
	stepOn(keyboard, desktop, "control+Home", "heading level 1 Keys page")
	# h is NVDA's, and held; Control+L, pressed while it is, has no command in browse mode and reaches
	# Firefox, which shows the page a shortcut it does not reserve before taking it.
	mark = desktop.mark()
	keyboard.down("h")
	expect(desktop, "Field and link heading level 2", since=mark)
	keyboard.press("control+l")
	keyboard.up("h")
	expect(desktop, ADDRESS_BAR + PREFIX_MARK, since=mark)
	waitForCapture(nvda, "off")
	assert page.log() == ["Control+l"]
	quitNVDA(desktop, nvda)


@pytest.mark.parametrize(("chord", "logged"), [("Menu", "ContextMenu"), ("shift+F10", "Shift+F10")])
def test_contextMenuTakesTheArrowsFromBrowseMode(
	desktop: DesktopSession, keyboard: Keyboard, tmp_path: Path, chord: str, logged: str
):
	"""Firefox's context menu, opened from browse mode, takes the arrows (issue 35). Firefox says its
	popup menu opens only with focus:, before any item is highlighted; until NVDA takes that for the
	focus, browse mode keeps the arrows and the menu cannot be reached. Firefox opens no menu for
	xdotool's Shift+F10, so the keys are typed on the rig's keyboard."""
	nvda, page = startPage(desktop, tmp_path)
	stepOn(keyboard, desktop, chord, "menu")
	waitForCapture(nvda, "off")
	# Back and Forward are unavailable on a page opened first, so the first item the arrow reaches is
	# Reload.
	stepOn(keyboard, desktop, "Down", "Reload 3 of 4")
	stepOn(keyboard, desktop, "Escape", "Keys page document")
	waitForCapture(nvda, "browse")
	assert page.log() == [logged]
	quitNVDA(desktop, nvda)


#: Seconds a table navigation chord is held, so that it repeats, and how long after its release a row
#: it moved to may still be said: the repeats then in flight, but none NVDA had CAPTURE_EXPIRY late.
TABLE_HOLD = 1.5
TABLE_STOP_BOUND = 0.1


def test_heldTableChordStopsAsItIsLetGo(desktop: DesktopSession, keyboard: Keyboard, tmp_path: Path):
	"""Control+Alt+Down held in a table moves row by row as its repeats come, and stops as it is let go
	(#186). Marco grabs the same chord on the root window, which takes the press from the grab of this
	source that was waited for; each repeat came to NVDA CAPTURE_EXPIRY late as well."""
	webSession.requireBrowseLibraries()
	webSession.startFirefox(desktop, "heldTable.html")
	nvda = desktop.startNVDA(browseConfig(tmp_path), env=probeHooks(tmp_path))
	nvda.waitForLog("Buffer rendered", BUFFER_BOUND)
	waitForCapture(nvda, "browse", timeout=BUFFER_BOUND)
	time.sleep(SETTLE)
	stepOn(keyboard, desktop, "control+Home", "heading level 1 Held table")
	stepOn(keyboard, desktop, "Down", "table with 120 rows and 2 columns…")
	mark = desktop.mark()
	keyboard.down("control")
	keyboard.down("alt")
	keyboard.down("Down")
	time.sleep(TABLE_HOLD)
	released = time.monotonic()
	keyboard.up("Down")
	keyboard.up("alt")
	keyboard.up("control")
	time.sleep(SETTLE * 2)
	text = harness.transcriptRecords().spokenText
	rows = [(record["t"], text(record)) for record in nvda.spoken()[mark:] if text(record).startswith("row ")]
	assert len(rows) >= 5, f"the chord did not repeat: {rows}"
	late = [(round(when - released, 3), said) for when, said in rows if when > released + TABLE_STOP_BOUND]
	assert not late, f"rows said after the chord was let go: {late}"
	waitForCapture(nvda, "browse")
	quitNVDA(desktop, nvda)


def test_keysFollowTheModeAtOnce(desktop: DesktopSession, tmp_path: Path):
	config = tmp_path / "config"
	config.mkdir()
	browseConfig(config)
	# Bound by the user, as the Input Gestures dialog would: F9 moves to the next heading.
	(config / "gestures.ini").write_text("[browseMode.BrowseModeTreeInterceptor]\n\tnextHeading = kb:f9\n")
	webSession.requireBrowseLibraries()
	webSession.startFirefox(desktop, "keys.html")
	nvda = desktop.startNVDA(config, env=probeHooks(tmp_path))
	nvda.waitForLog("Buffer rendered", BUFFER_BOUND)
	waitForCapture(nvda, "browse", timeout=BUFFER_BOUND)
	time.sleep(SETTLE)
	page = KeysPage()

	step(desktop, "control+Home", "heading level 1 Keys page")
	step(desktop, "F9", "Field and link heading level 2")
	assert page.log() == []

	# The first key after a change of mode goes the new mode's way, sooner than NVDA looks at its
	# focus.
	enterField(desktop, nvda)
	mark = desktop.mark()
	subprocess.run(["xdotool", "key", "Escape", "sleep", "0.03", "key", "h"], check=True)
	expect(desktop, "Browse mode", "no next heading", since=mark)
	assert page.log() == []
	mark = desktop.mark()
	subprocess.run(["xdotool", "key", "Return", "sleep", "0.03", "key", "x"], check=True)
	expect(desktop, "Focus mode", since=mark)
	page.waitForLog(["x"])
	page.waitForField("x")
	step(desktop, "Escape", "Browse mode")
	quitNVDA(desktop, nvda)


def test_pageKeepsTheFocusThroughNVDAKeys(desktop: DesktopSession, tmp_path: Path):
	nvda, page = startPage(desktop, tmp_path)
	settled = page.focusLog()
	noticed: dict[str, list[str]] = {}

	def note(label: str) -> None:
		noticed[label] = page.focusLog()[len(settled) + sum(len(v) for v in noticed.values()) :]

	step(desktop, "control+Home", "heading level 1 Keys page")
	step(desktop, "h", "Field and link heading level 2")
	note("browse mode keys")
	step(desktop, "Insert+t", "Keys page" + PREFIX_MARK)
	step(desktop, "Caps_Lock+t", "Keys page" + PREFIX_MARK)
	step(desktop, "Insert+Tab", "Keys page" + PREFIX_MARK)
	note("NVDA commands")
	# Num Lock is off on the rig's display: the review cursor's current line.
	step(desktop, "KP_Up", "heading level 2 Field and link")
	note("numpad review")
	enterField(desktop, nvda)
	desktop.typeText("ab")
	step(desktop, "Insert+Up", "ab")
	step(desktop, "Escape", "Browse mode")
	note("focus mode")
	assert all(not events for events in noticed.values()), noticed
	quitNVDA(desktop, nvda)


class PopupsPage:
	"""The keys popups page's logs: what its suggestion list and menu did, and what its window and
	document noticed of the focus."""

	def __init__(self) -> None:
		Atspi = self._Atspi = desktopSession._atspi()
		desktop = Atspi.get_desktop(0)
		desktop.clear_cache()
		for index in range(desktop.get_child_count()):
			app = desktop.get_child_at_index(index)
			if app is None or app.get_toolkit_name() != "Gecko":
				continue
			documents = [
				d for d in _matches(Atspi, app, Atspi.Role.DOCUMENT_WEB) if d.get_name() == "Keys popups page"
			]
			if documents:
				break
		else:
			raise AssertionError("no Firefox shows the keys popups page")
		self._popupLog = _byId(documents[0], "popupLog")
		self._focusLog = _byId(documents[0], "focusLog")
		self.popupLog()
		self.focusLog()
		time.sleep(webSession.CACHE_FILL_SECONDS)

	def popupLog(self) -> list[str]:
		return self._Atspi.Text.get_text(self._popupLog, 0, -1).split()

	def focusLog(self) -> list[str]:
		return self._Atspi.Text.get_text(self._focusLog, 0, -1).split()

	def waitForPopupLog(self, expected: list[str], timeout: float = 3) -> None:
		deadline = time.monotonic() + timeout
		while (logged := self.popupLog()) != expected:
			assert time.monotonic() < deadline, f"the page's popups logged {logged}, not {expected}"
			time.sleep(0.05)


#: NVDA commands that read without moving anything: the window's title, the focus, the review cursor's
#: line on the numpad, and the current line, with each NVDA key.
READING_CHORDS = ("Insert+t", "Caps_Lock+t", "Insert+Tab", "KP_Up", "Insert+Up")


def test_popupsStayOpenThroughNVDAKeys(desktop: DesktopSession, tmp_path: Path):
	webSession.requireBrowseLibraries()
	webSession.startFirefox(desktop, "keysPopups.html")
	nvda = desktop.startNVDA(browseConfig(tmp_path), env=probeHooks(tmp_path))
	nvda.waitForLog("Buffer rendered", BUFFER_BOUND)
	waitForCapture(nvda, "browse", timeout=BUFFER_BOUND)
	time.sleep(SETTLE)
	page = PopupsPage()
	settled = page.focusLog()

	step(desktop, "control+Home", "heading level 1 Keys popups page")
	step(desktop, "Tab", "Focus mode")
	desktop.typeText("ap")
	page.waitForPopupLog(["suggestions-open"])
	for chord in READING_CHORDS:
		desktop.press(chord, gap=SETTLE)
	assert page.popupLog() == ["suggestions-open"]
	# Back to browse mode, with the field keeping the focus and its list open, and browse mode's keys.
	step(desktop, "Escape", "Browse mode")
	for chord in ("Down", "Up", "h", "shift+h", *READING_CHORDS):
		desktop.press(chord, gap=SETTLE)
	assert page.popupLog() == ["suggestions-open"]

	# The menu takes the focus as it opens, which closes the list.
	step(desktop, "b", "Actions" + PREFIX_MARK)
	desktop.press("Return", gap=SETTLE)
	page.waitForPopupLog(["suggestions-open", "suggestions-closed", "menu-open"])
	time.sleep(SETTLE)
	for chord in READING_CHORDS:
		desktop.press(chord, gap=SETTLE)
	assert page.popupLog() == ["suggestions-open", "suggestions-closed", "menu-open"]
	assert page.focusLog() == settled, page.focusLog()
	# NVDA gives a menu its Escape, which closes it.
	desktop.press("Escape", gap=SETTLE)
	page.waitForPopupLog(["suggestions-open", "suggestions-closed", "menu-open", "menu-closed"])
	quitNVDA(desktop, nvda)


def test_secondKeyboardLayoutTypesOnAPage(desktop: DesktopSession, keyboard: Keyboard, tmp_path: Path):
	"""Typing in a second XKB layout group (e.g. Russian in us,ru) in focus mode delivers that
	layout's characters to Firefox rather than falling back to group 0, and toggling back to the
	first layout or to browse mode still works."""
	subprocess.run(["setxkbmap", "-layout", "us,ru", "-option", "grp:alt_shift_toggle"], check=True)
	try:
		nvda, page = startPage(desktop, tmp_path)
		enterField(desktop, nvda)

		# Switch to the second layout (Russian, XKB group 1) with Alt+Shift.
		keyboard.press("alt+shift")
		time.sleep(SETTLE)
		mark = desktop.mark()
		keyboard.type("asdf")
		page.waitForField("фыва")
		keyboard.press("shift+a")
		page.waitForField("фываФ")
		time.sleep(SETTLE)
		spoken = desktop.spokenSince(mark)
		for char in ("ф", "ы", "в", "а"):
			assert spoken.count(char) == 1, spoken

		# Switch back to the first layout (US, XKB group 0) and confirm Latin letters resume.
		keyboard.press("alt+shift")
		time.sleep(SETTLE)
		keyboard.type("ab")
		page.waitForField("фываФab")
		typedKeys = [key for key in page.log() if key != "Alt+GroupNext"]
		assert typedKeys == ["ф", "ы", "в", "а", "Ф", "a", "b"], page.log()

		# Switch to Russian again and return to browse mode: quick navigation still traps the key.
		keyboard.press("alt+shift")
		time.sleep(SETTLE)
		logged = page.log()
		stepOn(keyboard, desktop, "Escape", "Browse mode")
		waitForCapture(nvda, "browse")
		stepOn(keyboard, desktop, "control+Home", "heading level 1 Keys page")
		stepOn(keyboard, desktop, "h", "Field and link heading level 2")
		assert page.log() == logged
		assert page.field() == "фываФab"

		keyboard.press("alt+shift")
		time.sleep(SETTLE)
		quitNVDA(desktop, nvda)
	finally:
		subprocess.run(["setxkbmap", "-option", "", "-layout", "us"], check=True)


def test_blockedMainThreadLetsKeysThrough(desktop: DesktopSession, tmp_path: Path):
	nvda, page = startPage(desktop, tmp_path)
	desktop.press("Insert+shift+F11", gap=0)
	nvda.waitForLog("Blocking the main thread", 5)
	blocked = time.monotonic()
	# The key source passes captured keys once the core has been stuck as long as the watchdog takes
	# for a possible freeze.
	time.sleep(0.7)
	logged: list[str] = []
	for key, name in (("h", "h"), ("Down", "ArrowDown"), ("j", "j"), ("space", "Space")):
		pressed = time.monotonic()
		subprocess.run(["xdotool", "key", key], check=True)
		logged.append(name)
		arrived = page.waitForLog(logged, timeout=1)
		assert arrived - pressed < CAPTURE_TIMEOUT + ARRIVAL_SLACK + 0.2, (
			f"{key} came {arrived - pressed:.3f} s late"
		)
	assert time.monotonic() - blocked < BLOCK_SECONDS, "the keys were not all pressed while NVDA was blocked"
	nvda.waitForLog("The main thread is free again", BLOCK_SECONDS + 5)
	time.sleep(SETTLE)
	step(desktop, "control+Home", "heading level 1 Keys page")
	step(desktop, "h", "Field and link heading level 2")
	assert page.log() == logged
	quitNVDA(desktop, nvda)


def test_stoppedNVDALetsTheKeyboardGo(desktop: DesktopSession, tmp_path: Path):
	nvda, page = startPage(desktop, tmp_path)
	enterField(desktop, nvda)
	step(desktop, "Escape", "Browse mode")
	waitForCapture(nvda, "browse")
	# Firefox's focus stays in the field, so keys that reach the page type there. h is captured in
	# browse mode, so the X server holds the keyboard on it, with xyz behind it, until the guard lets
	# it go; none of them may be lost.
	os.kill(nvda.process.pid, signal.SIGSTOP)
	try:
		pressed = time.monotonic()
		subprocess.run(["xdotool", "key", "h"], check=True)
		desktop.typeText("xyz")
		page.waitForField("hxyz", timeout=pressed + 3 - time.monotonic())
	finally:
		os.kill(nvda.process.pid, signal.SIGCONT)
	nvda.waitForLog("Keys are read from the X display again", 10)
	waitForCapture(nvda, "browse")
	logged = page.log()
	step(desktop, "shift+h", "Field and link heading level 2")
	assert page.log() == logged
	quitNVDA(desktop, nvda)


#: Browse mode's trap for a key that is no command, as a Wine document, which does not beep by its own
#: script, has it.
TRAP_CHILD = """
import eventHandler  # noqa: F401
import browseMode
from linuxPlatform import messageSounds

played = []
messageSounds.play = played.append
browseMode.BrowseModeTreeInterceptor.script_trapNonCommandGesture(None, None)
result = played
"""


def test_aTrappedKeyBeeps(tmp_path: Path):
	"""A key browse mode traps beeps as a message beep does, rather than raising for a beep that the
	message sounds do not have."""
	done = harness.runChild(tmp_path, TRAP_CHILD, prepare="config", timeout=60)
	done.assertClean()
	assert done.value == [0], done.value


def test_guardFreesTheTopLevelWindowsGrabsToo(desktop: DesktopSession, tmp_path: Path):
	"""Alt+Tab from the page to another program, which leaves browse mode's keys grabbed on Firefox's
	top-level window; Linda stops; Alt+Tab back, and hxyz typed at once, as someone does who has not
	yet noticed. Firefox moves the focus to its window inside the top-level one, where Linda, stopped,
	cannot let go of the grabs on its parent: h is held there until the guard frees the keyboard,
	which it does by letting go of the grabs on the windows the heartbeat names and replaying the held
	press before it closes Linda's connection. None of the keys may be lost, as none was before the
	top-level window was grabbed on."""
	webSession.requireBrowseLibraries()
	desktop.startApp(desktop.fixture("gtkFixture"), title="Fixture window")
	desktopSession.activate("Fixture window")
	nvda, page = startPage(desktop, tmp_path)
	step(desktop, "control+Home", "heading level 1 Keys page")
	step(desktop, "alt+Tab", "Fixture window" + PREFIX_MARK)
	waitForCapture(nvda, "off")
	time.sleep(SETTLE)
	before = page.log()
	os.kill(nvda.process.pid, signal.SIGSTOP)
	try:
		stopped = time.monotonic()
		subprocess.run(["xdotool", "key", "alt+Tab"], check=True)
		time.sleep(0.3)
		subprocess.run(["xdotool", "type", "--delay", "40", "hxyz"], check=True)
		typedBy = time.monotonic() - stopped
		deadline = time.monotonic() + 6
		while page.log()[len(before) :] != ["h", "x", "y", "z"] and time.monotonic() < deadline:
			time.sleep(0.05)
		reached = page.log()[len(before) :]
	finally:
		os.kill(nvda.process.pid, signal.SIGCONT)
	nvda.waitForLog("Keys are read from the X display again", 10)
	quitNVDA(desktop, nvda)
	assert typedBy < 1.5, f"the keys were typed {typedBy:.2f} s after Linda stopped, after the guard"
	assert reached == ["h", "x", "y", "z"], (
		"with Linda stopped, hxyz typed in Firefox after Alt+Tab back: the guard let go of the grabs on "
		"the windows its heartbeat names, not of those on Firefox's top-level window, and the keys held "
		f"up behind h went with Linda's connection; the page had {reached}"
	)
