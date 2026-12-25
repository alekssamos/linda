"""NVDA's log, the watchdog and crash dumps work on Linux without sound, recursion or Windows calls.

nix develop . -c tests/linux/rig python3 -m pytest -p no:cacheprovider tests/linux/test_logging.py
"""

import re
import stat
from pathlib import Path

import harness


def test_gestureDetailsStayOutOfInputHelpAndScriptErrors(tmp_path: Path):
	code = """
from types import SimpleNamespace
from unittest.mock import patch

import eventHandler  # noqa: F401
import api
import inputCore
import scriptHandler
from logHandler import log

manager = object.__new__(inputCore.InputManager)
manager._captureFunc = lambda gesture: False
manager.lastModifierWasInSayAll = False
gesture = SimpleNamespace(
	identifiers=("kb(desktop):privateMarker",),
	displayName="privateMarker",
	inputHelpCharacter=None,
	script=None,
	isModifier=False,
	wasInSayAll=False,
	shouldPreventSystemIdle=False,
	speechEffectWhenExecuted=None,
	SPEECHEFFECT_CANCEL=1,
	SPEECHEFFECT_PAUSE=2,
	SPEECHEFFECT_RESUME=3,
)
api.getFocusObject = lambda: SimpleNamespace(sleepMode=False, SLEEP_FULL=2)
inputCore.sayAll.SayAllHandler = SimpleNamespace(isRunning=lambda: False)

def broken(gesture):
	raise RuntimeError("script failed")

with (
	patch.object(log, "isEnabledFor", return_value=True),
	patch.object(log, "io") as io,
	patch.object(log, "info") as info,
	patch.object(log, "exception") as error,
):
	manager.executeGesture(gesture)
	manager._handleInputHelp(gesture, onlyLog=True)
	scriptHandler.executeScript(broken, gesture)
	error.assert_called_once()
	result = ["privateMarker" in str(method.call_args_list) for method in (io, info, error)]
"""
	done = harness.runChild(tmp_path, code, prepare="config", timeout=60)
	done.assertClean()
	assert done.value == [False, False, False]


def startLog(logFileName: Path | None, debugLogging: bool = True) -> str:
	"""Code that starts NVDA's log the way nvda.pyw does, with -f when logFileName is given."""
	return f"""
		import globalVars
		import logHandler
		from logHandler import log

		globalVars.appArgs.logFileName = {None if logFileName is None else str(logFileName)!r}
		globalVars.appArgs.debugLogging = {debugLogging!r}
		logHandler.initialize()

		def logText():
			logHandler.logHandler.flush()
			with open(globalVars.appArgs.logFileName, encoding="utf-8") as f:
				return f.read()

		# An event set once a record whose message begins with start has been logged.
		def whenLogged(start):
			import logging
			import threading

			logged = threading.Event()

			class Watcher(logging.Handler):
				def emit(self, record):
					if record.getMessage().startswith(start):
						logged.set()

			log.addHandler(Watcher())
			return logged
	"""


TIME = r"\d\d:\d\d:\d\d\.\d\d\d"


def test_failingHandlerDoesNotRecurse(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		startLog(tmp_path / "nvda.log")
		+ """
		def brokenFormatTime(self, record, datefmt=None):
			raise ValueError("formatting broken by the test")

		logHandler.Formatter.formatTime = brokenFormatTime
		log.info("cannot be written")
		# Standard output is redirected into the same failing log.
		print("printed while the log is broken")
		result = "returned"
		""",
	)
	done.assertClean(ignoring={"stderr"})
	assert done.value == "returned"
	assert done.stderr.count("--- Logging error") == 2, done.stderr
	assert "ValueError: formatting broken by the test" in done.stderr
	assert "RecursionError" not in done.stderr


