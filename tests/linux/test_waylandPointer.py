"""The pointer in a Wayland session, moved and clicked through linda-keyd's FEATURE_POINTER: the kernel
source's messages to the helper and what it makes of the answers, the pointer module's mouse_event,
SetCursorPos and button state on the source, the mapping of the screen's pixels onto the helper's axes,
and the click and button lock commands, which ask as they run whether the helper moves the pointer.

The C++ tests in engine/keyd cover the helper's separate virtual pointer. Run under the rig:

	nix develop . -c bash -c 'meson devenv -C build --workdir "$PWD" tests/linux/rig python3 -m pytest -q tests/linux/test_waylandPointer.py'
"""

import textwrap
from pathlib import Path

import harness
import pytest

#: Variables a child gets so that only those a case names decide its session.
UNSET = dict.fromkeys(
	[
		"LINDA_SESSION_TYPE",
		"XDG_SESSION_TYPE",
		"XDG_CURRENT_DESKTOP",
		"WAYLAND_DISPLAY",
		"GAMESCOPE_WAYLAND_DISPLAY",
	]
)
WAYLAND = {**UNSET, "LINDA_SESSION_TYPE": "wayland"}
UNAVAILABLE = "Not available in this Wayland session."


def run(
	tmpPath: Path,
	code: str,
	env: dict[str, str | None] | None = None,
	prelude: str = "",
	ignoring: tuple[str, ...] = (),
) -> dict:
	done = harness.runChild(tmpPath, prelude + textwrap.dedent(code), env=env)
	done.assertClean(ignoring=ignoring)
	return done.value


#: A fake key source with the pointer, in the child, recording what it is asked.
FAKE_SOURCE = """
from linuxPlatform import inputHook
from linuxPlatform.keys import keydClient


class FakeSource:
	canPoint = True

	def __init__(self):
		self.sent = []
		self.down = set()

	def pointerMove(self, x, y):
		self.last = (x, y)
		self.sent.append(["move", x, y])

	def pointerPosition(self):
		return getattr(self, "last", None)

	def pointerButton(self, button, down, *, click=False, done=None):
		for state in ((True, False) if click else (down,)):
			self.sent.append(["button", button, state])
			(self.down.add if state else self.down.discard)(button)
		if done is not None:
			done(True)

	def isPointerButtonDown(self, button):
		return button in self.down


fake = FakeSource()
"""


@pytest.mark.rigSession("x11")
def test_theKernelSourceSendsThePointerOnlyOnceGrantedAndForgetsButtonsTheHelperReleased(tmp_path: Path):
	value = run(
		tmp_path,
		"""
		import socket

		from linuxPlatform.keys import kernel, keydClient

		def welcome(features):
			return keydClient.Welcome(1, features, 0.1, 0.5, 2.0, 1.0)

		def received(peer):
			got = []
			peer.setblocking(False)
			while True:
				try:
					data = peer.recv(256)
					if not data:
						return got
					got.append(list(data))
				except BlockingIOError:
					return got

		mine, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
		mine.setblocking(False)
		source = kernel.KernelKeySource(mine, welcome(keydClient.FEATURE_WAIT | keydClient.FEATURE_POINTER))
		result = {"beforeCapture": source.canPoint}
		source._holding = True
		result["canPoint"] = source.canPoint
		source.pointerMove(100, 70000)
		source.pointerButton(keydClient.POINTER_LEFT, True)
		result["downAtOnce"] = source.isPointerButtonDown(keydClient.POINTER_LEFT)
		source.pointerButton(keydClient.POINTER_RIGHT, True)
		source._sendPointQueue()
		result["sent"] = received(peer)
		for tag in (1, 2):
			source._onMessage(keydClient.Pointed(tag, keydClient.POINTED_OUT), 0.0)
			source._sendPointQueue()
			result["sent"].extend(received(peer))
		# The right press is refused: it is not down after all.
		source._onMessage(keydClient.Pointed(3, keydClient.POINTED_REFUSED_STATE), 0.0)
		result["afterRefusal"] = [
			source.isPointerButtonDown(keydClient.POINTER_LEFT),
			source.isPointerButtonDown(keydClient.POINTER_RIGHT),
		]
		# The helper lets go, releasing every button.
		source._onMessage(keydClient.Released(keydClient.RELEASED_BACKGROUND), 0.0)
		result["afterRelease"] = source.isPointerButtonDown(keydClient.POINTER_LEFT)

		mine2, peer2 = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
		mine2.setblocking(False)
		without = kernel.KernelKeySource(mine2, welcome(keydClient.FEATURE_WAIT))
		without._holding = True
		without.pointerMove(1, 1)
		without.pointerButton(keydClient.POINTER_LEFT, True)
		without._sendPointQueue()
		result["withoutFeature"] = [without.canPoint, received(peer2)]
		""",
	)
	assert value["beforeCapture"] is False
	assert value["canPoint"] is True
	assert value["downAtOnce"] is True
	assert value["sent"] == [
		# Tag 1, x 100, y beyond the desktop taken to its edge.
		[0x09, 1, 0, 0, 0, 100, 0, 0xFF, 0xFF],
		[0x0A, 2, 0, 0, 0, 1, 1],
		[0x0A, 3, 0, 0, 0, 2, 1],
	]
	assert value["afterRefusal"] == [True, False]
	assert value["afterRelease"] is False
	assert value["withoutFeature"] == [False, []]


