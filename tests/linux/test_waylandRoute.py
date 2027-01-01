"""The Wayland route: keys from linda-keyd alone, with no X source and no X connection, the layout from
the desktop's settings and a document's keys from AT-SPI; and an X session getting exactly today's
route. Each test runs the route in a child told the session is Wayland while the rig gives it the X
display, so every test here carries the X session's marker, and the wayland gate leaves them out under a
compositor. keydStandIn stands in for the helper, putting keys out on a NullSink. Run under the rig:

	nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_waylandRoute.py
"""

from pathlib import Path

import harness
import pytest
from keydStandIn import code
from waylandSession import HINT, LOST, OWNER_CHILD, OWNER_SESSION, runRouteChild

pytestmark = pytest.mark.rigSession("x11")


NO_HELPER = (
	"NVDA cannot take keys in this Wayland session until linda-keyd runs. It reads the screen "
	"meanwhile. The readme says how to install linda-keyd."
)
HAS_KEYBOARD = "NVDA has the keyboard"
KEEPS_STOPPING = "linda-keyd keeps stopping. NVDA has no keys until it runs again."
EMERGENCY = (
	"NVDA has let go of the keyboard and has no keys now. "
	"To give it the keyboard back, start NVDA again, or run linda --take-keyboard."
)
EMERGENCY_RUN_DIALOG = (
	"NVDA has let go of the keyboard and has no keys now. "
	"To give it the keyboard back, press Alt+F2, type linda and press Enter."
)
BUSY = (
	"Another program holds linda-keyd for this session, so NVDA has no keys. "
	"If you started no other screen reader, something may be reading your keys."
)
REPLACED = "Another program took NVDA's place with linda-keyd and reads every key now."
TURNED_AWAY = (
	"NVDA cannot take keys in this Wayland session: linda-keyd turned it away, and the log says why. "
	"It reads the screen meanwhile."
)
UNHEARD = "NVDA cannot hear one of the keyboards, so its keys reach programs without NVDA."
NO_KEYBOARD = (
	"NVDA has no keys in this Wayland session, as linda-keyd leaves alone a keyboard that is also a "
	"pointing device. NVDA still reads the screen."
)
US_NOTICE = "NVDA cannot find this desktop's keyboard layout, so it reads keys as US English."
#: GOODBYE's and DEVICE's numbers, as protocol.hpp gives them.
GOODBYE_NOT_IN_FRONT, GOODBYE_NOT_AUTHORIZED, GOODBYE_BUSY, GOODBYE_REPLACED = 2, 3, 4, 9
DEVICE_BUSY, DEVICE_IGNORED = 3, 5

# An X session.


def test_ownerSessionGetsTodaysRoute(tmp_path: Path):
	"""The owner's environment builds exactly RoutedKeySource, by rule 2, and starts it as before: no
	Wayland route, capture feed, layout or keymap feed, delivery watch or environment is made, or even
	imported, and typing has no layout check, only its own key handler."""
	import os

	done = harness.runChild(
		tmp_path,
		f"import time\nRIG_DISPLAY = {os.environ['DISPLAY']!r}\n" + OWNER_CHILD,
		env=OWNER_SESSION,
		timeout=60,
	)
	assert done.error is None, f"{done.error}\n{done.stderr[-6000:]}"
	value = done.value
	assert value["type"] == "linuxPlatform.keys.route.RoutedKeySource"
	assert value["startedType"] == "linuxPlatform.keys.route.RoutedKeySource"
	assert value["reason"].startswith("x11 by rule 2:"), value["reason"]
	assert value["lines"][0] == (
		"Keys are read from the X display: linda-keyd is not running, as there is no /run/linda-keyd/socket"
	)
	assert value["watch"] is False
	assert value["modules"] == []
	assert (value["layoutCheck"], value["layoutMatches"], value["keyHandlers"]) == (
		True,
		0,
		["_noteTypingKey"],
	)


# A Wayland session, in a child.

CHORDS_CHILD = r"""
source = startRoute()
kind = type(source).__name__
keyboard.press("Insert+t")
keyboard.press("Caps_Lock+t")
time.sleep(0.3)
chords = sink.passed()
keyboard.press("ISO_Level3_Shift+a")
time.sleep(0.3)
source.stop()
result = {
	"kind": kind,
	"opened": opened,
	"built": built,
	"chords": chords,
	"passed": sink.passed(),
	"downs": [[e["vk"], e["captured"], e["nvda"], e["reached"], e["text"]] for e in downs()],
	"session": displayServer.reason(),
	"said": said,
	"lines": [line for line in logged.lines if line.startswith("NVDA ")],
}
"""