def test_errorSoundCannotRecurseOrBlock(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		startLog(tmp_path / "nvda.log")
		+ """
		import threading
		import config
		from linuxPlatform import logSupport

		config.conf["featureFlag"]["playErrorSound"] = 1
		calls = []
		entered = threading.Event()
		release = threading.Event()
		playerFailureLogged = whenLogged("Error running handler")

		def stuckFailingPlayer():
			calls.append(threading.current_thread().name)
			entered.set()
			# Released only by the thread that logs, so this is False if that thread waited for it.
			calls.append(release.wait(60))
			raise RuntimeError("player failed, as the test asks")

		logHandler.getOnErrorSoundRequested().register(stuckFailingPlayer)
		log.error("first error")
		entered.wait(60)
		log.error("second error")
		# Read while the player is still stuck, so the sound's thread cannot have taken a request.
		askedAgain = logSupport._errorSound._pending.is_set()
		release.set()
		playerFailureLogged.wait(60)
		result = {"calls": calls, "askedAgain": askedAgain}
		""",
	)
	done.assertClean(ignoring={"logErrors"})
	# The second error arrived while the sound was being requested and asks for nothing, and the
	# thread that logged it went on while the player was stuck. The player's own failure is logged
	# on the sound's thread, so nothing follows it either.
	assert done.value == {"calls": ["logHandler.errorSound", True], "askedAgain": False}
	assert done.logErrors[:2] == ["ERROR: first error", "ERROR: second error"]
	assert len(done.logErrors) == 3
	assert done.logErrors[2].startswith("ERROR: Error running handler")


def test_errorSoundStopsWhenItsPlaybackLogsErrors(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		startLog(tmp_path / "nvda.log")
		+ """
		import threading
		import time
		import config
		from linuxPlatform import logSupport

		config.conf["featureFlag"]["playErrorSound"] = 1
		# Far longer than a loaded machine takes to fail a playback, so every failure follows its sound.
		logSupport.ERROR_SOUND_FOLLOW_WINDOW = 30
		logSupport.ERROR_SOUND_QUIET_PERIOD = 0.5
		plays = []
		failing = True
		stopped = whenLogged("Errors followed the error sound")
		fourthPlay = threading.Event()

		def playerWhosePlaybackFails():
			plays.append(time.perf_counter())
			if len(plays) == 4:
				fourthPlay.set()

			def playback():
				if not failing:
					return
				# Feeding takes a moment, so the error comes after the sound was requested.
				time.sleep(0.05)
				try:
					raise RuntimeError("feed failed, as the test asks")
				except RuntimeError:
					log.exception("Error playing wave file")

			# As nvwave's playWaveFile does: the error comes from a thread of the player's own.
			threading.Thread(target=playback, daemon=True).start()

		logHandler.getOnErrorSoundRequested().register(playerWhosePlaybackFails)
		log.error("one error")
		stopped.wait(60)
		loopPlays = len(plays)
		failing = False
		# A sleep is never shorter than asked, so errors have been quiet for the quiet period.
		time.sleep(logSupport.ERROR_SOUND_QUIET_PERIOD + 0.1)
		log.error("an error while errors are quiet")
		fourthPlay.wait(60)
		result = {"loopPlays": loopPlays, "plays": len(plays), "log": logText()}
		""",
	)
	done.assertClean(ignoring={"logErrors"})
	# Each failing playback asks for the sound again; the third that follows its sound stops it.
	assert done.value["loopPlays"] == 3, done.value
	assert done.logErrors.count("ERROR: Error playing wave file") == 3, done.logErrors
	text = done.value["log"]
	assert len(re.findall(r"^WARNING - .*\nErrors followed the error sound 3 times", text, re.MULTILINE)) == 1
	# Once errors have been quiet for the quiet period, the sound comes back.
	assert done.value["plays"] == 4, done.value


def test_errorSoundRequestsStopBeforeTheExitSound(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		startLog(tmp_path / "nvda.log")
		+ """
		import threading
		import time
		import config
		from linuxPlatform import logSupport

		config.conf["featureFlag"]["playErrorSound"] = 1
		plays = []
		inPlayer = threading.Event()

		def playerThatTakesAMoment():
			inPlayer.set()
			plays.append("error sound starting")
			# Long enough that, without the wait, the exit sound would start in the middle.
			time.sleep(0.3)
			plays.append("error sound started")

		logHandler.getOnErrorSoundRequested().register(playerThatTakesAMoment)
		# Logged in the last steps of shutdown, as when a module fails to terminate.
		log.error("late error")
		inPlayer.wait(60)
		logSupport.stopErrorSoundRequests(timeout=60)
		plays.append("exit sound")
		log.error("logged after the requests stopped")
		result = {
			"plays": plays,
			"threads": [thread.name for thread in threading.enumerate()],
		}
		""",
	)
	done.assertClean(ignoring={"logErrors"})
	assert done.logErrors == ["ERROR: late error", "ERROR: logged after the requests stopped"]
	assert done.value["plays"] == ["error sound starting", "error sound started", "exit sound"]
	assert "logHandler.errorSound" not in done.value["threads"]


