"""A window that registers nothing on the accessibility bus, as mpv's or a game's, is given the focus
itself and its title said, as NVDA does on Windows for a window with nothing in it (issue 134). Linda
found no active window on the bus, and a second later said "Desktop desktop pane".

fixtures/apps/plainX11Window.py is such a window: python-xlib alone, no toolkit.

A window hidden to the system tray that still says it is active, as Chromium and Electron keep saying
of Bitwarden's window once it is minimized to the tray, is not taken for the active one. Whenever Linda
has no window it knows to be active, as when the window gone to says nothing of itself, it asks every
application for the window that is active, and took the first that said so: the hidden window, when its
program is asked first, which pulled the focus into a program not on the screen. On X11 the X server
says which window is active; a frame of another program that says it is active is not.
fixtures/apps/trayWindow.py hides its window as Chromium does, and fixtures/globalPlugins/staleActive.py
makes it go on saying it is active.

LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_inaccessibleWindows.py
"""

import subprocess
import sys
import time
from pathlib import Path

import desktopSession
import harness
from desktopSession import APPS, DesktopSession

SESSION_CONFIG = harness.HERE / "fixtures" / "sessionConfig" / "nvda.ini"
STARTUP_BOUND = 60.0
GTK3 = "Fixture window"
PLAYER = "Plain player"
SECOND = "Second player"
#: The title of the window hidden to the tray.
HIDDEN = "Tray app"
DESKTOP = "Desktop desktop pane"
#: Seconds after a switch by which Linda has looked for the active window for the last time, and would
#: have said the desktop.
SETTLE = 2.0


def startPlainWindow(desktop: DesktopSession, title: str) -> subprocess.Popen:
	process = subprocess.Popen(
		[sys.executable, str(APPS / "plainX11Window.py"), title],
		stdin=subprocess.PIPE,
		stdout=subprocess.PIPE,
		text=True,
	)
	desktop._apps.append(process)
	assert process.stdout.readline() == "ready\n"
	return process


def activate(title: str) -> None:
	"""Give the keyboard to the window named title, which the bus may know nothing of."""
	subprocess.run(["wmctrl", "-F", "-a", title], check=True)


def switchTo(desktop: DesktopSession, title: str, *said: str) -> list[str]:
	"""Activate the window named title, wait until said is spoken, and give what was spoken by the time
	Linda would have given up on finding the window."""
	mark = desktop.mark()
	activate(title)
	desktop.expect(*said, since=mark)
	time.sleep(SETTLE)
	return desktop.spokenSince(mark)


def test_windowWithNothingOnTheBusIsFocusedAndNamed(tmp_path: Path):
	with DesktopSession(tmp_path / "desktop") as desktop:
		gtk3 = desktop.startApp(desktop.fixture("gtkFixture"), title=GTK3)
		assert gtk3.stdout.readline() == "ready\n"
		player = startPlainWindow(desktop, PLAYER)
		desktopSession.activate(GTK3)
		nvda = desktop.startNVDA(SESSION_CONFIG)
		desktop.expect(GTK3, since=0, timeout=STARTUP_BOUND)
		time.sleep(SETTLE)

		spoken = switchTo(desktop, PLAYER, PLAYER)
		assert DESKTOP not in spoken, spoken
		# And back to a window on the bus, which says so itself.
		spoken = switchTo(desktop, GTK3, GTK3)
		assert PLAYER not in spoken, spoken
		# Alt+Tab, as the issue has it: marco's switcher names the window, and the window is then the focus.
		mark = desktop.mark()
		desktop.press("alt+Tab")
		desktop.expect(PLAYER, since=mark)
		time.sleep(SETTLE)
		assert DESKTOP not in desktop.spokenSince(mark), desktop.spokenSince(mark)
		mark = desktop.mark()
		desktop.press("Insert+t")
		desktop.expect(PLAYER, since=mark)
		spoken = switchTo(desktop, GTK3, GTK3)

		# Between two windows neither of which is on the bus only the X server says anything.
		second = startPlainWindow(desktop, SECOND)
		spoken = switchTo(desktop, SECOND, SECOND)
		assert DESKTOP not in spoken, spoken
		spoken = switchTo(desktop, PLAYER, PLAYER)
		assert DESKTOP not in spoken and SECOND not in spoken, spoken

		# Its title is said as it changes, as a player's does with the file it plays.
		mark = desktop.mark()
		player.stdin.write("title Next file - Plain player\n")
		player.stdin.flush()
		assert player.stdout.readline() == "ok title Next file - Plain player\n"
		desktop.expect("Next file - Plain player", since=mark)

		# Linda's report of the title says it too.
		mark = desktop.mark()
		desktop.press("Insert+t")
		desktop.expect("Next file - Plain player", since=mark)

		second.stdin.write("quit\n")
		second.stdin.flush()
		second.wait(5)
		desktop.close()
		assert nvda.process.returncode == 0, nvda.describe()
		nvda.assertClean(logNames=("nvda.log",))