def test_waylandSessionReadsKeysWithNoXDisplay(tmp_path: Path):
	value = runRouteChild(tmp_path, CHORDS_CHILD, standIn={})
	assert value["kind"] == "WaylandRoute"
	assert value["session"].startswith("wayland by rule 1:")
	assert value["opened"] == []
	assert value["built"] == []
	# The NVDA key chords are NVDA's alone: neither key reached the desktop.
	assert value["chords"] == []
	downs = value["downs"]
	insert, capsLock, t, a = 0x2D, 0x14, ord("T"), ord("A")
	assert [d[:4] for d in downs[:4]] == [
		[insert, True, True, False],
		[t, True, True, False],
		[capsLock, True, True, False],
		[t, True, True, False],
	]
	# AltGr+a, typing, went out to the desktop, and in the pl layout types a with ogonek, which NVDA is given as the key's text.
	typed = [d for d in downs if d[0] == a]
	assert typed and typed[-1][4] == "\N{LATIN SMALL LETTER A WITH OGONEK}", downs
	assert value["passed"] == [
		[code("ISO_Level3_Shift"), True],
		[code("a"), True],
		[code("a"), False],
		[code("ISO_Level3_Shift"), False],
	]
	assert (
		value["lines"][0] == "NVDA has no keys in this Wayland session: until linda-keyd holds the keyboard"
	)
	assert value["said"] == [HINT]


NO_HELPER_CHILD = r"""
source = startRoute(waitForKernel=False)
time.sleep(1)
before = list(said)
started = time.monotonic()
standIn()
keyboard.waitFor(lambda: keyboard.capturing, 5)
keyboard.press("Insert+t")
wait(lambda: downs(ord("T")), 5, "no key came")
reached = downs(ord("T"))[0]["t"] - started
# The helper goes and comes back: the hint is not said again.
keyboard.vanish()
time.sleep(0.5)
keyboard.comeBack()
keyboard.waitFor(lambda: keyboard.capturing, 5)
time.sleep(0.5)
source.stop()
result = {"before": before, "reached": reached, "said": said}
"""


def test_noHelperAtStartThenOneStartedLater(tmp_path: Path):
	value = runRouteChild(tmp_path, NO_HELPER_CHILD)
	assert value["before"] == [NO_HELPER]
	assert value["reached"] <= 2.5, value["reached"]
	assert value["said"] == [NO_HELPER, HAS_KEYBOARD, HINT, LOST]


EMERGENCY_CHILD = r"""
source = startRoute()
for key in ("BackSpace", "Escape", "Return"):
	keyboard.down(key)
	time.sleep(0.05)
for key in ("Return", "Escape", "BackSpace"):
	keyboard.up(key)
time.sleep(5)
result = {"said": list(said), "starts": keyboard.starts, "admissions": admissions(), "kernel": source.isKernel}
source.takeBack()
keyboard.waitFor(lambda: keyboard.capturing, 5)
time.sleep(0.3)
result["afterTakeBack"] = said[len(result["said"]):]
result["startsAfter"] = keyboard.starts
source.stop()
"""


def test_emergencyChordIsSaidOnceAndTheHelperNotAskedAgain(tmp_path: Path):
	value = runRouteChild(tmp_path, EMERGENCY_CHILD, standIn={})
	assert value["said"] == [HINT, EMERGENCY]
	assert value["starts"] == 1
	assert value["admissions"] == ["admitted"]
	assert not value["kernel"]
	assert value["afterTakeBack"] == ["NVDA has the keyboard again"]
	assert value["startsAfter"] == 2


EMERGENCY_WORDING_CHILD = r"""
from linuxPlatform.keys import waylandRoute

wording = {}
for name in ("gnome", "kde", "sway", "other"):
	displayServer.compositor = lambda name=name: name
	route = waylandRoute.WaylandRoute("auto", path, said.append)
	route._sayEmergency()
	wording[name] = said.pop()
result = wording
"""


