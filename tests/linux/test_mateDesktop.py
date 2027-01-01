"""MATE's own programs walked with the keyboard, as someone using Linda as their only screen reader
walks them: what NVDA says for each step, compared with what it says for the same kind of control on
Windows, in Caja, GTK's file dialog, notifications, windows and workspaces coming and going, and
marco's window switcher, with keys pressed on the rig's display under marco.

nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_mateDesktop.py

The transcript holds what the synthesizer is given after symbols are spoken as words, so "a.txt" is
"a dot txt" and "Alt+N" is "Alt plus N".
"""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import desktopSession
import harness
from desktopSession import DesktopSession, step
from mateApps import SESSION_CONFIG, WINDOW_TIMEOUT, makeFolder, startPluma

#: Seconds from starting NVDA to its first words; a start under the rig takes about three.
STARTUP_BOUND = 60.0
TERMINAL = "Terminal fixture"
#: Seconds from Tab, Alt held, to the window marco's switcher chose being named; about 0.05 s.
SWITCHER_BOUND = 0.3
#: Seconds after which a letter starts a new first-letter search rather than adding to the prefix:
#: NVDAObjects.AtSpi.typeAhead.TIMEOUT, and a little more.
NEW_SEARCH = 1.2


def switchWorkspace(desktop: DesktopSession, arrow: str, workspace: str, *expected: str) -> None:
	"""Press Control+Alt+arrow holding Control and Alt until NVDA names workspace, then wait for
	expected.

	marco shows the popup that names the workspace only if Alt is still down when it handles the
	arrow, as it is for a person. xdotool's chord lets go of Alt some 12 ms after the arrow, which a
	busy marco misses, and then switches with nothing named."""
	mark = desktop.mark()
	subprocess.run(["xdotool", "keydown", "control+alt"], check=True)
	try:
		desktop.press(arrow)
		desktop.expect(workspace, since=mark)
	finally:
		subprocess.run(["xdotool", "keyup", "control+alt"], check=True)
	desktop.expect(workspace, *expected, since=mark)


def startNVDA(desktop: DesktopSession, *expected: str) -> harness.Launch:
	"""Start NVDA and wait for expected."""
	nvda = desktop.startNVDA(SESSION_CONFIG)
	desktop.expect(*expected, since=0, timeout=STARTUP_BOUND)
	return nvda


def assertQuitCleanly(desktop: DesktopSession, nvda: harness.Launch) -> None:
	desktop.close()
	assert nvda.process.returncode == 0, nvda.describe()
	nvda.assertClean(logNames=("nvda.log",))


def checkIconSelection(desktop: DesktopSession, last: str) -> None:
	# Leave the first icon selected while moving the cursor and toggling the last.
	step(desktop, "control+End", last)
	mark = step(desktop, "control+space", "selected")
	step(desktop, "control+space", "not selected")
	assert desktop.spokenSince(mark) == ["selected", "not selected"]


def test_cajaIconSelection(desktop: DesktopSession, tmp_path: Path):
	"""Caja reports selection on the view, even when the focused icon is only one of several selected."""
	folder = makeFolder(tmp_path / "docs", "apple.txt", "banana.txt")
	desktop.startApp(["caja", "--no-desktop", str(folder)], title="docs", timeout=WINDOW_TIMEOUT)
	desktopSession.activate("docs")
	nvda = startNVDA(desktop, "docs", "Icon View list")
	step(desktop, "Home", "apple dot txt 1 of 2")
	checkIconSelection(desktop, "banana dot txt not selected 2 of 2")
	step(desktop, "control+3", "Icon View list", "apple dot txt 1 of 2")
	checkIconSelection(desktop, "banana dot txt not selected 2 of 2")
	assertQuitCleanly(desktop, nvda)