#: In the child: a kernel source on a socket pair whose buffer the test fills, as a helper that stops
#: reading does, and what the helper's end has had of the pointer's messages.
BLOCKED_SOURCE = """
import os
import socket
import struct
import threading
import time

from linuxPlatform.keys import kernel, keydClient

FILLER = bytes(200)


def welcome():
	return keydClient.Welcome(1, keydClient.FEATURE_WAIT | keydClient.FEATURE_POINTER, 0.1, 0.5, 2.0, 1.0)


def connected():
	mine, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
	mine.setblocking(False)
	peer.setblocking(False)
	source = kernel.KernelKeySource(mine, welcome())
	source._holding = True
	return source, mine, peer


def fill(mine):
	\"\"\"Send until the connection takes no more, as when the helper does not read.\"\"\"
	while True:
		try:
			mine.send(FILLER)
		except BlockingIOError:
			return


def pointerMessages(peer):
	\"\"\"The POINTER_ messages the helper's end has, read as the helper reads again; the filler and the
	heartbeats left out.\"\"\"
	got = []
	while True:
		try:
			data = peer.recv(256)
		except BlockingIOError:
			return got
		if not data:
			got.append("closed")
			return got
		if data[0] in (0x09, 0x0A):
			got.append(list(data))
"""


@pytest.mark.rigSession("x11")
def test_aReleaseTheConnectionDidNotTakeGoesOnceItDoesAndAMoveWaitsBehindIt(tmp_path: Path):
	"""A click: the press goes and the helper says it is down, then the connection takes nothing more, as
	when the helper has stopped reading for a moment. The release waits, with a move behind it that would
	otherwise drag, and both go in order once the connection is writable again."""
	value = run(
		tmp_path,
		"""
		source, mine, peer = connected()
		source.pointerButton(keydClient.POINTER_LEFT, True)
		source._sendPointQueue()
		source._onMessage(keydClient.Pointed(1, keydClient.POINTED_OUT), 0.0)
		result = {"press": pointerMessages(peer)}
		fill(mine)
		source.pointerButton(keydClient.POINTER_LEFT, False)
		source.pointerMove(10, 20)
		source.pointerMove(30, 40)
		source._sendPointQueue()
		result["whileBlocked"] = [
			source.isPointerButtonDown(keydClient.POINTER_LEFT),
			["button" if entry.button else "move" for entry in source._pointQueue],
			source._lost,
		]
		# The helper reads again; the connection is writable, and what waited goes.
		result["afterReading"] = pointerMessages(peer)
		source._sendPointQueue()
		result["sent"] = pointerMessages(peer)
		source._onMessage(keydClient.Pointed(2, keydClient.POINTED_OUT), 0.0)
		source._sendPointQueue()
		result["sent"].extend(pointerMessages(peer))
		source._onMessage(keydClient.Pointed(4, keydClient.POINTED_OUT), 0.0)
		result["after"] = [list(source._pointQueue), source._pointerDue(0.0), source._lost]
		""",
		prelude=BLOCKED_SOURCE,
	)
	assert value["press"] == [[0x0A, 1, 0, 0, 0, 1, 1]]
	# NVDA has the button up as asked, and the release waits to go, with the last move behind it.
	assert value["whileBlocked"] == [False, ["button", "move"], False]
	assert value["afterReading"] == []
	assert value["sent"] == [
		[0x0A, 2, 0, 0, 0, 1, 0],
		# The move to 10, 20, tag 3, gave its place to the last one.
		[0x09, 4, 0, 0, 0, 30, 0, 40, 0],
	]
	assert value["after"] == [[], None, False]


