"""hwIo on Linux: the background thread's queued functions, waitable timers and clean stop, and no device opened.

The first test is upstream's tests/unit/test_hwIo.py, unchanged in substance; the rest hold the
Linux thread to the behaviour upstream's Windows thread has and its callers rely on. Run under the rig:

	nix develop . -c tests/linux/rig python3 -m pytest -p no:cacheprovider tests/linux/test_hwIo.py
"""

import textwrap
from pathlib import Path

import harness

#: Enters NVDA's import cycle where core.main does, and starts the thread.
PRELUDE = """
import threading
import time

import NVDAHelper  # noqa: F401
import hwIo
from hwIo.ioThread import IoThread

#: The longest any wait for an event may take. A wait returns as soon as its event is set, so this
#: is generous: it only has to outlast a heavily loaded machine.
WAIT = 60

hwIo.initialize()
"""


def runWithThread(tmpPath: Path, body: str) -> harness.ChildResult:
	return harness.runChild(tmpPath, PRELUDE + textwrap.dedent(body))


def test_queuedFunctionRunsWithItsParam(tmp_path: Path):
	done = runWithThread(
		tmp_path,
		"""
		event = threading.Event()
		received = []

		def apc(param: int) -> None:
			received.append(param)
			event.set()

		assert not event.is_set()
		hwIo.bgThread.queueAsApc(apc, 42)
		result = {"ran": event.wait(WAIT), "received": received}
		hwIo.terminate()
		""",
	)
	done.assertClean()
	assert done.value == {"ran": True, "received": [42]}


def test_queuedFunctionsRunInOrderOnTheThread(tmp_path: Path):
	done = runWithThread(
		tmp_path,
		"""
		calls = []
		finished = threading.Event()

		def record(param: int) -> None:
			current = threading.current_thread()
			calls.append((param, isinstance(current, IoThread), current is hwIo.bgThread))
			if param == 4:
				finished.set()

		for param in range(5):
			hwIo.bgThread.queueAsApc(record, param)
		result = {"finished": finished.wait(WAIT), "calls": calls}
		hwIo.terminate()
		""",
	)
	done.assertClean()
	assert done.value["finished"]
	assert done.value["calls"] == [[param, True, True] for param in range(5)]


def test_threadsQueueingAtOnceGetDistinctKeys(tmp_path: Path):
	done = runWithThread(
		tmp_path,
		"""
		import sys

		def apc(param: int) -> None:
			pass

		# The braille handler queues from the main thread while the I/O thread arms its timer.
		# Switching as often as the interpreter allows makes two registrations overlap.
		perThread = 20_000
		keys = [[], []]
		errors = []
		together = threading.Barrier(2)

		def register(into: list) -> None:
			together.wait()
			try:
				for _ in range(perThread):
					into.append(hwIo.bgThread._registerToCallAsApc(apc))
			except Exception as e:
				errors.append(repr(e))

		workers = [threading.Thread(target=register, args=(into,)) for into in keys]
		sys.setswitchinterval(1e-6)
		try:
			for worker in workers:
				worker.start()
			for worker in workers:
				worker.join()
		finally:
			sys.setswitchinterval(0.005)
		allKeys = keys[0] + keys[1]
		for key in allKeys:
			IoThread._apcStore.pop(key, None)
		result = {"errors": errors[:3], "count": len(allKeys), "distinct": len(set(allKeys))}
		hwIo.terminate()
		""",
	)
	done.assertClean()
	assert done.value == {"errors": [], "count": 40_000, "distinct": 40_000}


def test_functionThatRaisesIsLoggedAndTheThreadCarriesOn(tmp_path: Path):
	done = runWithThread(
		tmp_path,
		"""
		after = threading.Event()

		def broken(param: int) -> None:
			raise ValueError("expected by the test")

		def next_(param: int) -> None:
			after.set()

		hwIo.bgThread.queueAsApc(broken)
		hwIo.bgThread.queueAsApc(next_)
		result = after.wait(WAIT)
		hwIo.terminate()
		""",
	)
	done.assertClean(ignoring={"logErrors"})
	assert done.value is True
	assert len(done.logErrors) == 1
	assert done.logErrors[0].startswith("ERROR: Error in APC function")


def test_timerFiresOnTheThreadAfterItsDueTime(tmp_path: Path):
	done = runWithThread(
		tmp_path,
		"""
		from linuxPlatform.ioThread import WaitableTimer

		timer = WaitableTimer()
		fired = threading.Event()
		seen = {}

		def onTimer(param: int) -> None:
			seen["param"] = param
			seen["elapsed"] = time.monotonic() - armed
			seen["onThread"] = threading.current_thread() is hwIo.bgThread
			fired.set()

		armed = time.monotonic()
		hwIo.bgThread.setWaitableTimer(timer, 150, onTimer, 7)
		result = {"fired": fired.wait(WAIT), **seen}
		hwIo.terminate()
		""",
	)
	done.assertClean()
	assert done.value["fired"]
	assert done.value["param"] == 7
	assert done.value["onThread"]
	assert done.value["elapsed"] >= 0.15