def test_cajaDesktopIconSelection(desktop: DesktopSession):
	desktop.startApp(
		["caja", "--force-desktop", "--no-default-window"], title="Desktop", timeout=WINDOW_TIMEOUT
	)
	# Marco leaves the desktop window in the background when Caja starts.
	subprocess.run(["xdotool", "search", "--onlyvisible", "--class", "caja", "windowfocus", "%1"], check=True)
	nvda = startNVDA(desktop, "Desktop", "Icon View list")
	step(desktop, "Home", "Computer…")
	checkIconSelection(desktop, "Trash not selected…")
	assertQuitCleanly(desktop, nvda)


def test_cajaFindsFilesByFirstLetter(desktop: DesktopSession, tmp_path: Path):
	"""A letter typed in Caja's icon and list views moves to the next file it begins, as in Windows
	Explorer, where Caja would open its search box (issue 130); the file found is selected, so that
	Return opens it."""
	folder = makeFolder(tmp_path / "docs", "sub/", "apple.txt", "banana.txt", "berry.txt", "cherry.txt")
	(folder / "sub" / "inner.txt").write_text("x")
	desktop.startApp(["caja", "--no-desktop", str(folder)], title="docs", timeout=WINDOW_TIMEOUT)
	desktopSession.activate("docs")
	nvda = startNVDA(desktop, "docs", "Icon View list")

	# The view has the focus as the folder opens, and none of its files.
	step(desktop, "b", "banana dot txt 3 of 5")
	step(desktop, "b", "berry dot txt 4 of 5")
	# The context menu opens on no item, as GTK's do, and closing it gives the file back.
	step(desktop, "shift+F10", "menu")
	step(desktop, "Down", "Open…")
	step(desktop, "Escape", "docs", "berry dot txt 4 of 5")
	time.sleep(NEW_SEARCH)
	step(desktop, "s", "sub 1 of 5")
	# Into a folder and back, which Caja does in the same view without moving the focus.
	step(desktop, "Return", "sub")
	# Caja renames its window before it has filled the view, and a key in the first tens of
	# milliseconds after does nothing, with no screen reader running too.
	time.sleep(0.5)
	step(desktop, "Down", "inner dot txt 1 of 1")
	step(desktop, "alt+Up", "docs", "sub 1 of 5")

	step(desktop, "control+2", "List View list")
	# Caja is still filling the new view when it says it has the focus.
	time.sleep(0.5)
	# Its rows are a tree's, whose level is said where it changes, as on Windows.
	step(desktop, "c", "level 1 cherry dot txt; Size: …")
	time.sleep(NEW_SEARCH)
	step(desktop, "a", "apple dot txt; Size: …")
	assertQuitCleanly(desktop, nvda)


def test_cajaFirstLetterAsAFolderOpens(desktop: DesktopSession, tmp_path: Path):
	"""As soon as Caja names a folder, a letter searches its files without opening the search entry (#263)."""
	folder = makeFolder(tmp_path / "Documents", "Downloads/", "other.txt")
	# Both folders have the same number of files. The names read in the first no longer apply.
	makeFolder(folder / "Downloads", "Empty/", "Target.txt")
	desktop.startApp(["caja", "--no-desktop", str(folder)], title="Documents", timeout=WINDOW_TIMEOUT)
	desktopSession.activate("Documents")
	nvda = startNVDA(desktop, "Documents", "Icon View list")
	step(desktop, "d", "Downloads 1 of 2")
	mark = desktop.mark()
	desktop.press("Return", gap=0)
	desktop.expect("Downloads", since=mark)
	mark = step(desktop, "t", "Target dot txt 2 of 2")
	step(desktop, "Insert+Tab", "Target dot txt list item focused selected 2 of 2")
	assert not any(line.startswith("edit") for line in desktop.spokenSince(mark))

	# An empty folder is still announced, and an unmatched letter leaves the focus on the view.
	step(desktop, "Home", "Empty 1 of 2")
	step(desktop, "Return", "Empty")
	mark = desktop.mark()
	desktop.press("z")
	step(desktop, "Insert+Tab", "Icon View list focused")
	assert desktop.spokenSince(mark) == ["Icon View list focused"]
	step(desktop, "alt+Up", "Downloads", "Empty 1 of 2")
	assertQuitCleanly(desktop, nvda)


