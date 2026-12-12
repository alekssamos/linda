"""MATE Terminal as a person who lives in a shell uses it: output and the prompt spoken as they
appear, typing echoed once it shows and never at a prompt that hides it, the shell's line editing,
the review cursor over the screen with both keyboard layouts, a listing far longer than speech, and a
full-screen program that redraws.

nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_atspiTerminal.py
"""

import time
from collections.abc import Iterator
from pathlib import Path

import desktopSession
import harness
import pytest
from desktopSession import DesktopSession

SESSION_CONFIG = harness.HERE / "fixtures" / "sessionConfig" / "nvda.ini"
TITLE = "Terminal fixture"
#: The transcript synth takes 10 ms a character, so that a long listing is still being read when a key
#: stops it.
TIMED_SPEECH = {"LINDA_TRANSCRIPT_MODE": "timed", "LINDA_TRANSCRIPT_MS_PER_CHAR": "10"}
STARTUP_BOUND = 60.0
#: Seconds to wait for anything more after what a step expects.
SETTLE = 0.6
#: Seconds from a key that cuts speech short to the synth being told to stop.
CANCEL_BOUND = 0.1
#: Lines a listing far longer than the screen may have spoken at most.
FLOOD_BOUND = 40
PASSWORD = "hunter"


@pytest.fixture
def desktop(tmp_path: Path) -> Iterator[DesktopSession]:
	with DesktopSession(tmp_path / "desktop") as session:
		yield session


def startTerminal(desktop: DesktopSession, config: Path, env: dict[str, str] | None = None) -> harness.Launch:
	desktop.startApp(desktop.fixture("terminal"), title=TITLE)
	desktopSession.activate(TITLE)
	nvda = desktop.startNVDA(config, env={**TIMED_SPEECH, **(env or {})})
	desktop.expect(TITLE, "terminal $", since=0, timeout=STARTUP_BOUND)
	return nvda


def laptopConfig(directory: Path) -> Path:
	config = directory / "laptop.ini"
	config.write_text(
		SESSION_CONFIG.read_text().replace("[keyboard]\n", "[keyboard]\n\tkeyboardLayout = laptop\n")
	)
	return config


def spoken(desktop: DesktopSession, mark: int) -> list[str]:
	"""What was said since mark, without the empty records that end each spelled character."""
	return [text for text in desktop.spokenSince(mark) if text]


def step(desktop: DesktopSession, chord: str, *expected: str, alone: bool = True) -> list[str]:
	"""Press chord and wait for expected, in order, then for anything more; with alone, nothing else
	may have been said."""
	mark = desktop.mark()
	desktop.press(chord)
	desktop.expect(*expected, since=mark)
	time.sleep(SETTLE)
	said = spoken(desktop, mark)
	if alone:
		assert said == list(expected), said
	return said


def run(desktop: DesktopSession, command: str, *expected: str) -> list[str]:
	"""Type command at the prompt, each letter echoed, then Return; expected must follow, each once."""
	mark = desktop.mark()
	desktop.typeText(command)
	desktop.expect(*[c for c in command if c != " "], since=mark)
	afterTyping = desktop.mark()
	desktop.press("Return")
	desktop.expect(*expected, since=afterTyping)
	time.sleep(SETTLE)
	said = spoken(desktop, afterTyping)
	for text in expected:
		assert said.count(text) == 1, said
	return said


def assertExitedCleanly(desktop: DesktopSession, nvda: harness.Launch) -> None:
	desktop.close()
	assert nvda.process.returncode == 0, nvda.describe()
	nvda.assertClean(logNames=("nvda.log",))


