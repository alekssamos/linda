"""A WebKitGTK page editable as a whole, as the body of a message Evolution composes is.

WebKitGTK marks nothing in such a page editable, reports no change to its text, and gives the focus to
the page's body, which is not in the tree. Linda took it for a page to browse: it read an empty message
as blank, took what was typed for browse mode's commands and, in focus mode, said nothing.

LINDA_RIG_WM=marco nix develop . -c bash -c 'meson devenv -C build --workdir "$PWD" tests/linux/rig python3 -m pytest -q tests/linux/test_webkitEditor.py'
"""

import subprocess
import time

import desktopSession
import webSession
from desktopSession import DesktopSession

COMPOSE = "Compose fixture"
SUBJECT = "Subject edit blank"
OTHER = ("gtkFixture", "Fixture window")
EDITOR = "edit multi line"
MESSAGE = "<div>Hello Dan,</div><div>The meeting moved</div><div>Thanks</div>"
#: Seconds from starting NVDA to its first words, for a key to be answered, and for it to settle.
STARTUP_BOUND = 60.0
STEP_BOUND = 5.0
SETTLE = 0.4


def start(desktop: DesktopSession, *arguments: str) -> None:
	webSession.requireBrowseLibraries()
	app = desktop.startApp(desktop.fixture("webkitEditor", *arguments), title=COMPOSE)
	assert app.stdout.readline() == "ready\n"
	desktopSession.activate(COMPOSE)
	desktop.startNVDA(webSession.BROWSE_CONFIG)
	desktop.expect(SUBJECT, since=0, timeout=STARTUP_BOUND)
	time.sleep(SETTLE)


def step(desktop: DesktopSession, chord: str, *expected: str) -> None:
	"""Press chord; expected is all that NVDA says for it."""
	mark = desktop.mark()
	desktop.press(chord)
	desktop.expect(*expected, since=mark, timeout=STEP_BOUND)
	time.sleep(SETTLE)
	spoken = [text for text in desktop.spokenSince(mark) if text.strip()]
	assert spoken == list(expected), chord


def typed(desktop: DesktopSession, text: str) -> None:
	mark = desktop.mark()
	desktop.typeText(text)
	desktop.expect(*text, since=mark, timeout=STEP_BOUND)
	time.sleep(SETTLE)


def test_aMessageIsReadAndEdited(desktop: DesktopSession):
	start(desktop, MESSAGE)
	step(desktop, "Tab", "document", f"{EDITOR} Hello Dan,")
	step(desktop, "Down", "The meeting moved")
	step(desktop, "control+Right", "The")
	step(desktop, "Right", "m")
	step(desktop, "shift+Right", "m selected")
	step(desktop, "Home", "T", "m unselected")
	typed(desktop, "ab")
	step(desktop, "BackSpace", "b")
	step(desktop, "BackSpace", "a")
	step(desktop, "Delete", "h")
	step(desktop, "Up", "Hello Dan,")


def test_theFocusComesBackToTheMessage(desktop: DesktopSession):
	"""WebKitGTK does not say again that the page has the focus."""
	start(desktop, MESSAGE)
	step(desktop, "Tab", "document", f"{EDITOR} Hello Dan,")
	step(desktop, "shift+Tab", SUBJECT)
	step(desktop, "Tab", "document", f"{EDITOR} Hello Dan,")
	desktop.startApp(desktop.fixture(OTHER[0]), title=OTHER[1])
	desktopSession.activate(OTHER[1])
	time.sleep(SETTLE)
	mark = desktop.mark()
	desktopSession.activate(COMPOSE)
	desktop.expect(COMPOSE, "document", f"{EDITOR} Hello Dan,", since=mark, timeout=STEP_BOUND)
	time.sleep(SETTLE)
	step(desktop, "Down", "The meeting moved")


def test_aParagraphEmptiedAndTypedAgain(desktop: DesktopSession):
	"""WebKitGTK puts another paragraph in place of one that loses its last character or gets its first,
	and says nothing of the caret or the selection in it."""
	start(desktop, "<div><br></div>")
	step(desktop, "Tab", "document", f"{EDITOR} blank")
	typed(desktop, "ab")
	step(desktop, "BackSpace", "b")
	step(desktop, "BackSpace", "a")
	typed(desktop, "cd")
	step(desktop, "shift+Left", "d selected")
	step(desktop, "Right", "blank", "d unselected")
	step(desktop, "control+a", "cd selected")
	step(desktop, "BackSpace", "cd")


def test_aMessageBegunBeforeNVDA(desktop: DesktopSession):
	"""WebKitGTK does not name the page's body again for an NVDA started later."""
	webSession.requireBrowseLibraries()
	app = desktop.startApp(desktop.fixture("webkitEditor", MESSAGE), title=COMPOSE)
	assert app.stdout.readline() == "ready\n"
	desktopSession.activate(COMPOSE)
	desktop.press("Tab", "Down", "shift+Tab")
	desktop.startNVDA(webSession.BROWSE_CONFIG)
	desktop.expect(SUBJECT, since=0, timeout=STARTUP_BOUND)
	time.sleep(SETTLE)
	step(desktop, "Tab", "document", f"{EDITOR} The meeting moved")
	step(desktop, "Up", "Hello Dan,")
	step(desktop, "Down", "The meeting moved")
	typed(desktop, "ab")
	step(desktop, "BackSpace", "b")


def test_aPageThatIsNotEditableIsBrowsed(desktop: DesktopSession):
	"""The body of a page can have the focus without being editable. It gets that from a click."""
	start(desktop, MESSAGE, "readOnly")
	mark = desktop.mark()
	desktop.press("Tab")
	time.sleep(SETTLE)
	subprocess.run(["xdotool", "mousemove", "540", "420", "click", "1"], check=True)
	desktop.expect("Hello Dan,…", since=mark, timeout=STEP_BOUND)
	time.sleep(SETTLE)
	assert not any(EDITOR in text for text in desktop.spokenSince(mark))
	desktop.press("control+Home")
	time.sleep(SETTLE)
	step(desktop, "Down", "The meeting moved")
