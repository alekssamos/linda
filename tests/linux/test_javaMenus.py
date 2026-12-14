"""Java Swing programs read through the Java ATK wrapper, as a JetBrains IDE is. Menus walked with the
keyboard (issue 13): Swing keeps the keyboard focus on the window's root pane while a menu is open, and
the wrapper says which item is highlighted with a focus of its own. Backspace in a text area (issue 25):
the wrapper's text-changed event for a deletion carries the text that follows it once it is made, not
the text it removed, so NVDA said the character after the one deleted, or nothing at the end.

LINDA_JAVA=/path/to/bin/java LINDA_JAVA_ATK_WRAPPER=/path/to/java-atk-wrapper \
nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_javaMenus.py

LINDA_JAVA names a JDK's java, which runs the fixtures from their source, and LINDA_JAVA_ATK_WRAPPER the
wrapper's installation, with lib/libatk-wrapper.so and share/java/java-atk-wrapper.jar.
"""

import os
import time
from pathlib import Path

import desktopSession
import harness
import pytest
from desktopSession import DesktopSession

SESSION_CONFIG = harness.HERE / "fixtures" / "sessionConfig" / "nvda.ini"
MENUS = harness.HERE / "fixtures" / "apps" / "javaMenus.java"
MENUS_TITLE = "Java menus"
EDITOR = harness.HERE / "fixtures" / "apps" / "javaEditor.java"
EDITOR_TITLE = "Java editor"
#: Seconds from starting NVDA to its first words; a start under the rig takes about three.
STARTUP_BOUND = 60.0
#: Seconds a JVM takes to show a fixture's window, which it compiles first.
JAVA_START_BOUND = 60.0
#: Seconds with nothing new spoken after which NVDA is taken to have finished speaking.
QUIET = 0.8

pytestmark = pytest.mark.needsVariable("LINDA_JAVA_ATK_WRAPPER")


def _start(desktop: DesktopSession, fixture: Path, title: str, *args: str, focus: str) -> None:
	"""Start a fixture through the wrapper, give it the keyboard, start NVDA and wait until it has said
	the window and focus, the start of what it says for the focused control."""
	wrapper = Path(os.environ["LINDA_JAVA_ATK_WRAPPER"])
	command = [
		os.environ.get("LINDA_JAVA", "java"),
		"-cp",
		str(wrapper / "share" / "java" / "java-atk-wrapper.jar"),
		f"-Djava.library.path={wrapper / 'lib'}",
		"-Djavax.accessibility.assistive_technologies=org.GNOME.Accessibility.AtkWrapper",
		str(fixture),
		*args,
	]
	app = desktop.startApp(command, title=title, timeout=JAVA_START_BOUND)
	assert app.stdout.readline() == "ready\n"
	desktopSession.activate(title)
	desktop.startNVDA(SESSION_CONFIG)
	desktop.expect(title, focus, since=0, timeout=STARTUP_BOUND)
	_waitForQuiet(desktop)


def _startMenus(desktop: DesktopSession, *args: str) -> None:
	_start(desktop, MENUS, MENUS_TITLE, *args, focus="Press me button")


def _waitForQuiet(desktop: DesktopSession, limit: float = 10) -> None:
	"""Wait until NVDA has said nothing new for QUIET seconds."""
	end = time.monotonic() + limit
	count = desktop.mark()
	last = time.monotonic()
	while time.monotonic() < end:
		time.sleep(0.05)
		now = desktop.mark()
		if now != count:
			count, last = now, time.monotonic()
		elif time.monotonic() - last >= QUIET:
			return


def _step(desktop: DesktopSession, key: str, *expected: str) -> None:
	"""Press key; expected, and nothing more, is what NVDA says. A character spelt ends in an empty speak
	record, which is left out."""
	mark = desktop.mark()
	desktop.press(key)
	if expected:
		desktop.expect(*expected, since=mark)
	_waitForQuiet(desktop)
	assert [s for s in desktop.spokenSince(mark) if s.strip()] == list(expected), desktop.spokenSince(mark)


def _type(desktop: DesktopSession, text: str) -> None:
	desktop.typeText(text)
	_waitForQuiet(desktop)


def _closeClean(desktop: DesktopSession) -> None:
	nvda = desktop.nvda
	desktop.close()
	assert nvda.process.returncode == 0, nvda.describe()
	nvda.assertClean(logNames=("nvda.log",))