def test_cajaSelectsTheFolderLeftAfterASlowAnswerOrAQuickMove(desktop: DesktopSession, tmp_path: Path):
	"""Going up a folder, Caja selects the folder left in its view, whose focus stays on the view, and
	that folder is still spoken: after Caja answered a call late, as any program does now and then; and
	within the second after the first move in a list view Caja has just built, which tells of its current
	row twice, a millisecond apart, or of the row the cursor sat on and then the row reached, and is one
	key, no flood."""
	folder = makeFolder(tmp_path / "docs", "sub/", "alpha.txt")
	makeFolder(folder / "sub", "a.txt", "b.txt")
	caja = desktop.startApp(
		["caja", "--no-desktop", str(folder / "sub")], title="sub", timeout=WINDOW_TIMEOUT
	)
	desktopSession.activate("sub")
	nvda = startNVDA(desktop, "sub", "Icon View list")
	step(desktop, "Down", "a dot txt 1 of 2")
	before = len(nvda.text("nvda.log"))
	caja.send_signal(signal.SIGSTOP)
	try:
		mark = desktop.mark()
		desktop.press("Insert+t", gap=0.15)
	finally:
		caja.send_signal(signal.SIGCONT)
	desktop.expect("sub", since=mark)
	# That the case is the one meant: nothing else shows that Caja answered late.
	assert "slow answer" in nvda.text("nvda.log")[before:], "Caja answered nothing late"
	step(desktop, "alt+Up", "docs", "sub 1 of 2")

	# Past the seconds for which a program that answered late is watched for floods.
	time.sleep(2)
	step(desktop, "Return", "sub")
	time.sleep(0.5)
	step(desktop, "control+2", "List View list")
	# Caja is still filling the new view when it says it has the focus.
	time.sleep(0.5)
	step(desktop, "Down", "level 1 a dot txt; Size: …")
	step(desktop, "control+1", "Icon View list")
	step(desktop, "alt+Up", "docs", "sub 1 of 2")
	assertQuitCleanly(desktop, nvda)


def test_gtkFileDialog(desktop: DesktopSession):
	folder = makeFolder(Path.home() / "dialogs", "sub/", "a.txt", "b.txt")
	startPluma(desktop, folder / "a.txt")
	nvda = startNVDA(desktop, "a dot txt (  slash dialogs) - Pluma", "edit multi line hello")

	# GTK's open dialog, with its files spoken as a Windows list view's.
	step(desktop, "control+o", "Open Files dialog", "Files list")
	step(desktop, "Down", "b dot txt; Size: 6 bytes; Type: …")
	step(desktop, "Tab", "Character Encoding: combo box Automatically Detected collapsed Alt plus H")
	step(desktop, "Escape", "a dot txt (  slash dialogs) - Pluma", "edit multi line hello")
	assertQuitCleanly(desktop, nvda)


def notificationDaemon() -> list[str]:
	"""The command that runs mate-notification-daemon, which its package keeps in libexec, off PATH; the
	dev shell names the package in XDG_DATA_DIRS for its settings schemas."""
	for directory in os.environ.get("XDG_DATA_DIRS", "").split(":"):
		if "-mate-notification-daemon-" in directory:
			daemon = Path(directory.split("/share/")[0]) / "libexec" / "mate-notification-daemon"
			if daemon.is_file():
				return [str(daemon)]
	raise AssertionError("mate-notification-daemon is not in the dev shell")


