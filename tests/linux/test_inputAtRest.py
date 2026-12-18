"""Keyboard, mouse, touch and braille initialise, idle and terminate on Linux, touching no device.

What is held here is that each of these starts and stops cleanly, and that synthetic key events
handed to linuxPlatform.inputHook, which takes the place of the Windows hooks, reach a script through
inputCore with what a key source answers of the layout and the key states, as test_keys.py has them
end to end. Run under the rig:

	nix develop . -c tests/linux/rig python3 -m pytest -p no:cacheprovider tests/linux/test_inputAtRest.py
"""

import logging
import os
import textwrap
from pathlib import Path

import harness
import pytest
from inputChild import BRAILLE_DOWN, BRAILLE_UP, OBJECTS, PRELUDE

#: The dev shell's ICU, which textUtils loads at import for segmentation, as upstream loads Windows'.
ICU_DIRECTORY = os.environ.get("LINDA_ICU_LIB_DIR")
#: The file name of liblouis, which linuxPlatform.bootstrap has louis load before anything else.
LIBLOUIS = "liblouis.so"
#: Linda's MathCAT binding loads the library at import. Allow only the configured build.
MATHCAT_LIBRARY = os.environ.get("LINDA_MATHCAT_LIB")
if MATHCAT_LIBRARY is None and (libDir := os.environ.get("LINDA_LIB_DIR")):
	MATHCAT_LIBRARY = os.path.join(libDir, "liblinda_mathcat.so")


def isExpectedLibrary(reach: str) -> bool:
	if not reach.startswith("ctypes.dlopen "):
		return False
	path = reach.removeprefix("ctypes.dlopen ")
	return (
		os.path.basename(path) == LIBLOUIS
		or path == MATHCAT_LIBRARY
		or bool(ICU_DIRECTORY and os.path.dirname(path) == ICU_DIRECTORY)
	)


def reachedPastTheProcess(done: harness.ChildResult) -> list[str]:
	"""What the run reached past its process, from the harness's record of it from the child's start:
	device and system files, sockets, native libraries other than ICU, liblouis and MathCAT, and child
	processes."""
	return [reach for reach in done.reached if not isExpectedLibrary(reach)]


def run(
	tmpPath: Path, *pieces: str, objects: bool = False, recordLevel: int = logging.ERROR
) -> tuple[harness.ChildResult, object]:
	"""Run the pieces after the prelude; return the child's result and the value they left in result.

	:param recordLevel: As for harness.runChild.
	"""
	code = PRELUDE + (OBJECTS if objects else "") + "".join(textwrap.dedent(p) for p in pieces)
	# The rig's display is there, but these tests hand keys to inputHook themselves.
	done = harness.runChild(tmpPath, code, recordLevel=recordLevel, env={"LINDA_KEYS": "off"})
	assert done.error is None, done.error
	reached = reachedPastTheProcess(done)
	assert not reached, f"reached past the process: {reached}"
	return done, done.value


def test_keyboardInitializesAndTerminates(tmp_path: Path):
	done, value = run(
		tmp_path,
		"""
		import inputCore
		import keyboardHandler
		from linuxPlatform import inputHook

		inputCore.initialize()
		keyboardHandler.initialize(Observer())
		running = inputHook.isRunning()
		state = {
			name: type(getattr(keyboardHandler, name)).__name__
			for name in (
				"keyCounter",
				"currentModifiers",
				"trappedKeys",
				"passKeyThroughCount",
				"lastNVDAModifier",
				"stickyNVDAModifier",
				"stickyNVDAModifierLocked",
				"ignoreInjected",
			)
		}
		keyboardHandler.terminate()
		inputCore.terminate()
		result = {"running": running, "after": inputHook.isRunning(), "state": state}
		""",
		objects=True,
	)
	done.assertClean()
	assert value == {
		"running": True,
		"after": False,
		"state": {
			"keyCounter": "int",
			"currentModifiers": "set",
			"trappedKeys": "set",
			"passKeyThroughCount": "int",
			"lastNVDAModifier": "NoneType",
			"stickyNVDAModifier": "NoneType",
			"stickyNVDAModifierLocked": "bool",
			"ignoreInjected": "bool",
		},
	}


def test_inputHookTerminateWithoutInitializeRaises(tmp_path: Path):
	done, value = run(
		tmp_path,
		"""
		import winInputHook

		winInputHook.initialize()
		winInputHook.initialize()
		winInputHook.terminate()
		winInputHook.terminate()
		try:
			winInputHook.terminate()
		except RuntimeError as e:
			result = str(e)
		""",
	)
	done.assertClean()
	assert value == "winInputHook not running"