def test_emergencyWordingFollowsTheDesktop(tmp_path: Path):
	value = runRouteChild(tmp_path, EMERGENCY_WORDING_CHILD)
	assert value == {
		"gnome": EMERGENCY_RUN_DIALOG,
		"kde": EMERGENCY_RUN_DIALOG,
		"sway": EMERGENCY,
		"other": EMERGENCY,
	}


BUSY_CHILD = r"""
keyboard.refusal = (GOODBYE_BUSY, "another client")
source = startRoute(waitForKernel=False)
time.sleep(5)
busy = {"said": list(said), "refused": admissions().count("refused")}
keyboard.refusal = None
wait(lambda: source.isKernel, 5, "the route did not take the helper's keys")
time.sleep(0.3)
keyboard.goodbye(GOODBYE_REPLACED, "replaced")
keyboard.refusal = (GOODBYE_BUSY, "another client")
time.sleep(5)
replaced = {"said": said[len(busy["said"]):], "refused": admissions().count("refused") - busy["refused"]}
source.stop()
result = {"busy": busy, "replaced": replaced}
"""


def test_busyAndReplacedAreEachSaidOnce(tmp_path: Path):
	value = runRouteChild(
		tmp_path,
		f"GOODBYE_BUSY, GOODBYE_REPLACED = {GOODBYE_BUSY}, {GOODBYE_REPLACED}\n" + BUSY_CHILD,
		standIn={},
	)
	busy, replaced = value["busy"], value["replaced"]
	# Asked again every two seconds, and turned away each time.
	assert busy["refused"] >= 2
	assert busy["said"] == [BUSY]
	assert replaced["refused"] >= 2
	assert replaced["said"] == [HINT, REPLACED]


REFUSED_CHILD = r"""
keyboard.refusal = (REASON, "turned away")
source = startRoute(waitForKernel=False)
time.sleep(5)
refused = {"said": list(said), "refused": admissions().count("refused"), "kernel": source.isKernel}
keyboard.refusal = None
wait(lambda: source.isKernel, 5, "the route did not take the helper's keys")
time.sleep(0.3)
taken = list(said)
# Once the route has been taken, losing the helper has its own line, and a refusal adds none.
keyboard.refusal = (REASON, "turned away")
keyboard.vanish()
time.sleep(0.3)
keyboard.comeBack()
time.sleep(4)
source.stop()
result = {"refused": refused, "taken": taken, "said": said, "refusedAfter": admissions().count("refused")}
"""


def test_aRefusalAtStartIsSaidOnce(tmp_path: Path):
	"""Turned away for any reason but BUSY, NVDA has no keys at all, which is said once; and that it has
	the keyboard once the helper admits it."""
	value = runRouteChild(tmp_path, f"REASON = {GOODBYE_NOT_AUTHORIZED}\n" + REFUSED_CHILD, standIn={})
	refused = value["refused"]
	assert refused["refused"] >= 2
	assert refused["said"] == [TURNED_AWAY]
	assert not refused["kernel"]
	assert value["taken"] == [TURNED_AWAY, HAS_KEYBOARD, HINT]
	assert value["refusedAfter"] > refused["refused"]
	assert value["said"] == [TURNED_AWAY, HAS_KEYBOARD, HINT, LOST]


STALE_SOCKET_CHILD = r"""
import socket

# What a helper that stopped without removing its socket leaves: a socket file nothing listens on.
stale = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
stale.bind(path)
stale.close()
source = startRoute(waitForKernel=False)
time.sleep(5)
before = {"said": list(said), "left": os.path.exists(path), "kernel": source.isKernel}
standIn()
wait(lambda: source.isKernel, 5, "the route did not take the helper's keys")
time.sleep(0.3)
source.stop()
result = {"before": before, "said": said}
"""


def test_aSocketWithNoHelperIsSaidAsNoHelper(tmp_path: Path):
	value = runRouteChild(tmp_path, STALE_SOCKET_CHILD)
	assert value["before"] == {"said": [NO_HELPER], "left": True, "kernel": False}
	assert value["said"] == [NO_HELPER, HAS_KEYBOARD, HINT]


LOSSES_CHILD = r"""
source = startRoute()
for _ in range(4):
	keyboard.vanish()
	time.sleep(0.3)
	keyboard.comeBack()
	keyboard.waitFor(lambda: keyboard.capturing, 6)
	wait(lambda: source.isKernel, 5, "the route did not take the helper's keys again")
	time.sleep(0.3)
source.stop()
result = {"said": said}
"""


