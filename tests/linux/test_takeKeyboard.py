"""linda --take-keyboard: the running copy asked from outside to take the keyboard back, through the
control socket beside its lock, and what the caller says when it cannot be asked or does not answer.

Run under the rig, which gives every launch its display and its runtime directory:

	nix develop . -c tests/linux/rig python3 -m pytest tests/linux/test_takeKeyboard.py
"""

import importlib.util
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import harness
import pytest

HERE = Path(__file__).resolve().parent
CONFIG_FIXTURE = HERE / "fixtures" / "bootConfig" / "nvda.ini"
#: What fixtures/globalPlugins/bootProbe.py says once NVDA has started.
SENTENCE = "the boot probe has started"
STARTUP_BOUND = 60.0
SHUTDOWN_BOUND = 20.0
#: The rig's X display; the lock of any other would be a live session's.
RIG_DISPLAY = ":99"
#: Seconds within which a caller must have given up on a copy that does not answer.
GIVE_UP_BOUND = 3.0
#: The socket in the rig's runtime directory that makes a launch take its session for Wayland.
WAYLAND_NAME = "wayland-take"

singleInstance = harness.singleInstance()


def _loadControlSocket():
	spec = importlib.util.spec_from_file_location(
		"controlSocket", harness.SOURCE / "linuxPlatform" / "controlSocket.py"
	)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


controlSocket = _loadControlSocket()

pytestmark = pytest.mark.rigSession("x11")


def _rigLockPath(display: str = RIG_DISPLAY) -> str:
	why = harness.whyNotInRig()
	assert why is None, f"refusing to touch a display's lock outside the rig: {why}"
	assert os.environ.get("DISPLAY") == RIG_DISPLAY, f"DISPLAY is {os.environ.get('DISPLAY')!r}"
	path = singleInstance.lockFilePath(singleInstance.APP_NAME, display)
	runtime = os.environ["XDG_RUNTIME_DIR"]
	assert path.startswith(runtime + os.sep) and not runtime.startswith("/run/"), path
	return path


@pytest.fixture
def wayland() -> Iterator[dict[str, str]]:
	"""The variables that make a launch take its session for Wayland while GTK stays on the rig's X
	display, through a socket that is enough for that. Nothing listens on it."""
	_rigLockPath()
	path = Path(os.environ["XDG_RUNTIME_DIR"]) / WAYLAND_NAME
	with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as compositor:
		compositor.bind(str(path))
		try:
			yield {"WAYLAND_DISPLAY": WAYLAND_NAME, "GDK_BACKEND": "x11"}
		finally:
			path.unlink()


def _startCopy(launches, tmp_path: Path, name: str, env: dict[str, str | None]) -> harness.Launch:
	"""A copy that runs until it is signalled, once it has spoken."""
	_rigLockPath()
	directory = tmp_path / "launches" / name
	configDir = directory / "config"
	configDir.mkdir(parents=True)
	text = CONFIG_FIXTURE.read_text(encoding="utf-8")
	text = text.replace("[general]\n", "[general]\n\tshowWelcomeDialogAtStartup = False\n", 1)
	(configDir / "nvda.ini").write_text(text, encoding="utf-8")
	nvda = launches(
		name,
		"-c",
		str(configDir),
		"-f",
		str(directory / "nvda.log"),
		"--debug-logging",
		env={"LINDA_BOOT_PROBE": "wait", **env},
	)
	nvda.waitForSpeech(SENTENCE, STARTUP_BOUND)
	return nvda


def _takeKeyboard(*arguments: str, env: dict[str, str | None] | None = None) -> tuple[int, str, str, float]:
	"""Run linda --take-keyboard as a user would: exit status, standard output and error, and seconds.

	:param env: Changes to the rig's environment, where None unsets a variable.
	"""
	_rigLockPath()
	merged = {**os.environ, **(env or {})}
	started = time.monotonic()
	done = subprocess.run(
		[sys.executable, "-I", "-B", str(harness.LAUNCHER), "--take-keyboard", *arguments],
		capture_output=True,
		check=False,
		text=True,
		timeout=60,
		stdin=subprocess.DEVNULL,
		env={name: value for name, value in merged.items() if value is not None},
	)
	return done.returncode, done.stdout, done.stderr, time.monotonic() - started


def _quit(nvda: harness.Launch) -> None:
	nvda.process.send_signal(signal.SIGTERM)
	assert nvda.waitForExit(SHUTDOWN_BOUND) == 0, nvda.describe()
	nvda.assertClean(logNames=("nvda.log",))