def test_shellOutputTypingAndReview(desktop: DesktopSession):
	nvda = startTerminal(desktop, SESSION_CONFIG)

	said = run(desktop, "echo hello there", "hello there", "$")
	assert said == ["hello there", "$"], said

	# The shell's history and line editing, spoken as in an edit field; the recalled command is not
	# spoken a second time as output, nor the rest of the line the shell redraws after Backspace.
	step(desktop, "Up", "$ echo hello there")
	step(desktop, "Left", "e")
	step(desktop, "ctrl+Left", "there")
	step(desktop, "BackSpace", "space")
	step(desktop, "Insert+Up", "$ echo hellothere")
	desktop.press("End", "ctrl+u")
	step(desktop, "Insert+Up", "$")

	# A prompt that does not show what is typed: nothing of it is spoken or logged.
	run(desktop, "secret", "Password:")
	mark = desktop.mark()
	for letter in PASSWORD:
		desktop.typeText(letter)
	time.sleep(SETTLE)
	assert spoken(desktop, mark) == [], spoken(desktop, mark)
	desktop.press("Return")
	desktop.expect(f"{len(PASSWORD)} characters", "$", since=mark)

	said = run(desktop, "lines 3", "line 1", "line 2", "line 3", "$")
	assert said == ["line 1", "line 2", "line 3", "$"], said

	# The review cursor on the screen, with the desktop layout's numpad.
	step(desktop, "KP_Home", "line 3")
	step(desktop, "KP_Up", "line 3")
	step(desktop, "KP_Right", "3")
	step(desktop, "KP_Begin", "3")
	step(desktop, "KP_End", "space")
	step(desktop, "KP_Next", "3")
	step(desktop, "shift+KP_Home", "$ echo hello there")
	step(desktop, "KP_Prior", "hello there")
	step(desktop, "shift+KP_Prior", "blank")

	# A listing of 50,000 lines: read in part, stopped by one key, and NVDA answers at once after.
	before = len(desktop.nvda.spoken())
	mark = desktop.mark()
	desktop.typeText("lines 50000")
	desktop.press("Return", gap=0)
	deadline = time.monotonic() + 10
	while not any(text.startswith("line ") for text in spoken(desktop, mark)):
		assert time.monotonic() < deadline, f"the listing was not read\n{nvda.describe()}"
		time.sleep(0.01)
	pressed = time.monotonic()
	desktop.press("Control_L", gap=0)
	time.sleep(2)
	records = harness.transcriptRecords().readRecords(nvda.directory / "transcript.jsonl")
	cancels = [r for r in records if r["kind"] == "cancel" and r["t"] >= pressed]
	assert cancels and cancels[0]["t"] - pressed <= CANCEL_BOUND, records[-20:]
	after = [r for r in records if r["kind"] == "speak" and r["t"] > cancels[0]["t"]]
	assert not after, after
	listing = [text for text in desktop.nvda.spokenTexts()[before:] if text.startswith("line ")]
	assert 0 < len(listing) <= FLOOD_BOUND, listing
	step(desktop, "Insert+Up", "$")

	assertExitedCleanly(desktop, nvda)
	for name in ("nvda.log", "transcript.jsonl"):
		assert PASSWORD not in nvda.text(name), f"the password is in {name}"


def test_fullScreenProgramWithLaptopLayout(desktop: DesktopSession, tmp_path: Path):
	nvda = startTerminal(desktop, laptopConfig(tmp_path))
	run(desktop, "menu", "Fruit list", "apple", "banana", "hazelnut", "0 marked", "Filter:")

	# Each move speaks the newly highlighted item alone, never the screen again.
	step(desktop, "Down", "banana")
	step(desktop, "Down", "cherry")
	step(desktop, "Up", "banana")
	# The status line, once and whole; the mark space puts on the item is not something typed.
	step(desktop, "space", "1 marked")

	# The laptop layout's review commands, with Caps Lock as the NVDA key.
	step(desktop, "Caps_Lock+shift+period", "star  banana")
	step(desktop, "Caps_Lock+Up", "apple")
	step(desktop, "Caps_Lock+ctrl+Home", "Fruit list")
	step(desktop, "Caps_Lock+ctrl+Right", "list")
	step(desktop, "Caps_Lock+Right", "i")
	step(desktop, "Caps_Lock+ctrl+End", "Filter:")
	step(desktop, "Caps_Lock+l", "star  banana")

	# The first letter after the input line's prompt, which VTE reports together with the prompt's
	# trailing space.
	step(desktop, "k", "k")

	# Leaving it gives back the shell's screen, of which only what is new is spoken.
	mark = desktop.mark()
	desktop.press("Escape")
	desktop.expect("chose banana", "$", since=mark)
	time.sleep(SETTLE)
	assert spoken(desktop, mark) == ["chose banana", "$"], spoken(desktop, mark)

	assertExitedCleanly(desktop, nvda)


def test_addOnOverridingNvdasReportNewLines(desktop: DesktopSession):
	# fixtures/globalPlugins/terminalAddon.py: an add-on that keeps to NVDA's interface.
	nvda = startTerminal(desktop, SESSION_CONFIG, env={"LINDA_TERMINAL_ADDON": "1"})
	said = run(desktop, "echo hello there", "hello there", "$")
	assert said == ["hello there", "$"], said
	assert "terminal add-on: reporting ['hello there'" in nvda.text("nvda.log"), nvda.describe()

	# What was found before a key stopped speech is still dropped before the add-on is given it.
	mark = desktop.mark()
	desktop.typeText("lines 50000")
	desktop.press("Return", gap=0)
	deadline = time.monotonic() + 10
	while not any(text.startswith("line ") for text in spoken(desktop, mark)):
		assert time.monotonic() < deadline, f"the listing was not read\n{nvda.describe()}"
		time.sleep(0.01)
	desktop.press("Control_L", gap=0)
	time.sleep(2)
	records = harness.transcriptRecords().readRecords(nvda.directory / "transcript.jsonl")
	cancels = [r for r in records if r["kind"] == "cancel"]
	assert cancels, records[-20:]
	after = [r for r in records if r["kind"] == "speak" and r["t"] > cancels[-1]["t"]]
	assert not after, after
	step(desktop, "Insert+Up", "$")
	assertExitedCleanly(desktop, nvda)