def test_threeLossesWithinTwoMinutesAreSaidOnce(tmp_path: Path):
	value = runRouteChild(tmp_path, LOSSES_CHILD, standIn={})
	assert value["said"] == [HINT, LOST, LOST, KEEPS_STOPPING]


BLOCK_CHILD = r"""
keyboard.refusal = (GOODBYE_NOT_IN_FRONT, "not in front")
source = startRoute(waitForKernel=False)
wait(lambda: admissions(), 5, "the route did not ask the helper")
source._blocked = source._socketIdentity()
asked = len(admissions())
keyboard.refusal = None
time.sleep(10)
held = {"asked": len(admissions()) - asked, "kernel": source.isKernel, "blocked": source._blocked is not None}
source.takeBack()
wait(lambda: source.isKernel, 5, "takeBack did not take the keyboard")
result = {"held": held, "blocked": source._blocked, "said": said}
source.stop()
"""


def test_aBlockHoldsUntilTheUserTakesTheKeyboardBack(tmp_path: Path):
	value = runRouteChild(
		tmp_path,
		f"GOODBYE_NOT_IN_FRONT = {GOODBYE_NOT_IN_FRONT}\n" + BLOCK_CHILD,
		standIn={},
	)
	assert value["held"] == {"asked": 0, "kernel": False, "blocked": True}
	assert value["blocked"] is None
	# The refusal at start is said; then only take-back's own line, not "has the keyboard" as well.
	assert value["said"] == [TURNED_AWAY, "NVDA has the keyboard again", HINT]


DEVICE_CHILD = r"""
source = startRoute()
for status in (DEVICE_BUSY, DEVICE_IGNORED, DEVICE_BUSY):
	with keyboard._lock:
		keyboard._sendDevice(status, device=7)
	time.sleep(0.3)
source.stop()
result = {"said": said}
"""


def test_anUnheardKeyboardIsSaidOnce(tmp_path: Path):
	value = runRouteChild(
		tmp_path,
		f"DEVICE_BUSY, DEVICE_IGNORED = {DEVICE_BUSY}, {DEVICE_IGNORED}\n" + DEVICE_CHILD,
		standIn={},
	)
	assert value["said"] == [HINT, UNHEARD]


#: The stand-in's capture with its own keyboard, device 3, left alone in place of held, as linda-keyd
#: leaves a keyboard that is also a pointer.
LEFT_ALONE_CHILD = r"""
from keydStandIn import StandIn

_start = threading.Thread.start
startedByReader = []


def recordStart(thread):
	# The kernel source's reading thread answers keys, and a note it makes may only record and return.
	if threading.current_thread().name == "KernelKeySource":
		startedByReader.append(thread.name)
	_start(thread)


threading.Thread.start = recordStart


def leftAlone():
	keyboard._startWaiting = False
	keyboard._sendDevice(DEVICE_IGNORED)


keyboard._capture = leftAlone
source = startRoute(waitForKernel=False)
wait(lambda: said, 5, "nothing was said of the keyboard left alone")
time.sleep(1)
before = {"said": list(said), "kernel": source.isKernel}
# Said again, as at every capture, and a keyboard held at last.
with keyboard._lock:
	keyboard._sendDevice(DEVICE_IGNORED)
time.sleep(1)
with keyboard._lock:
	StandIn._capture(keyboard)
wait(lambda: source.isKernel, 5, "the route did not take the keyboard held later")
time.sleep(0.3)
source.stop()
result = {"before": before, "said": said, "startedByReader": startedByReader}
"""


def test_theOnlyKeyboardLeftAloneLeavesNoKeysUntilOneIsHeld(tmp_path: Path):
	value = runRouteChild(tmp_path, f"DEVICE_IGNORED = {DEVICE_IGNORED}\n" + LEFT_ALONE_CHILD, standIn={})
	assert value["before"] == {"said": [NO_KEYBOARD], "kernel": False}
	assert value["said"] == [NO_KEYBOARD, HAS_KEYBOARD, HINT]
	assert value["startedByReader"] == []