def test_defaultLogPathHonoursXdgStateHome(tmp_path: Path):
	code = (
		startLog(None)
		+ """
		log.info("in the default place")
		result = globalVars.appArgs.logFileName
		"""
	)
	state = tmp_path / "state"
	done = harness.runChild(tmp_path, code, env={"XDG_STATE_HOME": str(state)})
	done.assertClean()
	logDir = state / "linda"
	assert done.value == str(logDir / "nvda.log")
	assert "in the default place" in (logDir / "nvda.log").read_text(encoding="utf-8")
	assert (logDir / "nvda_crash.log").exists()
	assert stat.S_IMODE(logDir.stat().st_mode) == 0o700
	# A relative value is invalid under the base directory specification, so HOME's default is taken.
	home = tmp_path / "home"
	home.mkdir()
	fallback = harness.runChild(tmp_path, code, env={"XDG_STATE_HOME": "relative/state", "HOME": str(home)})
	fallback.assertClean()
	logFile = home / ".local" / "state" / "linda" / "nvda.log"
	assert fallback.value == str(logFile)
	assert "in the default place" in logFile.read_text(encoding="utf-8")


def test_logFilesAreTheUsersAlone(tmp_path: Path):
	state = tmp_path / "state"
	# Left open by something else, or by an earlier build.
	(state / "linda").mkdir(parents=True, mode=0o755)
	(state / "linda").chmod(0o755)
	chosen = tmp_path / "chosen"
	chosen.mkdir()
	(chosen / "shared.log").write_text("")
	(chosen / "shared.log").chmod(0o644)
	done = harness.runChild(
		tmp_path,
		startLog(None)
		+ f"""
		import logging
		import os

		log.info("in the default place")
		logHandler.logHandler.close()
		log.root.removeHandler(logHandler.logHandler)
		globalVars.appArgs.logFileName = {str(chosen / "my.log")!r}
		logHandler.initialize()
		shared = logHandler.FileHandler({str(chosen / "shared.log")!r}, mode="w", encoding="utf-8")
		shared.close()
		result = "returned"
		""",
		env={"XDG_STATE_HOME": str(state)},
	)
	done.assertClean()

	def mode(path: Path) -> int:
		return stat.S_IMODE(path.stat().st_mode)

	assert mode(state / "linda") == 0o700
	assert mode(state / "linda" / "nvda.log") == 0o600
	assert mode(state / "linda" / "nvda_crash.log") == 0o600
	assert mode(chosen / "my.log") == 0o600
	assert mode(chosen / "nvda_crash.log") == 0o600
	# A file that exists keeps the mode it was given.
	assert mode(chosen / "shared.log") == 0o644


def test_missingOrEmptyLogKeepsTheLastUsefulRun(tmp_path: Path):
	log = tmp_path / "nvda.log"
	backup = tmp_path / "nvda-old.log"
	backup.write_text("last useful run\n")
	for empty in (False, True):
		if empty:
			log.write_text("")
		done = harness.runChild(tmp_path, startLog(log))
		done.assertClean()
		assert log.is_file()
		assert backup.read_text() == "last useful run\n"


def test_failedRotationAppendsToThePreviousLog(tmp_path: Path):
	log = tmp_path / "nvda.log"
	log.write_text("last useful run\n")
	(tmp_path / "nvda-old.log").mkdir()
	done = harness.runChild(
		tmp_path,
		startLog(log)
		+ """
		log.info("new session")
		result = logText()
		""",
	)
	done.assertClean()
	assert done.value.startswith("last useful run\n")
	assert "new session" in done.value