def test_menuBar(desktop: DesktopSession):
	"""F10 opens the File menu, which Swing opens with no item highlighted; the arrows go through its
	items, into its submenu and out of it again, and across to the next menu, and Escape closes it."""
	_startMenus(desktop, "lightweight")
	# Swing says a menu is checked while it is open, and that is read as it says it.
	_step(desktop, "F10", "File checked sub Menu 1 of 2")
	_step(desktop, "Down", "New 1 of 4")
	_step(desktop, "Down", "Open 2 of 4")
	_step(desktop, "Down", "Recent checked sub Menu 3 of 4")
	_step(desktop, "Right", "First project 1 of 2")
	# Left closes the submenu and Swing highlights its menu again, which the wrapper does not announce.
	_step(desktop, "Left", "Recent checked sub Menu 3 of 4")
	_step(desktop, "Right", "First project 1 of 2")
	_step(desktop, "Down", "Second project 2 of 2")
	_step(desktop, "Escape", "Press me button")
	_step(desktop, "F10", "File checked sub Menu 1 of 2")
	_step(desktop, "Right", "Edit checked sub Menu 2 of 2")
	_step(desktop, "Down", "Cut 1 of 2")
	_step(desktop, "Left", "File checked sub Menu 1 of 2")
	_step(desktop, "Escape", "Press me button")
	_closeClean(desktop)


def test_submenuOfPopupItems(desktop: DesktopSession):
	"""A submenu whose items give its popup menu as their parent, as New in a JetBrains IDE's File menu
	does (issue 13), its items in a window of their own: Left closes it and says the window and the
	submenu again, and Escape, which closes every menu, says the window and the button, nothing of the
	submenu."""
	_startMenus(desktop, "heavyweight", "popupItems")
	_step(desktop, "F10", "File checked sub Menu 1 of 2")
	_step(desktop, "Down", "New 1 of 4")
	_step(desktop, "Down", "Open 2 of 4")
	_step(desktop, "Down", "Recent checked sub Menu 3 of 4")
	_step(desktop, "Right", "First project 1 of 2")
	_step(desktop, "Down", "Second project 2 of 2")
	_step(desktop, "Left", MENUS_TITLE, "Recent checked sub Menu 3 of 4")
	_step(desktop, "Right", "First project 1 of 2")
	_step(desktop, "Escape", MENUS_TITLE, "Press me button")
	_closeClean(desktop)


def test_popupMenu(desktop: DesktopSession):
	"""Shift+F10 opens the button's popup menu, which Swing opens with no item highlighted, and says
	nothing of the root pane the keyboard focus goes to; the arrows go through its items, whose parent is
	the popup menu, into its submenu and back out again (issue 13)."""
	_startMenus(desktop, "lightweight", "popupItems")
	_step(desktop, "shift+F10")
	_step(desktop, "Down", "Alpha 1 of 4")
	_step(desktop, "Down", "Beta 2 of 4")
	_step(desktop, "Down", "More checked sub Menu 3 of 4")
	_step(desktop, "Right", "One 1 of 2")
	_step(desktop, "Left", "More checked sub Menu 3 of 4")
	_step(desktop, "Down", "Gamma 4 of 4")
	_step(desktop, "Up", "More checked sub Menu 3 of 4")
	_step(desktop, "Escape", "Press me button")
	_closeClean(desktop)


def test_backspaceSaysWhatItDeleted(desktop: DesktopSession):
	"""Backspace in a text area says the character it deleted: at the end of the text, where there is none
	after it; after typing over a selection, the character typed, not the one it replaced, as the wrapper
	reports a change as the difference in length, so the replacement of one character by one reaches NVDA
	as nothing, and that of three by one as a deletion of two; with text after the caret, not the
	character after it; and at the start of a line, the line break it joined."""
	_start(desktop, EDITOR, EDITOR_TITLE, focus="Notes…")
	_type(desktop, "kot")
	_step(desktop, "BackSpace", "t")
	_step(desktop, "BackSpace", "o")

	_type(desktop, "ot")
	_step(desktop, "shift+Left", "t selected")
	_type(desktop, "x")
	_step(desktop, "BackSpace", "x")
	_step(desktop, "BackSpace", "o")
	_type(desktop, "abcd")
	_step(desktop, "shift+Left", "d selected")
	_step(desktop, "shift+Left", "c selected")
	_step(desktop, "shift+Left", "b selected")
	_type(desktop, "y")
	_step(desktop, "BackSpace", "y")
	_step(desktop, "BackSpace", "a")

	_type(desktop, "ot")
	_step(desktop, "Left", "t")
	_step(desktop, "BackSpace", "o")
	_step(desktop, "End", "blank")
	_type(desktop, "\npies")
	_step(desktop, "Home", "p")
	_step(desktop, "BackSpace", "line feed")
	_closeClean(desktop)