VIRTUAL_IGNORED_CHILD = r"""
from linuxPlatform.keys import keydClient

source = startRoute()
with keyboard._lock:
	keyboard._sendDevice(DEVICE_IGNORED, device=40, detail=keydClient.IGNORED_VIRTUAL)
time.sleep(0.5)
afterVirtual = list(said)
with keyboard._lock:
	keyboard._sendDevice(DEVICE_IGNORED, device=41, detail=keydClient.IGNORED_POINTER)
time.sleep(0.5)
afterPointer = list(said)
source.stop()
result = {"afterVirtual": afterVirtual, "afterPointer": afterPointer}
"""


def test_virtualKeyboardLeftAloneWhileHoldingIsSilent(tmp_path: Path):
	"""A virtual uinput keyboard left alone alongside a held physical keyboard does not warn as an
	unheard physical keyboard, whereas an ignored pointer keyboard still warns (#154, #168)."""
	value = runRouteChild(
		tmp_path,
		f"DEVICE_IGNORED = {DEVICE_IGNORED}\n" + VIRTUAL_IGNORED_CHILD,
		standIn={},
	)
	assert value == {
		"afterVirtual": [HINT],
		"afterPointer": [HINT, UNHEARD],
	}, value


MODE_CHILD = r"""
source = startRoute(waitForKernel=False)
source.setCapture("browse", 4242)
feed = source._environment.feed
state = feed.captureState
result = {"mode": feed._mode, "process": state.processID, "kernel": source._kernel is not None}
source.stop()
"""


def test_theModeReachesTheFeedBeforeAnyHelper(tmp_path: Path):
	value = runRouteChild(tmp_path, MODE_CHILD)
	assert value == {"mode": "browse", "process": 4242, "kernel": False}


LAYOUT_CHILD = r"""
from linuxPlatform.keys import desktopLayout, waylandEnvironment, waylandRoute

environment = waylandEnvironment.WaylandEnvironment(None, layoutFeed=desktopLayout.EnvironmentLayoutFeed())
source = waylandRoute.WaylandRoute("x11", path, said.append, environment=environment)
source.start(deliver)
time.sleep(0.5)
asked = {
	"route": source._route,
	"char": source.charForVk(ord("Y")),
	"keyName": source.keyName(0x15, False),
	"caps": source.keyState(0x14),
	"vkForA": source.vkForChar("a"),
}
source.setRoute("x11")
source.stop()
result = {
	"asked": asked,
	"said": said,
	"routeLines": [line for line in logged.lines if "key route is set to the X display" in line],
}
"""


def test_layoutFromTheEnvironmentAndItsNoticeOnce(tmp_path: Path):
	"""No layout named: US English, said once; the route's own translator answers with no kernel source;
	and the route set to the X display is taken as auto, with one line in the log."""
	value = runRouteChild(tmp_path, LAYOUT_CHILD, env={"XKB_DEFAULT_LAYOUT": None})
	assert value["asked"] == {"route": "auto", "char": ord("y"), "keyName": "y", "caps": 0, "vkForA": [0, 65]}
	assert value["said"] == [NO_HELPER, US_NOTICE]
	assert len(value["routeLines"]) == 1


BROKEN_LAYOUT_CHILD = r"""
from linuxPlatform.keys import desktopLayout, waylandEnvironment, waylandRoute

environment = waylandEnvironment.WaylandEnvironment(None, layoutFeed=desktopLayout.EnvironmentLayoutFeed())
source = waylandRoute.WaylandRoute("auto", path, said.append, environment=environment)
source.start(deliver)
source.setConsumed(x11.EXTENDED_INSERT, True)
wait(lambda: source.isKernel, 10, "the route did not take the helper's keys")
keyboard.press("Insert+t")
time.sleep(0.3)
source.stop()
result = {"said": said, "downs": [[e["vk"], e["nvda"]] for e in downs()], "layout": environment.layout.names}
"""


def test_aLayoutThatCannotBeCompiledLeavesUSEnglish(tmp_path: Path):
	"""A layout xkbcommon cannot compile would keep every kernel source from starting: US English is
	read instead, and said."""
	value = runRouteChild(
		tmp_path, BROKEN_LAYOUT_CHILD, standIn={}, env={"XKB_DEFAULT_LAYOUT": "nosuchlayout"}
	)
	assert value["layout"] == ["evdev", "pc105", "us", "", ""]
	assert value["said"] == [US_NOTICE, HINT]
	assert value["downs"] == [[0x2D, True], [ord("T"), True]]