def test_logFileOptionAndRedirection(tmp_path: Path):
	logDir = tmp_path / "chosen"
	logDir.mkdir()
	(logDir / "my.log").write_text("the previous run\n", encoding="utf-8")
	done = harness.runChild(
		tmp_path,
		f"""
		import argsParsing
		import globalVars
		import logHandler

		options, _ = argsParsing.getParser().parse_known_args(["-f", {str(logDir / "my.log")!r}])
		globalVars.appArgs.logFileName = options.logFileName
		logHandler.initialize()

		def logText():
			logHandler.logHandler.flush()
			with open(globalVars.appArgs.logFileName, encoding="utf-8") as f:
				return f.read()
		"""
		+ """
		import sys

		print("printed by the test")
		sys.stderr.write("written to standard error by the test\\n")
		result = logText()
		""",
	)
	done.assertClean(ignoring={"logErrors"})
	assert done.logErrors == ["ERROR: written to standard error by the test"]
	text = done.value
	assert re.search(
		rf"^WARNING - stdout \({TIME}\) - MainThread \(\d+\):\nprinted by the test$", text, re.MULTILINE
	)
	assert re.search(
		rf"^ERROR - stderr \({TIME}\) - MainThread \(\d+\):\nwritten to standard error by the test$",
		text,
		re.MULTILINE,
	)
	assert (logDir / "nvda-old.log").read_text(encoding="utf-8") == "the previous run\n"
	assert "printed by the test" not in done.stdout


def test_crashDumpBesideLog(tmp_path: Path):
	logDir = tmp_path / "logs"
	logDir.mkdir()
	done = harness.runChild(
		tmp_path,
		startLog(logDir / "nvda.log")
		+ """
		import ctypes
		import faulthandler
		import os
		from linuxPlatform import logSupport

		PR_SET_DUMPABLE = 4

		def crashHere():
			faulthandler._sigsegv()

		pid = os.fork()
		if pid == 0:
			# Not dumpable, so the kernel writes no core file and starts no core handler.
			ctypes.CDLL(None).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0)
			crashHere()
			os._exit(3)
		_, status = os.waitpid(pid, 0)
		crashed = os.WIFSIGNALED(status) and os.WTERMSIG(status) == 11
		with open(os.path.join(os.path.dirname(globalVars.appArgs.logFileName), "nvda_crash.log")) as f:
			dump = f.read()
		logSupport.enableCrashDump(globalVars.appArgs.logFileName)
		with open(os.path.join(os.path.dirname(globalVars.appArgs.logFileName), "nvda_crash-old.log")) as f:
			oldAfterNextStart = f.read()
		# A start after that, with no crash in between, must not replace the old dump with an empty one.
		logSupport.enableCrashDump(globalVars.appArgs.logFileName)
		result = {
			"crashed": crashed,
			"dump": dump,
			"oldAfterNextStart": oldAfterNextStart,
			"enabled": faulthandler.is_enabled(),
			"dumpFileOpen": not logSupport._crashDumpFile.closed,
		}
		""",
	)
	done.assertClean()
	assert done.value["crashed"]
	dump = done.value["dump"]
	assert dump.startswith("Fatal Python error: Segmentation fault"), dump
	assert re.search(
		r"Current thread 0x[0-9a-f]+ .*\n(  File .*\n)*  File .*, line \d+ in crashHere\n", dump
	), dump
	assert done.value["enabled"]
	assert done.value["dumpFileOpen"]
	# The next start keeps the dump as the old one and starts an empty file, and so does every start
	# after it until the next crash.
	assert done.value["oldAfterNextStart"] == dump
	assert (logDir / "nvda_crash-old.log").read_text() == dump
	assert (logDir / "nvda_crash.log").read_text() == ""


WATCHDOG_FAST = """
		import time
		import watchdog

		watchdog.MIN_CORE_ALIVE_TIMEOUT = 0.05
		watchdog.NORMAL_CORE_ALIVE_TIMEOUT = 0.2
		watchdog.FROZEN_WARNING_TIMEOUT = 0.3
		watchdog.RECOVER_ATTEMPT_INTERVAL = 0.01

		def waitFor(condition, bound=60):
			deadline = time.monotonic() + bound
			while not condition() and time.monotonic() < deadline:
				time.sleep(0.01)
			return condition()
"""