@pytest.mark.rigSession("x11")
def test_unlockingAHeldButtonGoesThroughTheSourcesOwnLoopOnceTheConnectionIsWritable(tmp_path: Path):
	"""The left button lock: the press holds the button, then the unlock's release finds the connection
	full. The source's own loop goes on, and sends the release itself as the connection takes it again,
	without anything else to wake it."""
	value = run(
		tmp_path,
		"""
		source, mine, peer = connected()
		source.pointerButton(keydClient.POINTER_LEFT, True)
		source._sendPointQueue()
		source._onMessage(keydClient.Pointed(1, keydClient.POINTED_OUT), 0.0)
		pointerMessages(peer)
		fill(mine)
		now = time.monotonic()
		source._lastEcho = source._nextBeat = now
		loop = threading.Thread(target=source._serve, daemon=True)
		loop.start()
		source.pointerButton(keydClient.POINTER_LEFT, False)
		time.sleep(0.3)
		result = {"queued": ["button" if entry.button else "move" for entry in source._pointQueue], "loopAlive": loop.is_alive()}
		got = []
		deadline = time.monotonic() + 1.5
		while time.monotonic() < deadline and not got:
			got = pointerMessages(peer)
			time.sleep(0.02)
		result["sent"] = got
		peer.send(struct.pack("<BIB", keydClient.POINTED, 2, keydClient.POINTED_OUT))
		while time.monotonic() < deadline and source._pointQueue:
			time.sleep(0.01)
		result["queuedAfter"] = len(source._pointQueue)
		source._stopping = True
		os.write(source._wakeWrite, b"x")
		loop.join(2)
		result["lost"] = source._lost
		""",
		prelude=BLOCKED_SOURCE,
	)
	assert value["queued"] == ["button"]
	assert value["loopAlive"] is True
	assert value["sent"] == [[0x0A, 2, 0, 0, 0, 1, 0]]
	assert value["queuedAfter"] == 0
	assert value["lost"] is False


@pytest.mark.rigSession("x11")
def test_aReleaseThatNeverGoesGivesTheHelperUpSoThatItReleasesTheButton(tmp_path: Path):
	"""While the connection takes nothing for as long as the helper waits on silence, the source gives
	the helper up and closes the connection, which makes the helper release every button it holds."""
	value = run(
		tmp_path,
		"""
		source, mine, peer = connected()
		source.pointerButton(keydClient.POINTER_RIGHT, True)
		source._sendPointQueue()
		source._onMessage(keydClient.Pointed(1, keydClient.POINTED_OUT), 0.0)
		pointerMessages(peer)
		fill(mine)
		source.pointerButton(keydClient.POINTER_RIGHT, False)
		source._sendPointQueue()
		since = source._pointQueue[0].deadline - 2.0
		result = {"before": source._pointerDue(since + 1.0) == since + 2.0, "lostBefore": source._lost}
		source._pointerDue(since + 2.0)
		result["lost"] = source._lost
		result["queue"] = list(source._pointQueue)
		closed = False
		while True:
			try:
				data = peer.recv(256)
			except BlockingIOError:
				break
			if not data:
				closed = True
				break
		result["closed"] = closed
		""",
		prelude=BLOCKED_SOURCE,
	)
	assert value["before"] is True
	assert value["lostBefore"] is False
	assert value["lost"] is True
	assert value["queue"] == []
	assert value["closed"] is True


