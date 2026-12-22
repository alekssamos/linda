"""Alt+Tab under marco with Alt held while the switcher names the windows, as someone listening to each
name before letting go holds it. The window left says it is inactive as the switcher takes the keyboard,
and the window chosen takes it only once Alt is let go. marco 1.26's switcher never says it is active,
so a second after the window left said so Linda found no active window and said "Desktop desktop pane"
in the middle of the switch. fixtures/globalPlugins/quietSwitcher.py makes the rig's marco 1.28, whose
switcher says it is active, quiet as 1.26's.

Input help does the same: NVDA holds the keyboard itself while it is on, and the window it was in says
it is inactive until input help is turned off. So does Remote Access while this computer controls
another, for as long as that lasts, so while the keyboard is held Linda must not keep asking every
application for an active window, nor keep its main thread pumping: fixtures/globalPlugins/countPumps.py
counts both.

nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_altTabKeepsTheWindow.py
"""

import json
import subprocess
import time
from contextlib import closing
from pathlib import Path

import desktopSession
import harness
import pytest
from desktopSession import DesktopSession
from Xlib import X, display
from Xlib.keysymdef.xf86 import XK_XF86_AudioLowerVolume

SESSION_CONFIG = harness.HERE / "fixtures" / "sessionConfig" / "nvda.ini"
#: Seconds from starting NVDA to its first words; a start under the rig takes about three.
STARTUP_BOUND = 60.0
GTK3 = "Fixture window"
GTK4 = "GTK4 fixture"
#: How Linda says that title.
GTK4_SAID = "GTK 4 fixture"
DESKTOP = "Desktop desktop pane"
#: Seconds after Alt is let go by which the window chosen has said it is active, or the desktop has been
#: given the focus.
SETTLE = 1.5


def test_volumeShortcutsLeaveTheWindowQuiet(tmp_path: Path):
	"""A grab by MATE's media keys makes GTK deactivate and reactivate the same window,
	including for the quiet volume shortcut with Alt held. No switcher named a window.
	"""
	with DesktopSession(tmp_path / "desktop") as desktop, closing(display.Display()) as media:
		gtk = desktop.startApp(desktop.fixture("gtkFixture"), title=GTK3)
		assert gtk.stdout.readline() == "ready\n"
		desktopSession.activate(GTK3)
		nvda = desktop.startNVDA(SESSION_CONFIG)
		desktop.expect(GTK3, "Press me button Does nothing Alt plus P", since=0, timeout=STARTUP_BOUND)
		time.sleep(SETTLE)
		root = media.screen().root
		code = media.keysym_to_keycode(XK_XF86_AudioLowerVolume)
		assert code
		root.grab_key(code, X.AnyModifier, False, X.GrabModeAsync, X.GrabModeAsync)
		media.sync()
		for shortcut in ("XF86AudioLowerVolume", "alt+XF86AudioLowerVolume"):
			mark = desktop.mark()
			subprocess.run(["xdotool", "keydown", shortcut], check=True)
			try:
				# Keep the grab through the pump that handles the deactivation.
				time.sleep(0.25)
			finally:
				subprocess.run(["xdotool", "keyup", shortcut], check=True)
			time.sleep(SETTLE)
			events = [media.next_event().type for _ in range(media.pending_events())]
			assert X.KeyPress in events and X.KeyRelease in events
			assert not desktop.spokenSince(mark), desktop.spokenSince(mark)
		mark = desktop.mark()
		desktop.press("Tab")
		desktop.expect("Enable sound check box not checked Alt plus E", since=mark)
		desktop.close()
		assert nvda.process.returncode == 0, nvda.describe()
		nvda.assertClean(logNames=("nvda.log",))


@pytest.mark.parametrize("quietSwitcher", [False, True])
def test_switchBackToTheSameWindowIsAnnounced(tmp_path: Path, quietSwitcher: bool):
	# marco's switcher never takes the focus, so a switch that goes round and ends in the window it
	# started from gave Linda the focus it already had, which it dropped as a repeat: nothing was said
	# as Alt was let go. On Windows the task switcher has the focus in between, and NVDA announces the
	# window again.
	with DesktopSession(tmp_path / "desktop") as desktop:
		gtk4 = desktop.startApp(desktop.fixture("gtk4"), title=GTK4)
		assert gtk4.stdout.readline() == "ready\n"
		gtk3 = desktop.startApp(desktop.fixture("gtkFixture"), title=GTK3)
		assert gtk3.stdout.readline() == "ready\n"
		desktopSession.activate(GTK3)
		env = {"LINDA_QUIET_SWITCHER": "1"} if quietSwitcher else {}
		nvda = desktop.startNVDA(SESSION_CONFIG, env=env)
		desktop.expect(GTK3, since=0, timeout=STARTUP_BOUND)
		time.sleep(SETTLE)
		mark = desktop.mark()
		subprocess.run(["xdotool", "keydown", "alt"], check=True)
		try:
			subprocess.run(["xdotool", "key", "Tab"], check=True)
			desktop.expect(GTK4_SAID, since=mark)
			subprocess.run(["xdotool", "key", "Tab"], check=True)
			desktop.expect(GTK4_SAID, GTK3, since=mark)
			time.sleep(0.3)
			released = desktop.mark()
		finally:
			subprocess.run(["xdotool", "keyup", "alt"], check=True)
		desktop.expect(GTK3, "Press me button Does nothing Alt plus P", since=released)
		time.sleep(SETTLE)
		spoken = desktop.spokenSince(released)
		assert spoken == [GTK3, "Press me button Does nothing Alt plus P"], spoken
		desktop.close()
		assert nvda.process.returncode == 0, nvda.describe()
		nvda.assertClean(logNames=("nvda.log",))


