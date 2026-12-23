"""NVDA's menu on a Wayland display, opened as a window of its own.

Under each of the rig's compositors Linda runs natively beside the GTK 4 key probe, with a global plugin
of the test's own that opens the menu as NVDA+N does, since the key route on Wayland is not this file's,
and records what NVDA's handlers see. Keys go to the focused window through the rig's virtual keyboard,
and an AT-SPI listener of the test's own records which process each activated window belongs to.

tests/linux/wayland-gate SCRATCH runs this file under Mutter and sway, its first test with Xwayland as
well; test_ownGui holds the X display's menu:

nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_waylandMenu.py
"""

import time
from collections.abc import Iterator
from pathlib import Path

import harness
import pytest
from waylandSession import ACTIVATION_BOUND, MARKER, MENU_TITLE, WaylandSession

#: Seconds to wait for anything more after what a step expects.
SETTLE = 0.4


@pytest.fixture
def session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[WaylandSession]:
	# Keep the six standard Tools items on every architecture. The Plasma
	# VM tests the installed menu, including Wine prefix setup when shipped.
	monkeypatch.setenv("LINDA_WINE_BIN_DIR", "")
	opened = WaylandSession(tmp_path / "session")
	try:
		yield opened
	finally:
		opened.close()


def openMenu(session: WaylandSession) -> tuple[dict, dict]:
	"""Open NVDA's menu as NVDA+N does; its PopupMenu record and the activation of its window."""
	given = session.linda.command("menu")
	popup = session.linda.waitFor("popupMenu", since=given)
	activation = session.listener.activation(
		lambda event: event["pid"] == session.lindaID and event["name"] == MENU_TITLE,
		since=popup["t"],
	)
	return popup, activation


@pytest.mark.rigSession("wayland")
@pytest.mark.xwayland
def test_menuWindowOpensActiveAndIsUsedFromTheKeyboard(session: WaylandSession) -> None:
	linda = session.linda
	before = session.probeHasFocus()
	assert not before["menuOpen"]

	mark = len(linda.spoken())
	popup, activation = openMenu(session)
	assert popup["displayKind"] == "wayland"
	assert popup["focus"]["processID"] == session.probe.process.pid, popup
	assert activation["t"] - popup["t"] < ACTIVATION_BOUND, (popup, activation)
	linda.expect(f"{MENU_TITLE} dialog", "tree view", "Preferences collapsed 1 of 9", since=mark)
	# PopupMenu has not returned, the flag holds, and the probe's profile stays on.
	opened = linda.waitForState(lambda state: state["foreground"]["processID"] == session.lindaID)
	assert opened["menuOpen"] and opened["profiles"][-1] == "windowsProbe", opened
	assert not linda.records("popupReturned", since=popup["t"])

	for key, said in (
		("Down", "Tools collapsed 2 of 9"),
		("Right", "View log 1 of 6"),
		("Left", "Tools collapsed 2 of 9"),
		("Up", "Preferences collapsed 1 of 9"),
	):
		mark = len(linda.spoken())
		session.press(key)
		linda.expect(said, since=mark)
		time.sleep(SETTLE)
		assert len(linda.spoken()[mark:]) == 1, (key, linda.spoken()[mark:])
	assert not linda.records("popupReturned", since=popup["t"])
	assert not linda.records("profileSwitch", since=popup["t"])

	escaped = session.press("Escape")
	returned = linda.waitFor("popupReturned", since=popup["t"])
	assert returned["t"] >= escaped
	session.listener.activation(lambda event: event["pid"] == session.probe.process.pid, since=escaped)
	closed = linda.waitForState(
		lambda state: (state["focus"] or {}).get("processID") == session.probe.process.pid
	)
	assert not closed["menuOpen"] and closed["profiles"][-1] == "windowsProbe", closed
	# Triggers resume once the probe has the focus again, and its profile is still the one on.
	switches = linda.records("profileSwitch", since=popup["t"])
	assert all(
		switch["t"] >= returned["t"] and switch["profiles"][-1] == "windowsProbe" for switch in switches
	)

	# Keys reach the probe again, and nothing typed there is in Linda's log.
	given = len(session.probe.lines)
	session.press(*MARKER)
	session.probe.waitFor(lambda line: line == f"text {MARKER}", 5, since=given)
	linda.stop()
	harness.assertMarkerAbsent(MARKER, {"nvda.log": linda.launch.text("nvda.log")})


@pytest.mark.rigSession("wayland")
def test_settingsFromTheMenuWindowSeeWhatTheyDoOnX(session: WaylandSession) -> None:
	linda = session.linda
	session.probeHasFocus()
	mark = len(linda.spoken())
	popup, _activation = openMenu(session)
	linda.expect("Preferences collapsed 1 of 9", since=mark)
	mark = len(linda.spoken())
	session.press("Return")
	linda.expect("Settings... 1 of 4", since=mark)
	chosen = session.press("Return")
	handler = linda.waitFor("settingsHandler", since=chosen)
	assert handler["menuOpen"] and handler["prevFocusIsFocusAtMenu"], handler
	assert handler["prevFocus"]["processID"] == session.probe.process.pid, handler
	assert handler["profiles"][-1] == "windowsProbe", handler
	# As on X, the handler runs inside PopupMenu, after the menu has gone.
	returned = linda.waitFor("popupReturned", since=popup["t"])
	assert returned["t"] >= handler["t"]
	session.listener.activation(
		lambda event: event["pid"] == session.lindaID and event["name"].startswith("Linda Settings"),
		since=chosen,
	)
	linda.expect("Linda Settings: General (normal configuration) dialog", "Categories: list", since=mark)
	escaped = session.press("Escape")
	session.listener.activation(lambda event: event["pid"] == session.probe.process.pid, since=escaped)


@pytest.mark.rigSession("wayland")
def test_lettersChooseByMnemonic(session: WaylandSession) -> None:
	linda = session.linda
	session.probeHasFocus()
	popup, _activation = openMenu(session)
	mark = len(linda.spoken())
	# Tools, then its View log: the letters are the menu's own.
	session.press("t")
	linda.expect("View log 1 of 6", since=mark)
	mark = len(linda.spoken())
	session.press("Escape")
	linda.expect("Tools collapsed 2 of 9", since=mark)
	escaped = session.press("Escape")
	returned = linda.waitFor("popupReturned", since=popup["t"])
	assert returned["t"] >= escaped
	assert not linda.records("settingsHandler", since=popup["t"])


@pytest.mark.rigSession("wayland")
def test_menuWindowClosedWithinASecondLeavesNoWarning(session: WaylandSession) -> None:
	"""The check a second after the map finds the window destroyed, and GTK has dropped its handlers."""
	linda = session.linda
	session.probeHasFocus()
	popup, _activation = openMenu(session)
	escaped = session.press("Escape")
	returned = linda.waitFor("popupReturned", since=popup["t"])
	assert returned["t"] - popup["t"] < ACTIVATION_BOUND, (popup, returned)
	session.listener.activation(lambda event: event["pid"] == session.probe.process.pid, since=escaped)
	time.sleep(ACTIVATION_BOUND + 1)
	linda.stop()
	lines = [line for line in linda.launch.text("nvda.log").splitlines() if "has no handler with id" in line]
	assert not lines, lines