@pytest.mark.rigSession("x11")
def test_everyPixelOfTheDesktopMapsOntoTheHelpersAxesAndBack(tmp_path: Path):
	value = run(
		tmp_path,
		"""
		from linuxPlatform import pointer

		wrong = []
		for bounds in [(0, 0, 1920, 1080), (0, 0, 4480, 1440), (-1366, 0, 3286, 1080), (0, 0, 3, 2)]:
			left, top, width, height = bounds
			for x in range(left, left + width, max(1, width // 997)):
				hx, _ = pointer.toHelperRange(x, top, bounds)
				if not 0 <= hx <= 0xFFFF or pointer.fromHelperRange(hx, 0, bounds)[0] != x:
					wrong.append([bounds, x, hx])
			for y in [top, top + height - 1]:
				_, hy = pointer.toHelperRange(left, y, bounds)
				if pointer.fromHelperRange(0, hy, bounds)[1] != y:
					wrong.append([bounds, y, hy])
		result = {
			"wrong": wrong[:10],
			"offTheDesktop": [
				pointer.toHelperRange(-50, 99999, (0, 0, 1920, 1080)),
				pointer.toHelperRange(1920, 1080, (0, 0, 1920, 1080)),
			],
		}
		""",
	)
	assert value["wrong"] == []
	# Beyond the desktop is the middle of its edge pixel.
	assert value["offTheDesktop"] == [[17, 65505], [65518, 65505]]


@pytest.mark.rigSession("x11")
def test_aWaylandSessionMovesAndClicksThroughTheHelper(tmp_path: Path):
	value = run(
		tmp_path,
		"""
		import winUser
		from linuxPlatform import NoLinuxImplementation, pointer

		result = {"canSendWithout": pointer.canSend()}
		try:
			winUser.setCursorPos(10, 10)
			result["withoutHelper"] = "sent"
		except NoLinuxImplementation as e:
			result["withoutHelper"] = str(e)
		inputHook.pointerSource = lambda: fake
		pointer.desktopBounds = lambda: (0, 0, 1920, 1080)
		result["canSend"] = pointer.canSend()
		winUser.setCursorPos(960, 540)
		result["position"] = winUser.getCursorPos()
		winUser.mouse_event(winUser.MOUSEEVENTF_MOVE, 5, -3, 0, 0)
		result["moved"] = winUser.getCursorPos()
		winUser.mouse_event(winUser.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
		result["leftLocked"] = bool(winUser.getKeyState(winUser.VK_LBUTTON) & 1 << 15)
		winUser.mouse_event(winUser.MOUSEEVENTF_LEFTUP | winUser.MOUSEEVENTF_RIGHTDOWN | winUser.MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
		result["leftAfter"] = bool(winUser.getKeyState(winUser.VK_LBUTTON) & 1 << 15)
		winUser.mouse_event(winUser.MOUSEEVENTF_MOVE | winUser.MOUSEEVENTF_ABSOLUTE, 32768, 0, 0, 0)
		result["absolute"] = winUser.getCursorPos()
		try:
			winUser.mouse_event(winUser.MOUSEEVENTF_MIDDLEDOWN | winUser.MOUSEEVENTF_WHEEL, 0, 0, 120, 0)
		except NoLinuxImplementation:
			result["wheel"] = "refused"
		result["sent"] = fake.sent
		result["swapped"] = pointer.buttonsSwapped()
		""",
		env=WAYLAND,
		prelude=FAKE_SOURCE,
		# Without the helper, and for the wheel, which it does not send.
		ignoring=("noLinuxImplementation",),
	)
	assert value["canSendWithout"] is False
	assert "linda-keyd does not move the pointer" in value["withoutHelper"]
	assert value["canSend"] is True
	assert value["position"] == [960, 540]
	assert value["moved"] == [965, 537]
	assert (value["leftLocked"], value["leftAfter"]) == (True, False)
	assert value["absolute"] == [960, 0]
	# Refuse unsupported combinations as a whole, leaving no button pressed.
	assert value["wheel"] == "refused"
	assert value["sent"] == [
		["move", 32785, 32798],
		["move", 32955, 32616],
		["button", 1, True],
		["button", 1, False],
		["button", 2, True],
		["button", 2, False],
		["move", 32768, 0],
	]
	# Asked of no X server, which on GNOME a first connection would start.
	assert value["swapped"] is False


