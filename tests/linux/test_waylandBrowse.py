"""Browse mode's single letters in native Wayland browsers, Firefox, Chromium and an Electron program, on
the Wayland route: each letter is Linda's and never reaches the compositor, the whole page is in the
buffer, and in focus mode what is typed reaches the page and is echoed, with the marker absent from
Linda's log. Experiment E18 is here too: Chromium and Electron are on the accessibility desktop and read
whole with no process named orca.

Under Mutter and sway, through tests/linux/wayland-gate SCRATCH, or one of them:

	LINDA_RIG_COMPOSITOR=mutter nix develop . -c tests/linux/rig python3 -m pytest -q -s tests/linux/test_waylandBrowse.py
"""

import time
from collections.abc import Iterator
from pathlib import Path

import chromiumSession
import keysPage as browseKeys
import pytest
import webSession
from keydStandIn import code
from waylandSession import (
	BUFFER_BOUND,
	MARKER,
	USABLE_WALK,
	WaylandLinda,
	lettersKept,
	processNamed,
	socketDir,  # noqa: F401
	waitForTheWholePage,
	waylandLinda,
)

pytestmark = pytest.mark.rigSession("wayland")

#: The Electron fixture's window.
CHAT_TITLE = "Chat fixture"
#: The Electron fixture's walk, as USABLE_WALK is the usable page's.
CHAT_WALK = (
	("control+Home", "bullet same page link general"),
	("h", "main landmark general heading level 1"),
	("l", "Messages list with 2 items 1. Ala: Hello everyone"),
	("i", "2. Bartek: Good morning"),
	("b", "New message button"),
	("b", "Mute channel button"),
	("shift+b", "New message button"),
)
#: How each program is read: the walk, the letter that moves to its text field, and what Linda says
#: of the field.
PROGRAMS = {
	"firefox": (USABLE_WALK, "e", "Your name edit"),
	"chromium": (USABLE_WALK, "e", "Your name edit"),
	"electron": (CHAT_WALK, "e", "main landmark form Message general edit"),
}


def startProgram(session: WaylandLinda, program: str) -> webSession.FirefoxProcess:
	desktop = session.desktop
	if program == "firefox":
		return webSession.startFirefox(desktop, "usable.html")
	if program == "chromium":
		return chromiumSession.startChromium(desktop, "usable.html")
	return chromiumSession.startElectron(desktop, "electronChat", window=CHAT_TITLE)


@pytest.fixture
def session(tmp_path: Path, socketDir: Path) -> Iterator[WaylandLinda]:  # noqa: F811
	webSession.requireBrowseLibraries()
	with waylandLinda(tmp_path, socketDir, probe=False) as found:
		yield found


def startReading(session: WaylandLinda, program: str, tmp_path: Path) -> webSession.FirefoxProcess:
	"""Linda first, with the accessibility status off as a desktop has it before a screen reader runs, then
	the program, plainly; then its buffer built and browse mode's keys captured."""
	chromiumSession.clearAccessibilityStatus()
	nvda = session.start(
		browseKeys.browseConfig(tmp_path), plugins={"browseKeysProbe": browseKeys.PROBE_PLUGIN}
	)
	browser = startProgram(session, program)
	nvda.waitForLog("Buffer rendered", BUFFER_BOUND)
	browseKeys.waitForCapture(nvda, "browse", timeout=BUFFER_BOUND)
	time.sleep(browseKeys.SETTLE)
	return browser


@pytest.mark.parametrize("program", list(PROGRAMS))
def test_browseLettersAreLindasAndTheWholePageIsRead(session: WaylandLinda, tmp_path: Path, program: str):
	walk, toField, field = PROGRAMS[program]
	browser = startReading(session, program, tmp_path)
	nvda = session.nvda
	if program != "firefox":
		# Experiment E18: the browser joined the desktop for Linda's switching the status on alone.
		assert processNamed("orca") == []
	waitForTheWholePage(session, walk[0])
	lettersKept(session, walk)
	# The text field, in focus mode: what is typed reaches the program, and each letter is echoed.
	lettersKept(session, (walk[0], (toField, field)))
	session.step("Return", "Focus mode")
	browseKeys.waitForCapture(nvda, "focus")
	passed = session.passedMark()
	mark = session.desktop.mark()
	session.desktop.typeText(MARKER)
	time.sleep(browseKeys.SETTLE)
	assert session.pressesPassed(passed) == [code(letter) for letter in MARKER]
	assert [text for text in session.desktop.spokenSince(mark) if len(text) == 1] == list(MARKER)
	session.step("Escape", "Browse mode")
	browseKeys.waitForCapture(nvda, "browse")
	assert browser.poll() is None
	session.quit()
	assert "Trapped a key in browse mode" not in nvda.text("nvda.log")