def test_watchdogSamplesOnlyTheMainThreadOncePerStall(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		startLog(tmp_path / "nvda.log")
		+ """
		import time
		import watchdog

		sampled = whenLogged("Main thread sample after ")
		recovered = whenLogged("Recovered from potential freeze")

		def stalledCall(privateValue):
			watchdog.alive()
			seen = sampled.wait(3)  # privateSourceMarker
			# Stay stuck over another watchdog check, without reaching recovery.
			if seen:
				time.sleep(0.6)
			watchdog.asleep()
			return seen and recovered.wait(3)

		watchdog.initialize()
		try:
			first = stalledCall("privateValueMarker")
			sampled.clear()
			recovered.clear()
			second = stalledCall("privateValueMarker")
		finally:
			watchdog.terminate()
		result = [first, second, logText()]
		""",
	)
	done.assertClean()
	first, second, text = done.value
	assert first and second
	times = re.findall(r"Main thread sample after ([\d.]+) seconds", text)
	assert len(times) == 2 and all(float(t) >= 1 for t in times)
	assert len(re.findall(r"__harness__\.stalledCall:\d+", text)) == 2
	assert "privateSourceMarker" not in text
	assert "privateValueMarker" not in text
	assert "code.py" not in text
	assert "watchdog._watcher:" not in text
	assert "Starting freeze recovery" not in text


def test_watchdogSamplingRequiresDebugAndToleratesDeniedFrameAccess(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		startLog(tmp_path / "nvda.log")
		+ """
		from unittest.mock import patch
		import watchdog

		# Step the watcher's clock through the entire wait without starting a recovery.
		now = 0.0
		def advance(delay):
			global now
			now += delay

		watchdog.isRunning = True
		watchdog._timer = lambda: now
		watchdog._terminating.wait = advance
		with patch("sys._current_frames", side_effect=RuntimeError("privateErrorMarker")) as frames:
			for level in (log.INFO, log.DEBUG):
				log.setLevel(level)
				watchdog.alive()
				# The watcher enters this wait only after the first missed heartbeat.
				advance(0.75)
				watchdog._waitUntilNormalCoreAliveTimeout(watchdog._lastAlive)
				if level == log.INFO:
					frames.assert_not_called()
			frames.assert_called_once()
		result = logText()
		""",
	)
	done.assertClean()
	assert "Main thread sample after 1.000 seconds" in done.value
	assert "Stack unavailable" in done.value
	assert "privateErrorMarker" not in done.value


