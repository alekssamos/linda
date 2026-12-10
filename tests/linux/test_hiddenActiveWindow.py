"""A window hidden to the system tray that still says it is active, as Chromium and Electron keep saying
of Bitwarden's window once it is minimized to the tray. Whenever Linda has no window it knows to be
active, as when the window gone to says nothing of itself in time, it asks every
application for the window that is active, and took the first that said so: the hidden window, when its
program is asked first, which pulled the focus into a program not on the screen. On X11 the X server
says which window is active; a frame of another program that says it is active is not.

fixtures/apps/trayWindow.py hides its window as Chromium does, and fixtures/globalPlugins/staleActive.py
makes it go on saying it is active. The window gone to is fixtures/apps/plainX11Window.py, which says
nothing on the bus at all, so that Linda has to ask every application each time.

nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_hiddenActiveWindow.py
"""

import time
from collections.abc import Iterator
from pathlib import Path

import desktopSession
import harness
import pytest
from desktopSession import DesktopSession
from test_altTabKeepsTheWindow import GTK3, STARTUP_BOUND
from test_inaccessibleWindows import PLAYER, SETTLE, startPlainWindow, switchTo

SESSION_CONFIG = harness.HERE / "fixtures" / "sessionConfig" / "nvda.ini"
#: The title of the window hidden to the tray.
HIDDEN = "Tray app"


@pytest.fixture
def desktop(tmp_path: Path) -> Iterator[DesktopSession]:
	"""A session whose first application has hidden its window to the tray, the window still saying it
	is active; asked first, as Bitwarden is when it was started before the program in front."""
	with DesktopSession(tmp_path / "desktop") as desktop:
		tray = desktop.startApp(desktop.fixture("trayWindow"), title=HIDDEN)
		assert tray.stdout.readline() == "ready\n"
		tray.stdin.write("hide\n")
		tray.stdin.flush()
		assert tray.stdout.readline() == "hidden\n"
		gtk3 = desktop.startApp(desktop.fixture("gtkFixture"), title=GTK3)
		assert gtk3.stdout.readline() == "ready\n"
		startPlainWindow(desktop, PLAYER)
		yield desktop


def startLinda(desktop: DesktopSession, title: str):
	nvda = desktop.startNVDA(SESSION_CONFIG, env={"LINDA_STALE_ACTIVE": HIDDEN})
	desktop.expect(title, since=0, timeout=STARTUP_BOUND)
	time.sleep(SETTLE)
	return nvda


def finish(desktop: DesktopSession, nvda) -> None:
	assert not [text for text in desktop.spokenSince(0) if HIDDEN in text], desktop.spokenSince(0)
	desktop.close()
	assert nvda.process.returncode == 0, nvda.describe()
	nvda.assertClean(logNames=("nvda.log",))


def test_switchingWindowsLandsInTheWindowGoneTo(desktop: DesktopSession):
	desktopSession.activate(GTK3)
	nvda = startLinda(desktop, GTK3)
	switchTo(desktop, PLAYER, PLAYER)
	switchTo(desktop, GTK3, GTK3)
	mark = desktop.mark()
	desktop.press("alt+Tab")
	desktop.expect(PLAYER, since=mark)
	time.sleep(SETTLE)
	finish(desktop, nvda)