def test_armingATimerAgainReplacesItsPendingCall(tmp_path: Path):
	done = runWithThread(
		tmp_path,
		"""
		from linuxPlatform.ioThread import WaitableTimer

		timer = WaitableTimer()
		calls = []
		fired = threading.Event()

		def onTimer(param: int) -> None:
			calls.append(param)
			fired.set()

		# The braille handler arms its acknowledgement timer again on every write.
		stored = len(IoThread._apcStore)
		for param in range(100):
			hwIo.bgThread.setWaitableTimer(timer, 60_000, onTimer, param)
		armed = len(IoThread._apcStore) - stored
		hwIo.bgThread.setWaitableTimer(timer, 50, onTimer, 100)
		result = {
			"fired": fired.wait(WAIT),
			"calls": calls,
			"armed": armed,
			"timers": len(hwIo.bgThread._timers),
			"storedAfter": len(IoThread._apcStore) - stored,
		}
		hwIo.terminate()
		""",
	)
	# A replaced call left in the store would also be run and logged as missing, failing this.
	done.assertClean()
	assert done.value == {"fired": True, "calls": [100], "armed": 1, "timers": 0, "storedAfter": 0}


def test_cancelledTimerNeverFires(tmp_path: Path):
	done = runWithThread(
		tmp_path,
		"""
		from linuxPlatform.ioThread import WaitableTimer

		timer, later = WaitableTimer(), WaitableTimer()
		calls = []
		laterFired = threading.Event()

		def onTimer(param: int) -> None:
			calls.append(param)

		def onLater(param: int) -> None:
			laterFired.set()

		stored = len(IoThread._apcStore)
		hwIo.bgThread.setWaitableTimer(timer, 1000, onTimer)
		cancelled = timer.cancel()
		storedAfterCancel = len(IoThread._apcStore) - stored
		# Timers fire in due order, so once this one has fired the cancelled one would have too.
		hwIo.bgThread.setWaitableTimer(later, 1200, onLater)
		result = {
			"laterFired": laterFired.wait(WAIT),
			"cancelled": cancelled,
			"calls": calls,
			"cancelUnarmed": timer.cancel(),
			"storedAfterCancel": storedAfterCancel,
		}
		hwIo.terminate()
		""",
	)
	done.assertClean()
	assert done.value == {
		"laterFired": True,
		"cancelled": True,
		"calls": [],
		"cancelUnarmed": True,
		"storedAfterCancel": 0,
	}


def test_idleThreadDoesNotSpin(tmp_path: Path):
	done = runWithThread(
		tmp_path,
		"""
		from linuxPlatform.ioThread import WaitableTimer

		def onTimer(param: int) -> None:
			pass

		# One timer far off, so the thread is waiting with a timeout rather than without one.
		timer = WaitableTimer()
		hwIo.bgThread.setWaitableTimer(timer, 60_000, onTimer)
		cpuBefore = time.process_time()
		time.sleep(1)
		result = time.process_time() - cpuBefore
		hwIo.terminate()
		""",
	)
	done.assertClean()
	assert done.value < 0.05


def test_stopRunsWhatIsQueuedAndDropsPendingTimers(tmp_path: Path):
	done = runWithThread(
		tmp_path,
		"""
		from linuxPlatform.ioThread import WaitableTimer

		calls = []

		def slow(param: int) -> None:
			time.sleep(0.1)
			calls.append(param)

		def onTimer(param: int) -> None:
			calls.append("timer")

		thread = hwIo.bgThread
		timer = WaitableTimer()
		stored = len(IoThread._apcStore)
		thread.setWaitableTimer(timer, 5_000, onTimer)
		thread.queueAsApc(slow, 1)
		thread.queueAsApc(slow, 2)
		hwIo.terminate()
		storedAfterStop = len(IoThread._apcStore) - stored
		errors = {}
		for name, call in (
			("stop", thread.stop),
			("queue", lambda: thread.queueAsApc(slow, 3)),
			("timer", lambda: thread.setWaitableTimer(timer, 10, onTimer)),
		):
			try:
				call()
			except RuntimeError as e:
				errors[name] = str(e)
		result = {
			"calls": calls,
			"alive": thread.is_alive(),
			"bgThread": hwIo.bgThread,
			"errors": errors,
			"threads": [t.name for t in threading.enumerate()],
			"storedAfterStop": storedAfterStop,
		}
		""",
	)
	done.assertClean()
	assert done.value == {
		"calls": [1, 2],
		"alive": False,
		"bgThread": None,
		"errors": dict.fromkeys(("stop", "queue", "timer"), "Thread is not running"),
		"threads": ["MainThread"],
		"storedAfterStop": 0,
	}


def test_devicesAreNeverOpened(tmp_path: Path):
	done = runWithThread(
		tmp_path,
		"""
		from linuxPlatform import NoLinuxImplementation

		def onReceive(data: bytes) -> None:
			pass

		missing = {}
		for name, construct in (
			("serial", lambda: hwIo.Serial("/dev/null", baudrate=9600, onReceive=onReceive)),
			("hid", lambda: hwIo.Hid("/dev/null", onReceive)),
			("bulk", lambda: hwIo.Bulk("/dev/null", 0, 1, onReceive)),
		):
			try:
				construct()
			except NoLinuxImplementation as e:
				missing[name] = e.what
		result = {"missing": missing}
		hwIo.terminate()
		""",
	)
	done.assertClean(ignoring={"noLinuxImplementation"})
	assert [reach for reach in done.reached if reach.startswith("open /dev/")] == []
	assert done.value["missing"]["serial"] == "hwIo.Serial"
	assert set(done.value["missing"]) == {"serial", "hid", "bulk"}
	assert done.noLinuxImplementation == list(done.value["missing"].values())