def test_pythonReplPromptImmediateAndOnFullScreen(desktop: DesktopSession):
	"""Python REPL prompts are spoken promptly after Enter, and keep being spoken once the terminal is
	full and scrolling even when bare >>> prompts have appeared on screen (issue 48)."""
	nvda = startTerminal(desktop, SESSION_CONFIG)
	prompt = "greater  greater  greater"

	mark = desktop.mark()
	desktop.typeText("python3")
	desktop.press("Return")
	desktop.expect(prompt, since=mark, timeout=10.0)
	time.sleep(SETTLE)

	def expectPromptSoon(command: str = "") -> float:
		if command:
			desktop.typeText(command)
			time.sleep(0.2)
		before = desktop.mark()
		pressed = time.monotonic()
		desktop.press("Return", gap=0)
		desktop.expect(prompt, since=before, timeout=2.0)
		records = harness.transcriptRecords().readRecords(nvda.directory / "transcript.jsonl")
		spoke = next(
			r["t"]
			for r in records
			if r["kind"] == "speak"
			and r["t"] >= pressed
			and harness.transcriptRecords().spokenText(r) == prompt
		)
		return spoke - pressed

	# Screen not full: both command Enters and bare Enters speak >>> promptly (well under LONG_PAUSE_SECONDS).
	assert expectPromptSoon("import os") < 0.25
	assert expectPromptSoon() < 0.25
	assert expectPromptSoon() < 0.25

	# Fill the whole 24-row screen with bare >>> prompts so every row is identical and scrolls onto itself.
	for _ in range(25):
		desktop.press("Return")
		time.sleep(0.05)
	time.sleep(SETTLE)

	# Full screen of identical bare >>> prompts: bare Enter still speaks >>> promptly.
	assert expectPromptSoon() < 0.25
	assert expectPromptSoon() < 0.25

	# Commands scrolling a full screen keep speaking >>> promptly as well.
	assert expectPromptSoon("import os") < 0.25
	assert expectPromptSoon("import sys") < 0.25

	desktop.press("ctrl+d")
	assertExitedCleanly(desktop, nvda)


def test_reviewMarkAndCopyInTerminal(desktop: DesktopSession):
	"""NVDA+F9 / NVDA+F10 in MATE Terminal announces the selected text on the first press
	and copies the marked text to the clipboard on the double press (issue #92)."""
	import subprocess

	nvda = startTerminal(desktop, SESSION_CONFIG)
	run(desktop, "echo alpha beta gamma", "alpha beta gamma", "$")

	# Move the review cursor onto "alpha beta gamma", mark the start, move onto "beta".
	step(desktop, "KP_Home", "alpha beta gamma")
	step(desktop, "Insert+F9", "Start marked")
	step(desktop, "KP_Right", "beta")
	# First NVDA+F10 selects in GTK 3 VTE and announces the selection rather than staying silent.
	step(desktop, "Insert+F10", "alpha b selected")
	# Pressing NVDA+F10 twice copies the marked range ("alpha b", start through current char) to the clipboard.
	mark = desktop.mark()
	desktop.press("Insert+F10", "Insert+F10", gap=0.05)
	desktop.expect("Copied to clipboard: alpha b", since=mark)
	clip = subprocess.run(
		["xclip", "-o", "-selection", "clipboard"], capture_output=True, text=True, check=True
	)
	assert clip.stdout == "alpha b", repr(clip.stdout)

	assertExitedCleanly(desktop, nvda)


def test_deleteAnnouncesNextCharacterPromptly(desktop: DesktopSession):
	"""Delete at the shell prompt detects the changed text at the caret without stalling for
	caretMoveTimeoutMs and announces the next character under the caret, then blank (issue #103)."""
	nvda = startTerminal(desktop, SESSION_CONFIG)
	mark = desktop.mark()
	desktop.typeText("aabc")
	desktop.expect("a", "a", "b", "c", since=mark)
	time.sleep(SETTLE)

	step(desktop, "Home", "a")
	for expected in ("a", "b", "c", "blank"):
		before = desktop.mark()
		pressed = time.monotonic()
		desktop.press("Delete", gap=0)
		desktop.expect(expected, since=before)
		records = harness.transcriptRecords().readRecords(nvda.directory / "transcript.jsonl")
		spoke = next(
			r["t"]
			for r in records
			if r["kind"] == "speak"
			and r["t"] >= pressed
			and harness.transcriptRecords().spokenText(r) == expected
		)
		assert spoke - pressed < 0.09, f"Delete stalled ({spoke - pressed:.3f}s) for {expected!r}"
		time.sleep(SETTLE)

	assertExitedCleanly(desktop, nvda)