@pytest.mark.rigSession("x11")
def test_theClickCommandsAskAsTheyRunWhetherTheHelperMovesThePointer(tmp_path: Path):
	value = run(
		tmp_path,
		"""
		import languageHandler

		languageHandler.setLanguage("en")
		import NVDAHelper  # noqa: F401
		import globalCommands
		import queueHandler
		import ui

		queueHandler.queueFunction = lambda queue, callback, *args: callback(*args)
		spoken = []
		ui.message = spoken.append
		commands = globalCommands.commands
		cls = globalCommands.GlobalCommands
		names = ["leftMouseClick", "rightMouseClick", "toggleLeftMouseButton", "toggleRightMouseButton"]
		result = {
			"described": [bool(getattr(cls, f"script_{n}").__doc__) for n in names],
			"bound": sorted(
				g for g, s in commands._gestureMap.items() if s.__name__[len("script_") :] in names
			),
		}
		commands.script_leftMouseClick(None)
		result["without"] = list(spoken)
		spoken.clear()
		inputHook.pointerSource = lambda: fake
		commands.script_leftMouseClick(None)
		commands.script_toggleRightMouseButton(None)
		commands.script_toggleRightMouseButton(None)
		result["with"] = list(spoken)
		result["sent"] = fake.sent
		# The scroll commands and the move to the navigator object stay unavailable: no wheel, and no
		# object has a place on the screen in a Wayland session.
		spoken.clear()
		commands.script_mouseScrollUp(None)
		commands.script_moveMouseToNavigatorObject(None)
		result["others"] = list(spoken)
		""",
		env=WAYLAND,
		prelude=FAKE_SOURCE,
	)
	assert value["described"] == [True] * 4
	assert value["bound"], "the commands keep their keys"
	assert value["without"] == [UNAVAILABLE]
	assert value["with"] == ["Left click", "Right mouse button locked", "Right mouse button unlocked"]
	assert value["sent"] == [
		["button", 1, True],
		["button", 1, False],
		["button", 2, True],
		["button", 2, False],
	]
	assert value["others"] == [UNAVAILABLE, UNAVAILABLE]


@pytest.mark.rigSession("x11")
def test_aClickWaitsForTheFirstMoveAcrossAFullSocket(tmp_path: Path):
	value = run(
		tmp_path,
		"""
		source, mine, peer = connected()
		fill(mine)
		source.pointerMove(30, 40)
		source.pointerButton(keydClient.POINTER_LEFT, True)
		source.pointerButton(keydClient.POINTER_LEFT, False)
		source._sendPointQueue()
		result = {"blocked": pointerMessages(peer)}
		source._sendPointQueue()
		result["move"] = pointerMessages(peer)
		source._onMessage(keydClient.Pointed(1, keydClient.POINTED_OUT), time.monotonic())
		source._sendPointQueue()
		result["press"] = pointerMessages(peer)
		source._onMessage(keydClient.Pointed(2, keydClient.POINTED_OUT), time.monotonic())
		source._sendPointQueue()
		result["release"] = pointerMessages(peer)
		""",
		prelude=BLOCKED_SOURCE,
	)
	assert value["blocked"] == []
	assert value["move"] == [[0x09, 1, 0, 0, 0, 30, 0, 40, 0]]
	assert value["press"] == [[0x0A, 2, 0, 0, 0, 1, 1]]
	assert value["release"] == [[0x0A, 3, 0, 0, 0, 1, 0]]


@pytest.mark.rigSession("x11")
def test_aRefusedMoveCancelsItsClickAndNeedsANewPosition(tmp_path: Path):
	value = run(
		tmp_path,
		"""
		source, mine, peer = connected()
		replies = []
		source.pointerMove(30, 40)
		source.pointerButton(keydClient.POINTER_LEFT, True, click=True, done=replies.append)
		source._sendPointQueue()
		result = {"move": pointerMessages(peer), "early": list(replies)}
		# An unrelated or stale acknowledgement cannot advance the click.
		source._onMessage(keydClient.Pointed(8, keydClient.POINTED_OUT), time.monotonic())
		source._sendPointQueue()
		result["wrongTag"] = pointerMessages(peer)
		source._onMessage(keydClient.Pointed(1, keydClient.POINTED_REFUSED_FULL), time.monotonic())
		# This may have raced the rejected move. Never click at the previous coordinates.
		source.pointerButton(keydClient.POINTER_LEFT, True, click=True, done=replies.append)
		source._sendPointQueue()
		result["refused"] = [source.pointerPosition(), pointerMessages(peer), list(replies), source._lost]
		source.pointerMove(60, 70)
		source.pointerButton(keydClient.POINTER_RIGHT, True, click=True, done=replies.append)
		for tag in (4, 5, 6):
			source._sendPointQueue()
			source._onMessage(keydClient.Pointed(tag, keydClient.POINTED_OUT), time.monotonic())
		result["fresh"] = [pointerMessages(peer), replies]
		""",
		prelude=BLOCKED_SOURCE,
	)
	assert value["move"] == [[0x09, 1, 0, 0, 0, 30, 0, 40, 0]]
	assert value["early"] == value["wrongTag"] == []
	assert value["refused"] == [None, [], [False, False], False]
	assert value["fresh"] == [
		[[0x09, 4, 0, 0, 0, 60, 0, 70, 0], [0x0A, 5, 0, 0, 0, 2, 1], [0x0A, 6, 0, 0, 0, 2, 0]],
		[False, False, True],
	]


