"""NVDA's dialogs on a Wayland display: one left behind another window is brought back by being mapped
again, a modal one without its loop ending, and one the compositor does not give the keyboard says how
to reach it.

The set-up is test_waylandMenu.py's, from waylandSession: Linda natively beside the GTK 4 key probe, a
plugin of the test's own that opens and raises NVDA's windows and records what it sees, and an AT-SPI
listener.

tests/linux/wayland-gate SCRATCH runs this file under Mutter and sway:

nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_waylandDialogs.py
"""

import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from waylandSession import ACTIVATION_BOUND, MENU_TITLE, Lines, WaylandSession

SETTINGS = "Linda Settings"
QUESTION = "Probe question"
#: What Linda says of a window of its own the compositor did not give the keyboard, as the transcript has
#: it, with the plus sign spoken.
NOT_REACHED = "Linda's window opened but did not get the keyboard. Press Alt plus Tab to reach it."
#: Seconds after which the line about an unreached window has had every chance to be said again.
REPEAT_WINDOW = 3.0


@pytest.fixture
def session(tmp_path: Path) -> Iterator[WaylandSession]:
	opened = WaylandSession(tmp_path / "session")
	try:
		yield opened
	finally:
		opened.close()


def lindaActivated(session: WaylandSession, title: str, since: float, timeout: float = 5) -> dict:
	return session.listener.activation(
		lambda event: event["pid"] == session.lindaID and event["name"].startswith(title),
		since=since,
		timeout=timeout,
	)


#: A GTK 4 window of its own, which says when it is active; the key probe is a unique application, whose
#: second copy would only present the first.
COVER = """\
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, Gtk


def activate(application):
	window = Gtk.ApplicationWindow(application=application, title="Cover")
	window.set_child(Gtk.Button(label="Covering"))
	window.connect("notify::is-active", lambda w, _p: w.is_active() and print("active", flush=True))
	window.present()


app = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
app.connect("activate", activate)
app.run([])
"""


def coverWithAnotherWindow(session: WaylandSession, name: str) -> Lines:
	"""Open another GTK 4 window, which takes the keyboard as it maps, and wait until it has it.

	GTK's own word is waited for: GTK 4 does not always tell AT-SPI of its first activation."""
	cover = session.start(Lines([sys.executable, "-c", COVER], session.directory / f"{name}.stderr.txt"))
	cover.waitFor(lambda line: line == "active", 15)
	return cover


@pytest.mark.rigSession("wayland")
def test_dialogBehindAnotherWindowIsBroughtBack(session: WaylandSession) -> None:
	linda = session.linda
	session.probeHasFocus()
	opened = linda.command("settings")
	lindaActivated(session, SETTINGS, since=opened)
	cover = coverWithAnotherWindow(session, "cover")
	assert not linda.state(SETTINGS)["active"]

	# Raise, as the log viewer, the Python console and the find dialog are brought back.
	mark = len(linda.spoken())
	raised = linda.command("raise", SETTINGS)
	assert not linda.waitFor("raising", since=raised)["active"]
	activation = lindaActivated(session, SETTINGS, since=raised)
	assert activation["t"] - raised < ACTIVATION_BOUND, activation
	assert linda.waitFor("presentAgain", since=raised)["title"].startswith(SETTINGS)
	linda.waitForState(lambda state: state["active"], SETTINGS)
	linda.expect("Linda Settings: General (normal configuration) dialog", since=mark)
	activeBefore = len(cover.lines)
	session.press("Escape")
	cover.waitFor(lambda line: line == "active", 5, since=activeBefore)

	# Opened again while open, NVDA focuses the open one, which brings it back.
	opened = linda.command("settings")
	lindaActivated(session, SETTINGS, since=opened)
	coverWithAnotherWindow(session, "cover2")
	focused = linda.command("settings")
	lindaActivated(session, SETTINGS, since=focused)
	assert linda.waitFor("presentAgain", since=focused)["title"].startswith(SETTINGS)
	linda.waitForState(lambda state: state["active"], SETTINGS)
	time.sleep(ACTIVATION_BOUND)
	assert NOT_REACHED not in linda.spoken()


@pytest.mark.rigSession("wayland")
def test_modalMessageDialogIsBroughtBackWithItsLoopRunning(session: WaylandSession) -> None:
	linda = session.linda
	session.probeHasFocus()
	asked = linda.command("messageBox", QUESTION)
	lindaActivated(session, QUESTION, since=asked)
	coverWithAnotherWindow(session, "cover")
	assert not linda.state(QUESTION)["active"]

	# As NVDA brings back a modal message it waits on when a command is refused for it.
	mark = len(linda.spoken())
	focused = linda.command("focusBlocking")
	activation = lindaActivated(session, QUESTION, since=focused)
	assert activation["t"] - focused < ACTIVATION_BOUND, activation
	linda.waitForState(lambda state: state["active"], QUESTION)
	linda.expect(f"{QUESTION} dialog", since=mark)
	assert not linda.records("messageAnswered")

	# Raise does the same, and the dialog is still waiting for its answer, which it then takes.
	coverWithAnotherWindow(session, "cover2")
	raised = linda.command("raise", QUESTION)
	lindaActivated(session, QUESTION, since=raised)
	linda.waitForState(lambda state: state["active"], QUESTION)
	assert not linda.records("messageAnswered")
	answered = session.press("Return")
	answer = linda.waitFor("messageAnswered", since=answered)
	assert answer["ok"], answer
	assert NOT_REACHED not in linda.spoken()


def notFocusedIsSaidOnce(session: WaylandSession) -> None:
	"""Linda's menu, which the compositor does not give the keyboard, has Linda say once how to reach it,
	and stays open for the person to."""
	linda = session.linda
	given = linda.command("menu")
	popup = linda.waitFor("popupMenu", since=given)
	deadline = time.monotonic() + 5
	while NOT_REACHED not in linda.spoken():
		assert time.monotonic() < deadline, (
			f"the line was not said: {linda.spoken()}\n{linda.launch.describe()}"
		)
		time.sleep(0.05)
	time.sleep(REPEAT_WINDOW)
	assert linda.spoken().count(NOT_REACHED) == 1, linda.spoken()
	assert not [
		event
		for event in session.listener.events()
		if event["type"] == "window:activate" and event["pid"] == session.lindaID
	]
	# The menu is still open, waiting for the person to reach it.
	assert linda.state()["menuOpen"]
	linda.command("closeMenu", MENU_TITLE)
	linda.waitFor("popupReturned", since=popup["t"])


@pytest.mark.rigSession("sway")
def test_windowTheCompositorDoesNotFocusSaysHowToReachIt(session: WaylandSession) -> None:
	"""sway's no_focus for Linda's windows stands for GNOME's focus-new-windows set to strict."""
	session.probeHasFocus()
	subprocess.run(["swaymsg", f"no_focus [pid={session.lindaID}]"], check=True, capture_output=True)
	notFocusedIsSaidOnce(session)