def test_deliveryFollowsTheHookState(tmp_path: Path):
	done, value = run(
		tmp_path,
		"""
		import winInputHook
		from linuxPlatform import inputHook

		KEY = (0x51, 0x10, False, False)
		MOVE = (0x0200, 10, 20, False)


		def attempt(deliver, *args):
			try:
				return deliver(*args)
			except RuntimeError as e:
				return str(e)


		result = {"stopped": [attempt(inputHook.deliverKey, *KEY, False), attempt(inputHook.deliverMouse, *MOVE)]}
		winInputHook.initialize()
		# Until a handler registers, the hooks pass every event on, as Windows' do.
		result["noCallbacks"] = [inputHook.deliverKey(*KEY, False), inputHook.deliverKey(*KEY, True), inputHook.deliverMouse(*MOVE)]
		calls = []


		def callback(name, answer):
			def record(*args):
				calls.append([name, *args])
				return answer

			return record


		# Answers that are neither equal to the booleans nor booleans themselves, so that only a conversion
		# to bool passes.
		winInputHook.setCallbacks(keyUp=callback("up", "x"), keyDown=callback("down", []), mouse=callback("mouse", []))
		result["answers"] = [inputHook.deliverKey(*KEY, False), inputHook.deliverKey(*KEY, True), inputHook.deliverMouse(*MOVE)]
		result["calls"] = calls
		winInputHook.terminate()
		result["terminated"] = attempt(inputHook.deliverKey, *KEY, False)
		""",
	)
	done.assertClean()
	assert value == {
		"stopped": ["winInputHook not running"] * 2,
		"noCallbacks": [True, True, True],
		"answers": [False, True, False],
		"calls": [
			["down", 0x51, 0x10, False, False],
			["up", 0x51, 0x10, False, False],
			["mouse", 0x0200, 10, 20, False],
		],
		"terminated": "winInputHook not running",
	}


#: Windows virtual-key and scan codes of the NVDA key the seam tests press.
INSERT = (0x2D, 0x52, True)

SEAM = f"""
import globalPluginHandler
import inputCore
import keyboardHandler
import queueHandler
import scriptHandler
from linuxPlatform import inputHook

INSERT = {INSERT!r}
ran = []


def press(key):
	return inputHook.deliverKey(*key, False, False)


def release(key):
	return inputHook.deliverKey(*key, False, True)


def drain():
	\"\"\"Run the queued scripts as the core pump would, and name everything queued.\"\"\"
	queued = []
	while not queueHandler.eventQueue.empty():
		func, args, kwargs = queueHandler.eventQueue.get_nowait()
		queued.append(func.__qualname__)
		if func is scriptHandler._queueScriptCallback:
			func(*args, **kwargs)
	return queued


inputCore.initialize()
keyboardHandler.initialize(Observer())
"""


def test_captureLayerAnswersCompleteTheSeam(tmp_path: Path):
	done, value = run(
		tmp_path,
		SEAM,
		"""
		import winUser

		NUMPAD_PLUS = (0x6B, 0x4E, False)
		BRACKET = (0xDB, 0x1A, False)


		# Answers from a live layout and key states, as whatever captures the keyboard would give them.
		def mapVirtualKeyToChar(vkCode):
			return {0xDB: ord("["), 0xBE: ord(".")}.get(vkCode, 0)


		numLock = [0]


		def getKeyState(vkCode):
			return numLock[0] if vkCode == winUser.VK_NUMLOCK else 0


		inputHook.mapVirtualKeyToChar = mapVirtualKeyToChar
		inputHook.getKeyState = getKeyState


		class Plugin2(globalPluginHandler.GlobalPlugin):
			def script_bracket(self, gesture):
				ran.append([inputCore.normalizeGestureIdentifier(i) for i in gesture.identifiers])

			script_plus = script_bracket

			__gestures = {"kb:NVDA+[": "bracket", "kb:numpadPlus": "plus"}


		globalPluginHandler.runningPlugins.add(Plugin2())
		passed = [press(INSERT), press(BRACKET), release(BRACKET), release(INSERT)]
		passed += [press(NUMPAD_PLUS), release(NUMPAD_PLUS)]
		drain()
		numLock[0] = 1
		passed += [press(NUMPAD_PLUS), release(NUMPAD_PLUS)]
		drain()
		result = {"passed": passed, "ran": ran}
		keyboardHandler.terminate()
		""",
		objects=True,
	)
	done.assertClean()
	assert value == {
		# With num lock on, the numpad plus key types and is not say all.
		"passed": [False, False, False, False, False, False, True, True],
		"ran": [["kb(desktop):[+nvda", "kb:[+nvda"], ["kb(desktop):numpadplus", "kb:numpadplus"]],
	}