@pytest.mark.rigSession("x11")
@pytest.mark.parametrize("reason", ["refused", "session", "timeout"])
def test_everyCancelledClickReceivesOneResult(tmp_path: Path, reason: str):
	value = run(
		tmp_path,
		f"""
		source, mine, peer = connected()
		replies = []
		source.pointerMove(30, 40)
		for button in (keydClient.POINTER_LEFT, keydClient.POINTER_RIGHT):
			source.pointerButton(button, True, click=True, done=lambda ok, b=button: replies.append([b, ok]))
		source._sendPointQueue()
		assert len(pointerMessages(peer)) == 1
		if {reason!r} == "refused":
			source._onMessage(keydClient.Pointed(1, keydClient.POINTED_REFUSED_FULL), time.monotonic())
		elif {reason!r} == "session":
			source._onReleased(keydClient.RELEASED_BACKGROUND)
		else:
			source._pointerDue(source._pointerDue(time.monotonic()))
		source._sendPointQueue()
		source._forgetPointer()
		result = [pointerMessages(peer), replies]
		""",
		prelude=BLOCKED_SOURCE,
	)
	assert value == [[], [[1, False], [2, False]]]


@pytest.mark.rigSession("x11")
def test_aBrokenPointerCallbackDoesNotStopKeyboardProcessing(tmp_path: Path):
	value = run(
		tmp_path,
		"""
		source, mine, peer = connected()
		errors, replies = [], []
		kernel._logEnvironmentError = errors.append
		def broken(ok):
			raise RuntimeError("notification failed")
		source.pointerButton(keydClient.POINTER_LEFT, True, done=broken)
		source.pointerButton(keydClient.POINTER_RIGHT, True, done=replies.append)
		source._sendPointQueue()
		source._onMessage(keydClient.Pointed(1, keydClient.POINTED_REFUSED_STATE), time.monotonic())
		result = [source.canPoint, source._lost, len(errors), replies]
		""",
		prelude=BLOCKED_SOURCE,
	)
	assert value == [True, False, 1, [False]]


@pytest.mark.rigSession("x11")
def test_aMissingOrLateReplyNeverReplaysTheQueuedClick(tmp_path: Path):
	value = run(
		tmp_path,
		"""
		source, mine, peer = connected()
		source.pointerMove(30, 40)
		source.pointerButton(keydClient.POINTER_LEFT, True, click=True)
		source._sendPointQueue()
		result = {"sent": pointerMessages(peer)}
		deadline = source._pointerDue(time.monotonic())
		source._onMessage(keydClient.Pointed(1, keydClient.POINTED_OUT), deadline)
		source._sendPointQueue()
		result["after"] = [source._lost, source.canPoint, pointerMessages(peer), len(source._pointQueue)]
		""",
		prelude=BLOCKED_SOURCE,
	)
	assert value["sent"] == [[0x09, 1, 0, 0, 0, 30, 0, 40, 0]]
	assert value["after"] == [False, False, [], 0]


@pytest.mark.rigSession("x11")
def test_pointerQueueIsBoundedBeforeTheWorkerRunsAndReleasesOnOverflow(tmp_path: Path):
	value = run(
		tmp_path,
		"""
		source, mine, peer = connected()
		for i in range(5000):
			source.pointerMove(i, i)
		result = {"coalesced": [len(source._commands), len(source._pointQueue), source.pointerPosition()]}
		# Once a press may have reached the virtual device, losing the queue must also
		# disconnect the socket so that the helper releases anything it was holding.
		source._sendPointQueue()
		source._onMessage(keydClient.Pointed(5000, keydClient.POINTED_OUT), time.monotonic())
		source.pointerButton(keydClient.POINTER_RIGHT, True)
		source._sendPointQueue()
		pointerMessages(peer)
		for _ in range(5000):
			source.pointerButton(keydClient.POINTER_LEFT, True, click=True)
		result["bounded"] = len(source._pointQueue) <= kernel.POINTER_LIMIT
		source._sendPointQueue()
		result["closed"] = [source._lost, pointerMessages(peer)]
		""",
		prelude=BLOCKED_SOURCE,
	)
	assert value["coalesced"] == [0, 1, [4999, 4999]]
	assert value["bounded"]
	assert value["closed"] == [True, ["closed"]]