def test_runningCopyIsAskedAndAnswers(launches, tmp_path: Path, wayland: dict[str, str]):
	nvda = _startCopy(launches, tmp_path, "running", wayland)
	socketPath = controlSocket.socketPath(_rigLockPath(WAYLAND_NAME))
	assert Path(socketPath).is_socket()
	# Beside the lock of its X display too, which a program given only DISPLAY asks.
	assert Path(controlSocket.socketPath(_rigLockPath())).is_socket()
	# Something that is not the request is turned away without an answer, and nothing is done.
	with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stranger:
		stranger.settimeout(SHUTDOWN_BOUND)
		stranger.connect(socketPath)
		stranger.sendall(b"junk\n")
		assert stranger.recv(64) == b""
	status, stdout, stderr, seconds = _takeKeyboard(env=wayland)
	assert (status, stdout, stderr) == (0, controlSocket._SAID[controlSocket.ANSWERED] + "\n", "")
	log = nvda.text("nvda.log")
	assert log.count("through the control socket, to take the keyboard back") == 1, nvda.describe()
	assert nvda.process.poll() is None
	print(f"asked and answered in {seconds:.2f} s")
	_quit(nvda)
	# Gone with the copy, so that the next caller hears that nothing runs.
	assert not Path(socketPath).exists()
	status, stdout, _stderr, _seconds = _takeKeyboard(env=wayland)
	assert (status, stdout) == (1, controlSocket._SAID[controlSocket.NOT_RUNNING] + "\n")


def test_requestsQueuedWhileStoppedAreActedOnOnce(launches, tmp_path: Path, wayland: dict[str, str]):
	nvda = _startCopy(launches, tmp_path, "queued", wayland)
	spokenBefore = len(nvda.spokenTexts())
	os.kill(nvda.process.pid, signal.SIGSTOP)
	# More tries than the socket's queue holds, so the last ones find it full, each given up on, as a user
	# tries again while nothing answers. Given only the Wayland socket, so that no other socket with room
	# in its queue hides that.
	outcomes = []
	try:
		for _try in range(controlSocket._BACKLOG + 2):
			outcomes.append(_takeKeyboard(env={**wayland, "DISPLAY": None}))
	finally:
		os.kill(nvda.process.pid, signal.SIGCONT)
	for status, stdout, stderr, seconds in outcomes:
		assert (status, stdout, stderr) == (1, controlSocket._SAID[controlSocket.NO_ANSWER] + "\n", ""), (
			outcomes
		)
		assert seconds < GIVE_UP_BOUND, f"gave up after {seconds:.2f} s"
	print(f"gave up after {', '.join(f'{seconds:.2f}' for *_rest, seconds in outcomes)} s")
	# The requests it took while stopped, as many as its queue holds, are acted on once it runs again, to
	# nobody, once, and it goes on.
	nvda.waitForLog("through the control socket, to take the keyboard back", SHUTDOWN_BOUND)
	time.sleep(2.0)
	log = nvda.text("nvda.log")
	assert log.count("through the control socket, to take the keyboard back") == 1, nvda.describe()
	assert f"{controlSocket._BACKLOG} more requests that queued up are answered by the same" in log, (
		nvda.describe()
	)
	said = nvda.spokenTexts()[spokenBefore:]
	assert len(said) == 1, said
	print(f"said once: {said[0]!r}")
	assert nvda.process.poll() is None
	_quit(nvda)


def test_copyInAnXSessionRefusesTakeKeyboard(launches, tmp_path: Path, wayland: dict[str, str]):
	nvda = _startCopy(launches, tmp_path, "x11", {"WAYLAND_DISPLAY": None})
	assert Path(controlSocket.socketPath(_rigLockPath())).is_socket()
	# Asked by a caller with both displays, which finds no copy at the Wayland one.
	status, stdout, stderr, _seconds = _takeKeyboard(env=wayland)
	assert (status, stdout, stderr) == (1, controlSocket._SAID[controlSocket.FAILED] + "\n", "")
	time.sleep(0.5)
	assert nvda.process.poll() is None
	log = nvda.text("nvda.log")
	assert "X11 sessions do not take the keyboard back through the control socket" in log, nvda.describe()
	_quit(nvda)


def test_nothingRunning():
	_rigLockPath()
	status, stdout, stderr, _seconds = _takeKeyboard()
	assert (status, stdout, stderr) == (1, controlSocket._SAID[controlSocket.NOT_RUNNING] + "\n", "")


def test_callerWithNoDisplayIsToldToAskFromTheSession(launches, tmp_path: Path):
	# As from a console or over ssh, while a copy runs in the graphical session.
	nvda = _startCopy(launches, tmp_path, "graphical", {"WAYLAND_DISPLAY": None})
	nobody = {name: None for name in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE", "LINDA_SESSION_TYPE")}
	status, stdout, stderr, _seconds = _takeKeyboard(env=nobody)
	assert (status, stdout, stderr) == (1, controlSocket._SAID[controlSocket.NO_DISPLAY] + "\n", "")
	assert nvda.process.poll() is None
	_quit(nvda)