LAYOUT_CHANGE_CHILD = r"""
from linuxPlatform.keys import desktopLayout, waylandEnvironment, waylandRoute


class Feed:
	def start(self, onChange):
		self.onChange = onChange
		return desktopLayout.LayoutSnapshot(("evdev", "pc105", "pl", "", ""))

	def stop(self):
		pass


feed = Feed()
environment = waylandEnvironment.WaylandEnvironment(None, layoutFeed=feed)
source = waylandRoute.WaylandRoute("auto", path, said.append, environment=environment)
source.start(deliver)
source.setConsumed(x11.EXTENDED_INSERT, True)
wait(lambda: source.isKernel, 10, "the route did not take the helper's keys")


def now():
	try:
		vk = source.vkForChar("\N{LATIN SMALL LETTER A WITH OGONEK}")
	except LookupError:
		vk = None
	before = len(delivered)
	keyboard.press("ISO_Level3_Shift+a")
	time.sleep(0.3)
	typed = [e["text"] for e in delivered[before:] if e["vk"] == ord("A") and not e["up"]]
	return {"vk": vk, "kernel": source._kernel._tables.names[2], "typed": typed}


states = {"pl": now()}
feed.onChange(desktopLayout.LayoutSnapshot(("evdev", "pc105", "us", "", "")))
states["us"] = now()
feed.onChange(desktopLayout.LayoutSnapshot(("evdev", "pc105", "nosuchlayout", "", "")))
states["broken"] = now()
source.stop()
result = states
"""


def test_aLayoutChangeReachesTheRouteAndTheKernelSource(tmp_path: Path):
	"""A change from the desktop reaches the route's own translator and the attached kernel source; one
	that cannot be compiled leaves the layout before it."""
	value = runRouteChild(tmp_path, LAYOUT_CHANGE_CHILD, standIn={})
	ogonek = "\N{LATIN SMALL LETTER A WITH OGONEK}"
	assert value["pl"] == {"vk": [6, ord("A")], "kernel": "pl", "typed": [ogonek]}
	assert value["us"] == {"vk": None, "kernel": "us", "typed": ["a"]}
	assert value["broken"] == value["us"]


LAYOUT_SWITCH_CHILD = r"""
import languageHandler
from linuxPlatform import displayServer
from linuxPlatform.keys import desktopLayout, waylandEnvironment, waylandRoute


class Feed:
	def start(self, onChange):
		self.onChange = onChange
		return snapshot(0)

	def stop(self):
		pass


def snapshot(group, layouts="us,ru"):
	return desktopLayout.LayoutSnapshot(("evdev", "pc105", layouts, "", ""), group=group)


def switched(*snapshots):
	del said[:]
	for one in snapshots:
		feed.onChange(one)
	time.sleep(0.3)
	return list(said)


feed = Feed()
environment = waylandEnvironment.WaylandEnvironment(None, layoutFeed=feed)
source = waylandRoute.WaylandRoute("auto", path, said.append, environment=environment)
source.start(deliver)
wait(lambda: source.isKernel, 10, "the route did not take the helper's keys")
time.sleep(0.3)
displayServer.compositor = lambda: "niri"
languageHandler.getLanguage = lambda: "en_US"
result = {
	"niri": switched(snapshot(1), snapshot(0)),
	"same": switched(snapshot(0)._replace(repeat=(True, 0.5, 0.05))),
	# The settings changed, or the compositor's keymap came late: nothing was switched.
	"configured": switched(snapshot(1, "de,pl")),
}
switched(snapshot(0))
languageHandler.getLanguage = lambda: "ru"
result["inRussian"] = switched(snapshot(1))
for name in ("gnome", "kde"):
	displayServer.compositor = lambda name=name: name
	result[name] = switched(snapshot(0), snapshot(1))
source.stop()
"""


def test_theLayoutSwitchedToIsSaidWhereTheDesktopShowsNothing(tmp_path: Path):
	value = runRouteChild(tmp_path, LAYOUT_SWITCH_CHILD, standIn={}, env={"LANG": "C.UTF-8"})
	assert value == {
		"niri": ["Russian", "English (US)"],
		"same": [],
		"configured": [],
		"inRussian": ["Русская"],
		"gnome": [],
		"kde": [],
	}