def test_scriptWithAltRuns(tmp_path: Path):
	done, value = run(
		tmp_path,
		SEAM,
		"""
		CONTROL = (0xA2, 0x1D, False)
		ALT = (0xA4, 0x38, False)
		N = (0x4E, 0x31, False)


		class Plugin2(globalPluginHandler.GlobalPlugin):
			def script_alt(self, gesture):
				ran.append("alt")

			__gestures = {"kb:control+alt+n": "alt"}


		globalPluginHandler.runningPlugins.add(Plugin2())
		passed = [press(CONTROL), press(ALT), press(N), release(N), release(ALT), release(CONTROL)]
		# Alt pressed and released alone would open a menu on Windows, so before the script runs
		# keyboardHandler injects a key the application ignores, which no X key is.
		drain()
		result = {"passed": passed, "ran": ran}
		keyboardHandler.terminate()
		""",
		objects=True,
	)
	done.assertClean()
	assert value == {
		"passed": [True, True, False, False, True, True],
		"ran": ["alt"],
	}


def test_mouseInitializesAndTerminates(tmp_path: Path):
	done, value = run(
		tmp_path,
		"""
		import wx

		# The rig's private display; core.main has made the application by this point.
		app = wx.App()
		import api
		import mouseHandler
		import watchdog
		from linuxPlatform import inputHook

		mouseHandler.initialize()
		mouseObjectIsDesktop = api.getMouseObject() is api.getDesktopObject()
		passed = inputHook.deliverMouse(mouseHandler.WM_MOUSEMOVE, 10, 20, False)
		moved = [mouseHandler.mouseMoved, list(mouseHandler.curMousePos)]
		# While the watchdog recovers from a freeze the hook passes mouse events on without NVDA seeing them.
		watchdog.isAttemptingRecovery = True
		try:
			passedInRecovery = inputHook.deliverMouse(mouseHandler.WM_MOUSEMOVE, 30, 40, False)
		finally:
			watchdog.isAttemptingRecovery = False
		movedInRecovery = list(mouseHandler.curMousePos)
		mouseHandler.terminate()
		result = {
			"mouseObjectIsDesktop": mouseObjectIsDesktop,
			"passed": passed,
			"moved": moved,
			"passedInRecovery": passedInRecovery,
			"movedInRecovery": movedInRecovery,
			"running": inputHook.isRunning(),
			"timer": mouseHandler._shapeTimer,
		}
		app.Destroy()
		""",
		objects=True,
	)
	done.assertClean()
	assert value == {
		"mouseObjectIsDesktop": True,
		"passed": True,
		"moved": [True, [10, 20]],
		"passedInRecovery": True,
		"movedInRecovery": [10, 20],
		"running": False,
		"timer": None,
	}


def test_bdDetectReportsNoDevices(tmp_path: Path):
	done, value = run(
		tmp_path,
		"""
		import bdDetect
		import hwPortUtils

		bdDetect.initialize()
		fetcher = bdDetect.deviceInfoFetcher
		result = {
			"comPorts": fetcher.comPorts,
			"usbDevices": fetcher.usbDevices,
			"hidDevices": fetcher.hidDevices,
			"usbComPorts": fetcher.usbComPorts,
			"listed": [
				list(hwPortUtils.listComPorts(onlyAvailable=False)),
				list(hwPortUtils.listUsbDevices(onlyAvailable=False)),
				list(hwPortUtils.listHidDevices(onlyAvailable=False)),
			],
			"usbDrivers": list(bdDetect.getDriversForConnectedUsbDevices()),
			"bluetoothDrivers": list(bdDetect.getDriversForPossibleBluetoothDevices()),
			"registered": len(bdDetect._driverDevices) > 0,
		}
		bdDetect.terminate()
		result["afterTerminate"] = [bdDetect.deviceInfoFetcher, len(bdDetect._driverDevices)]
		""",
	)
	done.assertClean()
	# Each listing is asked for twice, by the fetcher and here, and noted as a gap once.
	assert sorted(done.noLinuxImplementation) == [
		"hwPortUtils.listComPorts",
		"hwPortUtils.listHidDevices",
		"hwPortUtils.listUsbDevices",
	]
	assert value == {
		"comPorts": [],
		"usbDevices": [],
		"hidDevices": [],
		"usbComPorts": [],
		"listed": [[], [], []],
		"usbDrivers": [],
		"bluetoothDrivers": [],
		"registered": True,
		"afterTerminate": [None, 0],
	}