def test_notifications(desktop: DesktopSession):
	folder = makeFolder(Path.home() / "notify", "a.txt")
	daemon = subprocess.Popen(notificationDaemon(), stderr=subprocess.DEVNULL)
	try:
		startPluma(desktop, folder / "a.txt")
		nvda = startNVDA(desktop, "a dot txt (  slash notify) - Pluma", "edit multi line hello")
		# Spoken as NVDA speaks a Windows toast: the title and the text, once, and the focus stays.
		mark = desktop.mark()
		subprocess.run(["notify-send", "Backup finished", "All 12 files were copied."], check=True)
		desktop.expect("Backup finished All 12 files were copied.", since=mark)
		subprocess.run(["notify-send", "Second", "Another one."], check=True)
		desktop.expect("Second Another one.", since=mark)
		time.sleep(1)
		spoken = desktop.spokenSince(mark)
		assert spoken == ["Backup finished All 12 files were copied.", "Second Another one."], spoken
		# Nothing takes the keyboard focus while Insert is held, and a query keeps the focused state.
		step(desktop, "Insert+Tab", "edit focused multi line hello")
		assertQuitCleanly(desktop, nvda)
	finally:
		daemon.terminate()
		daemon.wait(5)


def test_windowsComingAndGoing(desktop: DesktopSession):
	folder = makeFolder(Path.home() / "windows", "sub/", "a.txt")
	desktop.startApp(["caja", "--no-desktop", str(folder)], title="windows", timeout=WINDOW_TIMEOUT)
	startPluma(desktop, folder / "a.txt")
	nvda = startNVDA(desktop, "a dot txt (  slash windows) - Pluma", "edit multi line hello")

	# Switching workspaces, which marco names in a popup gone before its name can be read back; an
	# empty workspace leaves the desktop with the focus.
	switchWorkspace(desktop, "Right", "Workspace 2", "Desktop desktop pane")
	switchWorkspace(
		desktop, "Left", "Workspace 1", "a dot txt (  slash windows) - Pluma", "edit multi line hello"
	)

	# The focused application quits, and the window marco gives the keyboard to is read.
	step(desktop, "control+q", "windows", "Icon View list")

	# The last window closes, and the desktop has the focus.
	step(desktop, "control+w", "Desktop desktop pane")
	assertQuitCleanly(desktop, nvda)


def test_altTabNamesTheChoiceWithoutWaitingOnABusyProgram(tmp_path: Path):
	"""Alt held, Tab names the window marco's switcher chose at once, though a program on the bus before
	marco answers each call 0.1 to 0.2 s late. Linda looks for the active window, asking every program,
	when the window left says it is inactive, which must not hold up the name."""
	busy = subprocess.Popen(
		[sys.executable, str(desktopSession.APPS / "busyList.py")],
		stdin=subprocess.PIPE,
		stdout=subprocess.PIPE,
		text=True,
	)
	try:
		assert busy.stdout.readline() == "ready\n"
		with DesktopSession(tmp_path / "desktop") as desktop:
			# A fixture asks for the keyboard as it says it is ready, so the terminal is started after
			# that, or the fixture can take the keyboard back from it.
			fixture = desktop.startApp(desktop.fixture("gtkFixture"), title="Fixture window")
			assert fixture.stdout.readline() == "ready\n"
			desktop.startApp(desktop.fixture("terminal"), title=TERMINAL, timeout=WINDOW_TIMEOUT)
			desktopSession.activate(TERMINAL)
			nvda = startNVDA(desktop, TERMINAL)
			busy.stdin.write("busy 300 0.1\n")
			busy.stdin.flush()
			waits = []
			for chosen in ("Fixture window", TERMINAL) * 3:
				mark = desktop.mark()
				subprocess.run(["xdotool", "keydown", "alt"], check=True)
				try:
					pressed = time.monotonic()
					subprocess.run(["xdotool", "key", "Tab"], check=True)
					desktop.expect(chosen, since=mark)
					waits.append(nvda.spoken()[mark]["t"] - pressed)
					time.sleep(0.5)
				finally:
					subprocess.run(["xdotool", "keyup", "alt"], check=True)
				desktop.expect(chosen, chosen, since=mark)
				time.sleep(1)
			assert max(waits) < SWITCHER_BOUND, waits
			assertQuitCleanly(desktop, nvda)
	finally:
		busy.kill()
		busy.wait()