def test_watchdogLogsStackOfFrozenCore(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		startLog(tmp_path / "nvda.log")
		+ WATCHDOG_FAST
		+ """
		import select
		import threading

		import exceptions

		frozenReported = whenLogged("Core frozen in stack!")
		watchdog.initialize()
		fd = watchdog.cancelCallFd()

		def readable():
			return bool(select.select([fd], [], [], 0)[0])

		before = {"cancelling": watchdog.isCancellingCalls(), "readable": readable()}

		def tryCall():
			try:
				return watchdog.cancellableExecute(lambda: "ran")
			except exceptions.CallCancelled:
				return "refused"

		def coreStuckInTest():
			watchdog.alive()
			# Frozen until recovery is cancelling calls and the core has been reported stuck.
			waitFor(watchdog.isCancellingCalls)
			frozenReported.wait(60)
			fromWorker = []
			worker = threading.Thread(target=lambda: fromWorker.append(tryCall()))
			worker.start()
			worker.join(60)
			return {
				"recovering": watchdog.isAttemptingRecovery,
				"mainThread": tryCall(),
				"otherThread": fromWorker,
				"cancelling": watchdog.isCancellingCalls(),
				"readable": readable(),
			}

		during = coreStuckInTest()
		watchdog.asleep()
		waitFor(lambda: not watchdog.isAttemptingRecovery)
		after = {
			"recovering": watchdog.isAttemptingRecovery,
			"cancelling": watchdog.isCancellingCalls(),
			"readable": readable(),
		}

		def coreStuckAgainInTest():
			watchdog.alive()
			return waitFor(watchdog.isCancellingCalls)

		# Frozen again, and the screen reader stops before the core recovers.
		frozenAgain = coreStuckAgainInTest()
		watchdog.terminate()
		terminated = {"cancelling": watchdog.isCancellingCalls(), "readable": readable()}
		result = {
			"before": before,
			"during": during,
			"after": after,
			"frozenAgain": frozenAgain,
			"terminated": terminated,
			"sameFd": watchdog.cancelCallFd() == fd,
			"log": logText(),
		}
		""",
	)
	# The freeze is what this test makes.
	done.assertClean(ignoring={"logErrors", "freeze"})
	assert done.freezes, "the watchdog did not start recovering"
	assert done.logErrors, "no frozen core was reported"
	assert all(record.startswith("ERROR: Core frozen in stack!") for record in done.logErrors), done.logErrors
	assert done.value["before"] == {"cancelling": False, "readable": False}
	# Only the frozen main thread gives up; a call on any other thread is not what froze the core.
	assert done.value["during"] == {
		"recovering": True,
		"mainThread": "refused",
		"otherThread": ["ran"],
		"cancelling": True,
		"readable": True,
	}
	assert done.value["after"] == {"recovering": False, "cancelling": False, "readable": False}
	assert done.value["frozenAgain"] is True
	assert done.value["terminated"] == {"cancelling": False, "readable": False}
	assert done.value["sameFd"] is True
	text = done.value["log"]
	assert "Starting freeze recovery after" in text
	assert "Recovered from freeze after" in text
	listings = re.findall(
		r"^INFO - watchdog\.waitForFreezeRecovery .*\nListing stacks for Python threads:\n(.*?)(?=^\w+ - )",
		text,
		re.MULTILINE | re.DOTALL,
	)
	assert listings, text
	mainStacks = [
		stack
		for listing in listings
		for stack in listing.split("Python stack for thread ")
		if "(MainThread):" in stack
	]
	assert mainStacks and all(
		"in coreStuckInTest" in stack or "in coreStuckAgainInTest" in stack for stack in mainStacks
	), listings


def test_watchdogQuietWhileCoreRuns(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		startLog(tmp_path / "nvda.log")
		+ """
		import threading
		import time
		import watchdog

		# Shorter than upstream's, so that the idle waits below outlast them, and still far longer
		# than a busy machine stretches the core's few milliseconds of work.
		watchdog.MIN_CORE_ALIVE_TIMEOUT = 0.25
		watchdog.NORMAL_CORE_ALIVE_TIMEOUT = 1.0
		watchdog.FROZEN_WARNING_TIMEOUT = 1.5
		outlastingEveryTimeout = 1.7

		# The core pump calls these whether or not the watchdog was started.
		watchdog.alive()
		watchdog.asleep()
		watchdog.initialize()
		deadline = time.perf_counter() + 1
		while time.perf_counter() < deadline:
			watchdog.alive()
			time.sleep(0.002)
			watchdog.asleep()
			time.sleep(0.005)
		# An idle core is not a frozen one.
		time.sleep(outlastingEveryTimeout)
		with watchdog.Suspender():
			time.sleep(outlastingEveryTimeout)
		value = watchdog.cancellableExecute(lambda a, b=0: a + b, 1, b=2)
		recovering = watchdog.WatchdogObserver().isAttemptingRecovery
		count = 100000
		# CPU time, which a loaded machine stretches far less than it does the clock.
		started = time.thread_time()
		for _ in range(count):
			watchdog.alive()
			watchdog.asleep()
		perPump = (time.thread_time() - started) / count
		watchdog.terminate()
		result = {
			"value": value,
			"recovering": recovering,
			"asleep": watchdog.isCoreAsleep(),
			"perPump": perPump,
			"watcherLeft": any(t.name == "watchdog" for t in threading.enumerate()),
			"log": logText(),
		}
		""",
	)
	done.assertClean()
	assert done.value["value"] == 3
	assert done.value["recovering"] is False
	assert done.value["asleep"] is True
	assert not done.value["watcherLeft"]
	assert "Starting freeze recovery" not in done.value["log"]
	assert "Main thread sample" not in done.value["log"]
	# alive() and asleep() run around every queued function; a pair costs about a microsecond.
	assert done.value["perPump"] < 20e-6, done.value["perPump"]
