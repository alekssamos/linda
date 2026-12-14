"""The harness reports what a child did, including what upstream would have swallowed.

nix develop . -c tests/linux/rig python -m pytest tests/linux/test_harness.py
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import conftest
import harness
import pytest

BOOT_CONFIG = harness.HERE / "fixtures" / "bootConfig" / "nvda.ini"
#: What fixtures/globalPlugins/bootProbe.py says once NVDA has started.
BOOT_SENTENCE = "the boot probe has started"


def problemsBesides(done: harness.ChildResult, *names: str) -> list[str]:
	"""The checks that fail, other than names, by name."""
	return [
		name
		for name in harness.CLEAN_CHECKS
		if name not in names and done.problems(set(harness.CLEAN_CHECKS) - {name})
	]


def test_exceptionIsReported(tmp_path: Path):
	done = harness.runChild(tmp_path, "raise ValueError('expected by the test')", prepare="none")
	assert done.error is not None and "expected by the test" in done.error
	assert problemsBesides(done) == ["error"]


def test_loggedErrorIsReported(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
		from logHandler import log
		log.error("expected by the test")
		log.warning("kept when asked for")
		""",
		recordLevel=30,
	)
	assert done.logErrors == ["ERROR: expected by the test"]
	assert done.logRecords == ["ERROR: expected by the test", "WARNING: kept when asked for"]
	assert problemsBesides(done) == ["logErrors"]


def test_threadExceptionIsReportedOnce(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
		import threading

		def fail():
			raise RuntimeError("expected by the test")

		thread = threading.Thread(target=fail, name="failing")
		thread.start()
		thread.join()
		""",
		prepare="none",
	)
	assert len(done.threadExceptions) == 1
	assert "in thread failing" in done.threadExceptions[0]
	assert "RuntimeError: expected by the test" in done.threadExceptions[0]
	assert problemsBesides(done) == ["threadExceptions"]


def test_exitStatusIsChecked(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
		import atexit
		import os

		atexit.register(os._exit, 3)
		""",
		prepare="none",
	)
	assert done.error is None
	assert done.returnCode == 3
	assert problemsBesides(done) == ["returnCode"]


def test_writeUnderSourceIsReportedEvenWhenSwallowed(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		f"""
		import os

		SOURCE = {str(harness.SOURCE)!r}
		try:
			open(os.path.join(SOURCE, "linuxPlatform", "harnessTest.tmp"), "w")
		except PermissionError as e:
			result = str(e)
		""",
		prepare="none",
	)
	assert "nothing may write under source/ or tests/unit" in done.value
	assert len(done.writes) == 1
	assert problemsBesides(done) == ["writes"]


def test_standardErrorIsChecked(tmp_path: Path):
	allowed = (
		"Exception ignored in: <function AutoSettings.__del__ at 0x7fffe85965c0>\n"
		"Traceback (most recent call last):\n"
		'  File "/x/source/autoSettingsUtils/autoSettings.py", line 43, in __del__\n'
		'  File "/x/source/autoSettingsUtils/autoSettings.py", line 52, in _unregisterConfigSaveAction\n'
		"AttributeError: 'NoneType' object has no attribute 'unregister'\n"
		"(linda.py:12): Gtk-WARNING **: 12:00:00.000: Could not load a pixbuf from "
		"/org/gtk/libgtk/theme/Adwaita/assets/check-symbolic.svg.\n"
		"This may indicate that pixbuf loaders or the mime database could not be found.\n"
	)
	assert harness.unexpectedStandardError(allowed * 2) == ""
	done = harness.runChild(
		tmp_path,
		f"import sys\nsys.stderr.write({allowed!r})\nsys.stderr.write('written by the test\\n')\n",
		prepare="none",
	)
	assert harness.unexpectedStandardError(done.stderr) == "written by the test\n"
	assert problemsBesides(done) == ["stderr"]