def test_titleChangesAreNotSpoken(desktop: DesktopSession):
	# VTE describes the terminal by its window title; a spinner in the title, as Claude Code turns every
	# second while it works, must not be read out each time it turns.
	nvda = startTerminal(desktop, SESSION_CONFIG)
	mark = desktop.mark()
	said = run(desktop, "spin", "done", "$")
	assert not [text for text in spoken(desktop, mark) if "Working" in text], said
	# The title is still there to be asked for.
	mark = desktop.mark()
	desktop.press("Insert+t")
	deadline = time.monotonic() + 5
	while not any("Working" in text for text in spoken(desktop, mark)):
		assert time.monotonic() < deadline, spoken(desktop, mark)
		time.sleep(0.02)
	assertExitedCleanly(desktop, nvda)


def test_caretMovesOverASlowLink(desktop: DesktopSession):
	# Over SSH the caret moves only once a key has reached the other machine and the answer come back,
	# which takes longer than a caret in a local edit field is waited for; the arrows must still read
	# where it went, not where it was.
	nvda = startTerminal(desktop, SESSION_CONFIG)
	run(desktop, "lag 200", "$")
	# One letter at a time: typing faster than the link answers is another matter.
	for letter in "abc":
		mark = desktop.mark()
		desktop.typeText(letter)
		desktop.expect(letter, since=mark)
	time.sleep(SETTLE)
	step(desktop, "Left", "c")
	step(desktop, "Left", "b")
	step(desktop, "Home", "a")
	assertExitedCleanly(desktop, nvda)


def test_typingOverASlowLinkIsEchoed(desktop: DesktopSession):
	# Over a slow link each letter shows only after the next keys have gone down, and the last some time
	# after its key: each is still echoed, once and in order, and the last is not read again as output.
	nvda = startTerminal(desktop, SESSION_CONFIG)
	run(desktop, "lag 800", "$")
	mark = desktop.mark()
	for letter in "abcdef":
		desktop.press(letter, gap=0.1)
	desktop.expect(*"abcdef", since=mark)
	time.sleep(SETTLE + 0.8)
	assert spoken(desktop, mark) == list("abcdef"), spoken(desktop, mark)
	desktop.press("ctrl+u")
	# Nor is anything typed at a prompt that does not show it.
	run(desktop, "secret", "Password:")
	mark = desktop.mark()
	for letter in PASSWORD:
		desktop.press(letter, gap=0.1)
	time.sleep(SETTLE + 0.8)
	assert spoken(desktop, mark) == [], spoken(desktop, mark)
	desktop.press("Return")
	desktop.expect(f"{len(PASSWORD)} characters", "$", since=mark)
	assertExitedCleanly(desktop, nvda)


def test_pagingBackDownTheScrollbackIsRead(desktop: DesktopSession):
	# Shift+Page Up reads the rows it shows; Shift+Page Down back to the screen paged away from must read
	# its rows too, though they were on the screen a moment before.
	nvda = startTerminal(desktop, SESSION_CONFIG)
	run(desktop, "lines 60", "line 60", "$")
	time.sleep(SETTLE)
	mark = desktop.mark()
	desktop.press("shift+Prior")
	desktop.expect("line 14", "line 37", since=mark)
	time.sleep(SETTLE)
	mark = desktop.mark()
	desktop.press("shift+Next")
	desktop.expect("line 38", "line 60", "$", since=mark)
	time.sleep(SETTLE)
	said = spoken(desktop, mark)
	assert said == [f"line {n}" for n in range(38, 61)] + ["$"], said
	assertExitedCleanly(desktop, nvda)


def test_wrappedRowScrollingOffTheTopIsNotReadAgain(desktop: DesktopSession):
	# A line many rows wide, as gcc -v prints, loses its first rows as later commands scroll the screen,
	# and VTE's text then starts part way into it: that is not new output (issue 189).
	nvda = startTerminal(desktop, SESSION_CONFIG)
	mark = desktop.mark()
	desktop.typeText("wide")
	desktop.press("Return")
	# The wide line takes the timed synth some seconds.
	desktop.expect("before 12", "after", "$", since=mark, timeout=20)
	time.sleep(SETTLE)
	for n in range(1, 13):
		said = run(desktop, f"echo {n}", str(n), "$")
		assert said == [str(n), "$"], said
	assertExitedCleanly(desktop, nvda)
