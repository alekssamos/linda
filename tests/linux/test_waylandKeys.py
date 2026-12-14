"""Linda on the Wayland route under the rig's compositors, with every key through a stand-in for
linda-keyd that puts what Linda passes out on the session's own keyboard, as the helper's virtual
keyboard would: it starts and speaks with the kernel route named in its log and no X display, its
commands and kept keys work with Insert and with Caps Lock, its typing echo follows the pl layout, and
its menu opens from the Linda key with N. Every test types the marker and holds Linda's log at debug
level to not having it.

Under Mutter and sway, the first test with Xwayland as well, through tests/linux/wayland-gate SCRATCH,
or one of them:

	LINDA_RIG_COMPOSITOR=sway nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_waylandKeys.py
"""

import os
import time
from collections.abc import Iterator
from pathlib import Path

import desktopSession
import harness
import pytest
from desktopSession import PREFIX_MARK
from waylandSession import (
	HINT,
	SETTLE,
	STARTUP_BOUND,
	STEP_BOUND,
	WaylandLinda,
	lindaSays,
	socketDir,  # noqa: F401
	waylandLinda,
)

pytestmark = pytest.mark.rigSession("wayland")

#: Seconds between two presses of the Linda key that make a double press, and more than NVDA's
#: multiple press timeout, so that the next press is a first one again.
DOUBLE_GAP = 0.15
APART = 0.7
#: Of NVDA's menu window: its title, its tree, and its first item, as the tree speaks them.
MENU = ("Linda dialog", "tree view", "Preferences collapsed 1 of 9")


def processTree(root: int) -> set[int]:
	"""root and every process descended from it that is still there."""
	parents: dict[int, int] = {}
	for entry in os.scandir("/proc"):
		if not entry.name.isdecimal():
			continue
		try:
			with open(f"/proc/{entry.name}/stat", "rb") as stat:
				parents[int(entry.name)] = int(stat.read().rsplit(b")", 1)[1].split()[1])
		except (OSError, ValueError, IndexError):
			continue
	tree = {root}
	grew = True
	while grew:
		grew = False
		for pid, parent in parents.items():
			if parent in tree and pid not in tree:
				tree.add(pid)
				grew = True
	return tree


def xClients() -> set[int]:
	"""The process of every client of the compositor's Xwayland, as Xwayland itself counts them, this
	query's own among them, so that an empty answer cannot pass for none."""
	from Xlib import display
	from Xlib.ext import res

	connection = display.Display()
	try:
		ids = connection.res_query_client_ids([{"client": 0, "mask": res.LocalClientPIDMask}])
		clients = {value.value[0] for value in ids.ids if value.spec.mask == res.LocalClientPIDMask}
	finally:
		connection.close()
	assert os.getpid() in clients, clients
	return clients - {os.getpid()}


def xwaylandProcesses() -> list[int]:
	found = []
	for entry in os.scandir("/proc"):
		try:
			if entry.name.isdecimal() and Path(entry.path, "comm").read_text().strip() == "Xwayland":
				found.append(int(entry.name))
		except OSError:
			continue
	return found


@pytest.fixture
def linda(tmp_path: Path, socketDir: Path) -> Iterator[WaylandLinda]:  # noqa: F811
	with waylandLinda(tmp_path, socketDir) as session:
		yield session


@pytest.mark.xwayland
def test_startsAndSpeaksOnTheKernelRouteAlone(linda: WaylandLinda):
	"""Linda starts, speaks the probe, and has the keyboard from the helper; its log names the kernel route
	and has no ERROR record. With Xwayland, Linda starts none (experiment E8): sway starts it on demand,
	and none runs once Linda has spoken; the rig's Mutter has it running from the first, and no process
	of Linda's is among its clients."""
	before = xwaylandProcesses() if harness.rigHasXwayland() else []
	nvda = linda.start()
	linda.desktop.expect("Key probe" + PREFIX_MARK, since=0, timeout=STARTUP_BOUND)
	time.sleep(SETTLE)
	spoken = linda.desktop.spokenSince(0)
	assert spoken.count(lindaSays(HINT)) == 1, spoken
	if harness.rigHasXwayland():
		# Before asking Xwayland anything, which would start it.
		assert xwaylandProcesses() == before
		if harness.rigSession() == "sway":
			assert before == []
		lindas = processTree(nvda.process.pid)
		clients = xClients()
		assert not lindas & clients, (lindas, clients)
	linda.typeMarker()
	linda.quit()


def test_commandsAndKeptKeysWithEitherLindaKey(linda: WaylandLinda):
	"""Insert and Caps Lock are each the Linda key: a chord with either speaks the title and neither of its
	keys reaches the probe; either pressed twice reaches it as itself, and Caps Lock twice turns it on and
	then off."""
	linda.start()
	for key in ("Insert", "Caps_Lock"):
		since = linda.probeLines()
		passed = len(linda.sink.passed())
		linda.step(f"{key}+t", "Key probe" + PREFIX_MARK)
		assert linda.given(since) == []
		assert linda.sink.passed()[passed:] == []
		assert not desktopSession.capsLockIsOn()
		time.sleep(APART)
	since = linda.probeLines()
	linda.desktop.press("Insert", gap=DOUBLE_GAP)
	linda.desktop.press("Insert", gap=SETTLE)
	linda.probe.waitFor(lambda line: line == "pressed Insert", STEP_BOUND, since)
	assert linda.given(since) == ["pressed Insert", "released Insert"]
	time.sleep(APART)
	for light, said in ((True, "caps lock on"), (False, "caps lock off")):
		mark = linda.desktop.mark()
		linda.desktop.press("Caps_Lock", gap=DOUBLE_GAP)
		linda.desktop.press("Caps_Lock", gap=SETTLE)
		linda.desktop.expect(said, since=mark)
		assert desktopSession.capsLockIsOn() is light
		time.sleep(APART)
	linda.typeMarker()
	linda.quit()


def test_typingEchoFollowsThePlLayout(linda: WaylandLinda):
	"""Letters typed through Linda reach the probe in the pl layout, AltGr's among them, and each is
	echoed once."""
	linda.start()
	mark = linda.desktop.mark()
	since = linda.probeLines()
	ogonek, stroke = "\N{LATIN SMALL LETTER A WITH OGONEK}", "\N{LATIN SMALL LETTER L WITH STROKE}"
	linda.desktop.typeText(f"z{ogonek}{stroke}")
	linda.probe.waitFor(lambda line: line == f"text z{ogonek}{stroke}", STEP_BOUND, since)
	time.sleep(SETTLE)
	spoken = linda.desktop.spokenSince(mark)
	assert [text for text in spoken if text in ("z", ogonek, stroke)] == ["z", ogonek, stroke], spoken
	assert "pressed ISO_Level3_Shift" in linda.given(since)
	linda.typeMarker()
	linda.quit()


def test_menuFromTheLindaKeyWithN(linda: WaylandLinda):
	"""The Linda key with N opens Linda's menu window from the keyboard, the arrows move in it, and Escape
	gives the probe the keyboard back."""
	linda.start()
	since = linda.probeLines()
	passed = len(linda.sink.passed())
	linda.stepHolding("Insert+n", *MENU)
	assert linda.sink.passed()[passed:] == []
	# The arrows are passed on, and reach Linda's own window, not the probe.
	linda.stepHolding("Down", "Tools collapsed 2 of 9")
	linda.stepHolding("Up", "Preferences collapsed 1 of 9")
	assert linda.given(since) == []
	linda.stepHolding("Escape", "Key probe")
	linda.typeMarker()
	linda.quit()