def test_brailleWithNoBrailleDisplay(tmp_path: Path):
	done, value = run(
		tmp_path,
		"""
		import config

		config.conf["braille"]["display"] = "noBraille"
		""",
		BRAILLE_UP,
		"""
		up = {
			"display": handler.display.name,
			"detector": handler._detector,
			"ackTimer": isinstance(handler.ackTimerHandle, WaitableTimer),
		}
		braille.pumpAll()
		""",
		BRAILLE_DOWN,
		"""
		import threading

		result = {
			**up,
			"handler": braille.handler,
			"ackTimerAfter": handler.ackTimerHandle,
			"threads": [t.name for t in threading.enumerate()],
		}
		""",
	)
	done.assertClean()
	assert value == {
		"display": "noBraille",
		"detector": None,
		"ackTimer": True,
		"handler": None,
		"ackTimerAfter": None,
		"threads": ["MainThread"],
	}


def test_brailleAutomaticDetectionFindsNothing(tmp_path: Path):
	done, value = run(
		tmp_path,
		"""
		import config

		config.conf["braille"]["display"] = "auto"
		""",
		BRAILLE_UP,
		"""
		detector = handler._detector
		scanned = detector is not None and detector._queuedFuture.result(10) is None
		up = {"display": handler.display.name, "scanned": scanned}
		""",
		BRAILLE_DOWN,
		"""
		import threading

		result = {**up, "threads": [t.name for t in threading.enumerate()]}
		""",
	)
	done.assertClean()
	assert value == {"display": "noBraille", "scanned": True, "threads": ["MainThread"]}


ACK_DISPLAY = """
import threading
import time

from braille.display.driver import BrailleDisplayDriver
from logHandler import log

# The timeout is logged at DEBUG, and a record below its logger's level is never made.
log.setLevel(log.DEBUG)


class AckDisplay(BrailleDisplayDriver):
	name = "testAck"
	description = "acknowledges writes"
	isThreadSafe = True
	receivesAckPackets = True
	timeout = 0.25

	def __init__(self):
		super().__init__()
		self.numCells = 4
		self.written = []

	def display(self, cells):
		self.written.append(list(cells))


resetterCalls = []
_resetter = handler._ackTimeoutResetter


def recordingResetter(param):
	resetterCalls.append(param)
	_resetter(param)


# The handler arms its timer with whatever this holds when it writes. Counting the calls, rather than
# the timeouts logged, sees a timer that was not cancelled even after the acknowledgement.
handler._ackTimeoutResetter = recordingResetter
display = AckDisplay()
handler.display = display
handler.queuedWrite = [1, 2, 3, 4]
handler._writeCellsInBackground()
deadline = time.monotonic() + 30
# The handler waits for an acknowledgement before it arms the timer; acknowledging in between would
# cancel nothing.
while handler.ackTimerHandle._thread is None and not resetterCalls and time.monotonic() < deadline:
	time.sleep(0.005)
armed = handler.ackTimerHandle._thread is not None
awaiting = display._awaitingAck
"""


@pytest.mark.parametrize("acknowledged", (False, True))
def test_brailleAckTimer(tmp_path: Path, acknowledged: bool):
	done, value = run(
		tmp_path,
		"""
		import config

		config.conf["braille"]["display"] = "noBraille"
		""",
		BRAILLE_UP,
		ACK_DISPLAY,
		f"""
		if {acknowledged!r}:
			display._handleAck()
			# Twice the display's timeout, when a timer that was not cancelled would fire, and then as long
			# again.
			time.sleep(1)
		else:
			# The timer is due at twice the display's timeout, and a loaded machine runs it later.
			deadline = time.monotonic() + 30
			while display._awaitingAck and time.monotonic() < deadline:
				time.sleep(0.005)
		up = {{
			"written": [list(cells) for cells in display.written],
			"armed": armed,
			"awaitingAfterWrite": awaiting,
			"awaitingNow": display._awaitingAck,
			"timerRan": len(resetterCalls),
		}}
		# The test's display has no configuration section for terminate to save its settings to.
		handler.display = None
		""",
		BRAILLE_DOWN,
		"""
		result = up
		""",
		recordLevel=logging.DEBUG,
	)
	done.assertClean()
	timedOut = [record for record in done.logRecords if "ACK packet timed out" in record]
	assert len(timedOut) == (0 if acknowledged else 1), timedOut
	assert value == {
		"written": [[1, 2, 3, 4]],
		"armed": True,
		"awaitingAfterWrite": True,
		"awaitingNow": False,
		"timerRan": 0 if acknowledged else 1,
	}