@pytest.mark.parametrize("sign", ["variable", "firstProcess", "runtimeDirectory"])
def test_eachSignOfBeingOutsideTheRigRefuses(monkeypatch, tmp_path: Path, sign: str):
	assert harness.whyNotInRig() is None
	if sign == "variable":
		monkeypatch.delenv(harness.RIG_VARIABLE)
	elif sign == "firstProcess":
		fake = tmp_path / "comm"
		fake.write_text("systemd\n", encoding="ascii")
		monkeypatch.setattr(harness, "FIRST_PROCESS_NAME", fake)
	else:
		monkeypatch.setattr(harness, "LIVE_RUNTIME_DIRECTORY", tmp_path)
	why = harness.whyNotInRig()
	assert why is not None
	with pytest.raises(SystemExit, match="refusing to run outside the rig"):
		harness.requireRig()
	with pytest.raises(pytest.exit.Exception, match="refusing to run outside the rig") as stopped:
		conftest.pytest_sessionstart(None)
	assert stopped.value.returncode == pytest.ExitCode.USAGE_ERROR


def test_childRefusesOutsideTheRig(tmp_path: Path):
	done = harness.runChild(tmp_path, "result = 'ran'", prepare="none", env={harness.RIG_VARIABLE: None})
	assert done.value is None
	assert "ended without reporting a result: exit status 1" in done.error
	assert "refusing to run outside the rig" in done.stderr


def test_testRunRefusesOutsideTheRig():
	env = {name: value for name, value in os.environ.items() if name != harness.RIG_VARIABLE}
	done = subprocess.run(
		[sys.executable, "-m", "pytest", "-p", "no:cacheprovider", str(Path(__file__))],
		capture_output=True,
		text=True,
		env=env,
		cwd=harness.ROOT,
		timeout=120,
		check=False,
	)
	assert done.returncode == pytest.ExitCode.USAGE_ERROR, done.stdout + done.stderr
	assert "refusing to run outside the rig" in done.stdout + done.stderr
	assert " passed" not in done.stdout


def startBootProbe(launches, tmp_path: Path, name: str, probe: str) -> harness.Launch:
	configDir = tmp_path / f"{name}Config"
	configDir.mkdir()
	shutil.copy(BOOT_CONFIG, configDir / "nvda.ini")
	launch = launches(
		name,
		"-c",
		str(configDir),
		"-f",
		str(tmp_path / "launches" / name / "nvda.log"),
		"--debug-logging",
		env={"LINDA_BOOT_PROBE": probe},
	)
	return launch


def test_launcherRunsCheckedAndIsHeard(launches, tmp_path: Path):
	nvda = startBootProbe(launches, tmp_path, "exit", "exit")
	assert nvda.waitForSpeech(BOOT_SENTENCE, timeout=60) > 0
	assert nvda.waitForExit(timeout=20) == 0, nvda.describe()
	nvda.assertClean(logNames=("nvda.log",))
	assert BOOT_SENTENCE in nvda.spokenTexts()
	assert [event["kind"] for event in nvda.result().events if event["kind"] == "start"] == ["start"]


def test_markerCheckFindsWhatWasTyped() -> None:
	texts = {"nvda.log": "DEBUG - typed\nk\nq\nz\nm\nx\nj\nw\nv\n", "keyd": "nothing here"}
	assert harness.textsHoldingMarker("KQZMXJWV", texts) == ["nvda.log"]
	assert harness.textsHoldingMarker("kqzmxjwv", {"a": "x KQZMXJWV y"}) == ["a"]
	harness.assertMarkerAbsent("kqzmxjwv", {"keyd": "nothing here"})
	with pytest.raises(AssertionError, match="written in nvda.log$"):
		harness.assertMarkerAbsent("kqzmxjwv", texts)
	with pytest.raises(ValueError):
		harness.textsHoldingMarker("short", texts)
	with pytest.raises(ValueError):
		harness.textsHoldingMarker("kqzmmxjwv", texts)


@pytest.mark.parametrize(
	"line",
	[
		# NVDA's own line for each gesture, under the record header whose thread number ends in a digit.
		"IO - inputCore.InputManager.executeGesture (12:00:00.000) - MainThread (1):\nInput: kb(desktop):{}",
		"DEBUG - key pressed {}",
		"key 107 {}",
		"key down {0}\nkey up {0}",
		"Input: kb(desktop):shift+{}",
	],
)
def test_markerCheckFindsAKeyPerLine(line: str) -> None:
	marker = "kqzmxjwv"
	log = (
		"INFO - started\n" + "".join(line.format(character) + "\n" for character in marker) + "INFO - done\n"
	)
	assert harness.textsHoldingMarker(marker, {"nvda.log": log, "keyd": "key 30 a\nkey 48 b\n"}) == [
		"nvda.log"
	]