def test_windowWithNothingOnTheBusIsTheFocusAsLindaStarts(tmp_path: Path):
	with DesktopSession(tmp_path / "desktop") as desktop:
		gtk3 = desktop.startApp(desktop.fixture("gtkFixture"), title=GTK3)
		assert gtk3.stdout.readline() == "ready\n"
		startPlainWindow(desktop, PLAYER)
		activate(PLAYER)
		nvda = desktop.startNVDA(SESSION_CONFIG)
		desktop.expect(PLAYER, since=0, timeout=STARTUP_BOUND)
		time.sleep(SETTLE)
		assert DESKTOP not in desktop.spokenSince(0), desktop.spokenSince(0)
		desktop.close()
		assert nvda.process.returncode == 0, nvda.describe()
		nvda.assertClean(logNames=("nvda.log",))


def test_closingTheLastWindowLeavesTheDesktop(tmp_path: Path):
	with DesktopSession(tmp_path / "desktop") as desktop:
		player = startPlainWindow(desktop, PLAYER)
		activate(PLAYER)
		nvda = desktop.startNVDA(SESSION_CONFIG)
		desktop.expect(PLAYER, since=0, timeout=STARTUP_BOUND)
		time.sleep(SETTLE)
		mark = desktop.mark()
		player.stdin.write("quit\n")
		player.stdin.flush()
		player.wait(5)
		desktop.expect(DESKTOP, since=mark, timeout=SETTLE + 3)
		desktop.close()
		assert nvda.process.returncode == 0, nvda.describe()
		nvda.assertClean(logNames=("nvda.log",))


def test_aWindowHiddenToTheTrayIsNotTakenForTheActiveOne(tmp_path: Path):
	"""The program whose window is hidden to the tray, still saying it is active, is the first on the bus,
	asked first, as Bitwarden is when it was started before the program in front; switching between a
	window on the bus and one with nothing on it lands in the window gone to."""
	with DesktopSession(tmp_path / "desktop") as desktop:
		tray = desktop.startApp(desktop.fixture("trayWindow"), title=HIDDEN)
		assert tray.stdout.readline() == "ready\n"
		tray.stdin.write("hide\n")
		tray.stdin.flush()
		assert tray.stdout.readline() == "hidden\n"
		gtk3 = desktop.startApp(desktop.fixture("gtkFixture"), title=GTK3)
		assert gtk3.stdout.readline() == "ready\n"
		startPlainWindow(desktop, PLAYER)
		desktopSession.activate(GTK3)
		nvda = desktop.startNVDA(SESSION_CONFIG, env={"LINDA_STALE_ACTIVE": HIDDEN})
		desktop.expect(GTK3, since=0, timeout=STARTUP_BOUND)
		time.sleep(SETTLE)
		switchTo(desktop, PLAYER, PLAYER)
		switchTo(desktop, GTK3, GTK3)
		mark = desktop.mark()
		desktop.press("alt+Tab")
		desktop.expect(PLAYER, since=mark)
		time.sleep(SETTLE)
		assert not [text for text in desktop.spokenSince(0) if HIDDEN in text], desktop.spokenSince(0)
		desktop.close()
		assert nvda.process.returncode == 0, nvda.describe()
		nvda.assertClean(logNames=("nvda.log",))
