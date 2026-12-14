"""Steps of a web session as a person using Linda as their only screen reader takes them, for the
browse-mode tests that start NVDA and a browser: a key pressed and what NVDA says to it, letters typed
and echoed, reading stopped, and the bounds each is held to.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import harness
import webSession
from desktopSession import DesktopSession

#: The transcript synth takes 10 ms a character, so that reading takes long enough to be cut short.
TIMED_SPEECH = {"LINDA_TRANSCRIPT_MODE": "timed", "LINDA_TRANSCRIPT_MS_PER_CHAR": "10"}
#: Seconds from starting NVDA to its being ready; a start under the rig takes about three.
STARTUP_BOUND = 60.0
#: Seconds from the page's window appearing to say all reading it.
SAY_ALL_BOUND = 3.0
#: Seconds from a key that cuts speech short to the synth being told to stop.
CANCEL_BOUND = 0.1
#: Seconds a step's speech has to come; a key answered on the rig takes well under one.
STEP_BOUND = 5.0
#: Seconds to wait after a step for anything more it starts.
SETTLE = 0.5
#: Seconds NVDA has to exit once its exit dialog is answered.
EXIT_BOUND = 10.0
#: What the watchdog logs when NVDA's main thread stops answering.
FREEZE_MARKS = ("Core frozen in stack", "Starting freeze recovery")


@dataclass
class Session:
	desktop: DesktopSession
	nvda: harness.Launch
	firefox: webSession.FirefoxProcess
	directory: Path


def transcript(nvda: harness.Launch) -> list[dict]:
	"""Every record the transcript synth made: speak, cancel and pause."""
	path = nvda.directory / "transcript.jsonl"
	return harness.transcriptRecords().readRecords(path) if path.exists() else []


def speakRecords(nvda: harness.Launch, since: int) -> list[dict]:
	return nvda.spoken()[since:]


def text(record: dict) -> str:
	return harness.transcriptRecords().spokenText(record)


def waitForRecord(
	session: Session,
	matches: Callable[[str], bool],
	*,
	since: int,
	timeout: float,
	what: str,
	other: dict | None = None,
) -> dict:
	"""The first speak record after the mark since whose text matches, other than other."""
	nvda = session.nvda
	deadline = time.monotonic() + timeout
	while True:
		exited = nvda.process.poll() is not None
		records = speakRecords(nvda, since)
		for record in records:
			if record != other and matches(text(record)):
				return record
		if exited or time.monotonic() >= deadline:
			raise AssertionError(
				f"NVDA did not speak {what} within {timeout} s; it spoke {[text(r) for r in records]}\n"
				f"{nvda.describe()}",
			)
		time.sleep(0.02)


def step(session: Session, chord: str, *expected: str, timeout: float = STEP_BOUND) -> int:
	"""Press chord and wait for expected, in order; return the mark taken before the key."""
	desktop = session.desktop
	mark = desktop.mark()
	desktop.press(chord)
	desktop.expect(*expected, since=mark, timeout=timeout)
	time.sleep(SETTLE)
	return mark


def typeEchoed(session: Session, letters: str) -> None:
	"""Type each letter once the one before has been spoken."""
	for letter in letters:
		mark = session.desktop.mark()
		session.desktop.typeText(letter)
		session.desktop.expect(letter, since=mark)


def stopReading(session: Session) -> None:
	"""Press Control while NVDA is reading, and check that it stopped at once and said nothing more."""
	before = len(transcript(session.nvda))
	pressed = time.monotonic()
	session.desktop.press("Control_L", gap=0)
	time.sleep(SETTLE)
	records = transcript(session.nvda)[before:]
	cancels = [i for i, r in enumerate(records) if r["kind"] == "cancel" and r["t"] >= pressed]
	assert cancels, f"Control did not stop the reading: {records}"
	assert records[cancels[0]]["t"] - pressed <= CANCEL_BOUND, records
	assert not [r for r in records[cancels[0] :] if r["kind"] == "speak"], records