KEEPER_CHILD = r"""
from gi.repository import GLib
from linuxPlatform.keys import waylandEnvironment

source = startRoute(waitForKernel=False)
feed = source._environment.feed
wait(lambda: feed.canLook, 10, "the capture feed never connected")
first = feed._thread
# As when the accessibility bus goes away: the feed's loop ends, and nothing in the feed starts it again.
ending = GLib.idle_source_new()
ending.set_callback(lambda *_args: feed._loop.quit() or GLib.SOURCE_REMOVE)
ending.attach(feed._context)
wait(lambda: not feed.canLook, 5, "the capture feed did not stop")
lost = time.monotonic()
wait(lambda: feed.canLook, 10, "the capture feed was not started again")
back = time.monotonic() - lost
again = feed._thread is not first
source.stop()
left = sorted(t.name for t in threading.enumerate() if t.name in ("lindaCaptureKeeper", "lindaAtspiCapture"))
result = {"back": back, "again": again, "left": left, "interval": waylandEnvironment.KEEP_INTERVAL}
"""


def test_aLostCaptureFeedIsStartedAgain(tmp_path: Path):
	value = runRouteChild(tmp_path, KEEPER_CHILD)
	assert value["again"]
	assert value["back"] <= value["interval"] + 2, value["back"]
	assert value["left"] == []


FEATURES_CHILD = r"""
source = startRoute()
result = {"granted": keyboard.granted}
source.stop()
"""


def test_theRouteAsksForEveryFeature(tmp_path: Path):
	typing, wait, latePass, virtualSeen = 1, 2, 4, 8
	value = runRouteChild(
		tmp_path, FEATURES_CHILD, standIn={"features": typing | wait | latePass | virtualSeen}
	)
	assert value["granted"] == typing | wait | latePass | virtualSeen


OLDER_HELPER_CHILD = r"""
source = startRoute()
keyboard.press("Insert+t")
keyboard.press("a")
time.sleep(0.3)
result = {
	"asked": keyboard.asked,
	"granted": keyboard.granted,
	"canPoint": source.pointerSource() is not None,
	"nvda": [[e["vk"], e["captured"], e["nvda"], e["reached"]] for e in downs()],
	"passed": sink.passed(),
}
source.stop()
"""


def test_aHelperWithoutThePointerKeepsTheKeyboardAsBefore(tmp_path: Path):
	"""A helper from before FEATURE_POINTER grants the route every feature it knows but the pointer: keys
	come and go as before, and nothing tries to move or click the pointer through it."""
	typing, wait, latePass, virtualSeen, controller, pointer = 1, 2, 4, 8, 16, 32
	older = typing | wait | latePass | virtualSeen | controller
	value = runRouteChild(tmp_path, OLDER_HELPER_CHILD, standIn={"features": older})
	assert value["asked"] & pointer
	assert value["granted"] == older
	assert value["canPoint"] is False
	insert, t, a = 0x2D, ord("T"), ord("A")
	assert value["nvda"][:2] == [[insert, True, True, False], [t, True, True, False]]
	assert [a, False, False, True] in value["nvda"], value["nvda"]
	assert value["passed"] == [[code("a"), True], [code("a"), False]]


def test_pointerReplyDoesNotHoldUpTheKeyboard(tmp_path: Path):
	value = runRouteChild(
		tmp_path,
		"""
from linuxPlatform.keys import keydClient

source = startRoute()
pointer = source.pointerSource()
assert pointer is not None
send = keyboard._sendClient
held = []

def holdPointer(message):
	if message[0] == keydClient.POINTED:
		held.append(message)
	else:
		send(message)

keyboard._sendClient = holdPointer
done = []
pointer.pointerMove(20, 30)
pointer.pointerButton(keydClient.POINTER_LEFT, True, click=True, done=done.append)
wait(lambda: held, 1, "no move")
keyboard.press("Insert+t")
wait(lambda: keyboard.verdicts, 1, "no keyboard verdict while waiting for the move")
result = {"waiting": [len(held), list(done)], "expired": any(entry[1] == "expired" for entry in keyboard.events)}
keyboard._sendClient = send
send(held[0])
wait(lambda: done, 1, "no click")
result["done"] = done
source.stop()
""",
		standIn={"features": 2 | 32},
	)
	assert value == {"waiting": [1, []], "expired": False, "done": [True]}