@pytest.mark.rigSession("x11")
def test_losingTheSeatCancelsQueuedInputAndTheOldPosition(tmp_path: Path):
	value = run(
		tmp_path,
		"""
		source, mine, peer = connected()
		source.pointerMove(10, 20)
		source.pointerButton(keydClient.POINTER_LEFT, True, click=True)
		source._sendPointQueue()
		pointerMessages(peer)
		source._onMessage(keydClient.Released(keydClient.RELEASED_BACKGROUND), time.monotonic())
		source.pointerButton(keydClient.POINTER_LEFT, True, click=True)
		source._holding = True
		source._onMessage(keydClient.Pointed(1, keydClient.POINTED_OUT), time.monotonic())
		source._sendPointQueue()
		result = [source.pointerPosition(), pointerMessages(peer), source.canPoint]
		""",
		prelude=BLOCKED_SOURCE,
	)
	assert value == [None, [], True]


@pytest.mark.rigSession("x11")
def test_aRefusedReleaseDropsTheConnectionButLosingOnlyThePointerKeepsTheKeyboard(tmp_path: Path):
	value = run(
		tmp_path,
		"""
		result = []
		for outcome in (keydClient.POINTED_REFUSED_STATE, keydClient.POINTED_LOST):
			source, mine, peer = connected()
			done = []
			source.pointerButton(keydClient.POINTER_RIGHT, True, click=True, done=done.append)
			source._sendPointQueue()
			source._onMessage(keydClient.Pointed(1, keydClient.POINTED_OUT), time.monotonic())
			source._sendPointQueue()
			pointerMessages(peer)
			assert not done
			source._onMessage(keydClient.Pointed(2, outcome), time.monotonic())
			result.append([done, source.canPoint, source._lost, pointerMessages(peer)])
		""",
		prelude=BLOCKED_SOURCE,
	)
	assert value == [[[False], False, True, ["closed"]], [[False], False, False, []]]


@pytest.mark.rigSession("x11")
def test_x11NegotiatesKeyboardFeaturesWithoutRequestingAPointer(tmp_path: Path):
	value = run(
		tmp_path,
		"""
		from linuxPlatform.keys import keydClient, route
		keydClient.connect = lambda path, wait, features: features
		requested = route.RoutedKeySource("auto", "unused")._connect(1.0)
		result = [bool(requested & keydClient.FEATURE_POINTER), bool(requested & keydClient.FEATURE_TYPING)]
		""",
	)
	assert value == [False, True]


@pytest.mark.rigSession("x11")
def test_aClickIsAnnouncedOnlyAfterTheHelperConfirmsBothTransitions(tmp_path: Path):
	value = run(
		tmp_path,
		"""
		import languageHandler
		languageHandler.setLanguage("en")
		import NVDAHelper
		import globalCommands
		import queueHandler
		import ui
		from linuxPlatform import inputHook

		source, mine, peer = connected()
		inputHook.pointerSource = lambda: source
		spoken = []
		ui.message = spoken.append
		queueHandler.queueFunction = lambda queue, callback, *args: callback(*args)
		globalCommands.commands.script_leftMouseClick(None)
		source._sendPointQueue()
		result = {"before": list(spoken)}
		source._onMessage(keydClient.Pointed(1, keydClient.POINTED_OUT), time.monotonic())
		source._sendPointQueue()
		result["pressed"] = list(spoken)
		source._onMessage(keydClient.Pointed(2, keydClient.POINTED_OUT), time.monotonic())
		result["confirmed"] = list(spoken)
		spoken.clear()
		globalCommands.commands.script_rightMouseClick(None)
		source._sendPointQueue()
		source._onMessage(keydClient.Pointed(3, keydClient.POINTED_REFUSED_STATE), time.monotonic())
		result["refused"] = list(spoken)
		""",
		env=WAYLAND,
		prelude=BLOCKED_SOURCE,
	)
	assert value == {"before": [], "pressed": [], "confirmed": ["Left click"], "refused": [UNAVAILABLE]}