#: What NVDA says as input help is turned on and off.
INPUT_HELP_ON = "input help on\N{HORIZONTAL ELLIPSIS}"
INPUT_HELP_OFF = "input help off"


#: Seconds the keyboard is held for while the work Linda does is counted.
WAIT = 5.0
#: How many more pumps Linda may make in WAIT with the keyboard held than in WAIT with nothing going on:
#: a look at whether Alt is still held every quarter of a second, and room for a few events.
MORE_PUMPS = WAIT / 0.25 + 5


def counts(path: Path) -> dict[str, int]:
	return json.loads(path.read_text())


@pytest.mark.parametrize("how", ["inputHelp", "switcher"])
def test_noWorkWhileTheKeyboardIsHeld(tmp_path: Path, how: str):
	counter = tmp_path / "counts.json"
	with DesktopSession(tmp_path / "desktop") as desktop:
		gtk4 = desktop.startApp(desktop.fixture("gtk4"), title=GTK4)
		assert gtk4.stdout.readline() == "ready\n"
		gtk3 = desktop.startApp(desktop.fixture("gtkFixture"), title=GTK3)
		assert gtk3.stdout.readline() == "ready\n"
		desktopSession.activate(GTK3)
		env = {"LINDA_COUNT_PUMPS": str(counter), "LINDA_QUIET_SWITCHER": "1"}
		nvda = desktop.startNVDA(SESSION_CONFIG, env=env)
		desktop.expect(GTK3, since=0, timeout=STARTUP_BOUND)
		time.sleep(SETTLE)
		before = counts(counter)
		time.sleep(WAIT)
		idle = {name: value - before[name] for name, value in counts(counter).items()}
		mark = desktop.mark()
		if how == "inputHelp":
			desktop.press("Insert+1")
			desktop.expect(INPUT_HELP_ON, since=mark)
		else:
			subprocess.run(["xdotool", "keydown", "alt"], check=True)
			subprocess.run(["xdotool", "key", "Tab"], check=True)
			desktop.expect(GTK4_SAID, since=mark)
		try:
			# The window left has said it is inactive, and Linda's first looks for another are over.
			time.sleep(SETTLE)
			before = counts(counter)
			time.sleep(WAIT)
			after = counts(counter)
		finally:
			if how == "inputHelp":
				desktop.press("Insert+1")
				desktop.expect(INPUT_HELP_OFF, since=mark)
			else:
				subprocess.run(["xdotool", "keyup", "alt"], check=True)
		time.sleep(SETTLE)
		work = {name: after[name] - before[name] for name in after}
		assert work["scans"] == 0, (work, idle)
		assert work["pumps"] <= idle["pumps"] + MORE_PUMPS, (work, idle)
		assert DESKTOP not in desktop.spokenSince(mark), desktop.spokenSince(mark)
		desktop.close()
		assert nvda.process.returncode == 0, nvda.describe()
		nvda.assertClean(logNames=("nvda.log",))


def test_duplicateTitlesSpokenOnEveryTab(tmp_path: Path):
	"""Alt+Tab through windows that share the exact same title speaks the title on every Tab press,
	and speaks distinct titles once without duplication (issue 59)."""
	same = "Same Title"
	other = "Other Title"
	windowScript = tmp_path / "window.py"
	windowScript.write_text(
		"import sys, gi\n"
		'gi.require_version("Gtk", "3.0")\n'
		"from gi.repository import Gtk\n"
		"w = Gtk.Window(title=sys.argv[1])\n"
		"w.set_default_size(300, 200)\n"
		'w.add(Gtk.Button(label="OK"))\n'
		'w.connect("destroy", Gtk.main_quit)\n'
		"w.show_all()\n"
		'print("ready", flush=True)\n'
		"Gtk.main()\n",
	)
	with DesktopSession(tmp_path / "desktop") as desktop:
		first = desktop.startApp(["python3", str(windowScript), same], title=same)
		assert first.stdout.readline() == "ready\n"
		second = desktop.startApp(["python3", str(windowScript), same], title=same)
		assert second.stdout.readline() == "ready\n"
		third = desktop.startApp(["python3", str(windowScript), other], title=other)
		assert third.stdout.readline() == "ready\n"
		desktopSession.activate(other)
		nvda = desktop.startNVDA(SESSION_CONFIG)
		desktop.expect(other, since=0, timeout=STARTUP_BOUND)
		time.sleep(SETTLE)

		spokenSteps: list[list[str]] = []
		subprocess.run(["xdotool", "keydown", "alt"], check=True)
		try:
			for expected in (same, same, other, same, same):
				mark = desktop.mark()
				subprocess.run(["xdotool", "key", "Tab"], check=True)
				desktop.expect(expected, since=mark, timeout=3.0)
				time.sleep(0.25)
				spokenSteps.append(desktop.spokenSince(mark))
		finally:
			subprocess.run(["xdotool", "keyup", "alt"], check=True)
		time.sleep(SETTLE)

		assert spokenSteps == [[same], [same], [other], [same], [same]], spokenSteps
		desktop.close()
		assert nvda.process.returncode == 0, nvda.describe()
		nvda.assertClean(logNames=("nvda.log",))
