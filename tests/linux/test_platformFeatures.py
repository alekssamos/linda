"""What Linda offers of NVDA's features that Linux lacks, met from the keyboard as a person meets it: the
NVDA menu's Tools and Help, the settings dialog's categories and the panels that lose controls, the
braille display dialog, and the global commands left out. platformFeatures decides each of these. Every
key is pressed on the rig's display under marco.

nix develop . -c tests/linux/rig env LINDA_RIG_WM=marco python3 -m pytest -q tests/linux/test_platformFeatures.py

Without LINDA_RIG_WM=marco, DesktopSession starts marco itself. The transcript holds what the
synthesizer is given, after symbols are spoken as words, so "Alt+P" is "Alt plus P".
"""

import os
import time
from pathlib import Path

import harness
from desktopSession import DesktopSession, assertExitedCleanly, step
from ownGuiSession import AT_START, readWindow, startAtFixture, walk

#: Seconds for anything that should have happened by now to show.
SETTLE = 1.0
ISSUES_URL = "https://github.com/Mudb0y/linda/issues"


def fakeOpener(directory: Path) -> tuple[dict[str, str], Path]:
	"""An environment whose xdg-open writes what it is asked to open to the returned file and opens
	nothing."""
	bin = directory / "bin"
	bin.mkdir(parents=True)
	opened = directory / "opened"
	opener = bin / "xdg-open"
	opener.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >> {opened}\n', encoding="utf-8")
	opener.chmod(0o755)
	return {"PATH": f"{bin}:{os.environ['PATH']}"}, opened


def test_toolsAndHelpMenusOfferOnlyWhatWorksAndHelpWithLinda(desktop: DesktopSession, tmp_path: Path):
	env, opened = fakeOpener(tmp_path)
	# A build without the Wine bridge should have no Wine setup command.
	env["LINDA_WINE_DIR"] = ""
	nvda = startAtFixture(desktop, env=env)
	step(desktop, "Insert+n", "Preferences sub Menu P 1 of 9")
	step(desktop, "Down", "Tools sub Menu T 2 of 9")
	step(desktop, "Right", "View log L 1 of 6")
	walk(
		desktop,
		"Down",
		[
			"View log L 1 of 6",
			"Speech viewer not checked S 2 of 6",
			"Braille viewer not checked B 3 of 6",
			"Add-ons... A 4 of 6",
			"Python console P 5 of 6",
			"Reload plugins 6 of 6",
		],
	)
	step(desktop, "Escape", "Tools sub Menu T 2 of 9")
	step(desktop, "Down", "Help sub Menu H 3 of 9")
	step(desktop, "Right", "User Guide U 1 of 8")
	walk(
		desktop,
		"Down",
		[
			"User Guide U 1 of 8",
			"Commands Quick Reference Q 2 of 8",
			"What's new N 3 of 8",
			"NV Access web site W 4 of 8",
			"Report a problem with Linda R 5 of 8",
			"License I 6 of 8",
			"Welcome dialog... L 7 of 8",
			"About... A 8 of 8",
		],
	)
	step(desktop, "r", *AT_START)
	deadline = time.monotonic() + 10
	while not opened.exists() and time.monotonic() < deadline:
		time.sleep(0.1)
	assert opened.read_text(encoding="utf-8").splitlines() == [ISSUES_URL]
	desktop.close()
	assertExitedCleanly(nvda)


def tabAround(desktop: DesktopSession, limit: int = 60) -> list[str]:
	"""Press Tab until the categories list has the focus again, and give what was heard after each
	press, its records joined."""
	heard = []
	for _ in range(limit):
		mark = desktop.mark()
		desktop.press("Tab")
		deadline = time.monotonic() + 5
		while not desktop.spokenSince(mark) and time.monotonic() < deadline:
			time.sleep(0.05)
		# A control's name and its position can come as two records.
		time.sleep(0.3)
		spoken = desktop.spokenSince(mark)
		heard.append(" | ".join(spoken))
		if spoken and spoken[0] == "Categories: list":
			return heard
	raise AssertionError(f"Tab never came back to the categories: {heard}")


BUTTONS = ["Apply button Alt plus A", "Cancel button Alt plus C", "OK button Alt plus O"]

CATEGORIES = [
	"General 1 of 20",
	"Speech 2 of 20",
	"Braille 3 of 20",
	"Audio 4 of 20",
	"Sound Themes 5 of 20",
	"Privacy and Security 6 of 20",
	"Vision 7 of 20",
	"Keyboard 8 of 20",
	"Mouse 9 of 20",
	"Review Cursor 10 of 20",
	"Object Presentation 11 of 20",
	"Browse Mode 12 of 20",
	"Document Formatting 13 of 20",
	"Document Navigation 14 of 20",
	"Remote Access 15 of 20",
	"Resource Monitor 16 of 20",
	"Math 17 of 20",
	"Add-on Store 18 of 20",
	"Tesseract OCR 19 of 20",
	"Advanced 20 of 20",
]

#: What Linda+B reads in each panel or group that a feature Linux lacks was taken out of, and would
#: read on Windows.
NOT_READ = (
	"sign-in",
	"update",
	"Update mirror",
	"Prevent display",
	"ducking",
	"Sound split",
	"sound split",
	"usage statistics",
	"UI Automation",
	"Windows Console",
	"Windows Terminal",
	"SAPI 4",
	"Virtual Buffers",
	"Chromium",
	"Touch",
	"Displays to detect automatically",
)


def assertNoneRead(spoken: list[str]) -> None:
	leaked = [text for text in spoken if any(mark in text for mark in NOT_READ)]
	assert not leaked, spoken


def openSettings(desktop: DesktopSession) -> None:
	step(desktop, "Insert+n", "Preferences sub Menu P 1 of 9")
	step(desktop, "Return", "Settings... S 1 of 4")
	step(
		desktop,
		"Return",
		"Linda Settings: General (normal configuration) dialog",
		"Categories: list",
		"General 1 of 20",
	)


def toCategory(desktop: DesktopSession, current: str, name: str) -> None:
	"""Arrow down the categories from current to name, hearing each."""
	names = [category.rsplit(" ", 3)[0] for category in CATEGORIES]
	for category in CATEGORIES[names.index(current) + 1 : names.index(name) + 1]:
		step(desktop, "Down", category)


def test_settingsLeaveOutWhatLinuxLacks(desktop: DesktopSession):
	nvda = startAtFixture(desktop)
	openSettings(desktop)
	walk(desktop, "Down", CATEGORIES, wraps=False)
	step(desktop, "Home", "General 1 of 20")

	assert tabAround(desktop) == [
		"Linda Language (requires restart): combo box English, en collapsed Alt plus L",
		"Save configuration when exiting Linda check box checked Alt plus S",
		"Show exit options when exiting Linda check box checked Alt plus W",
		"Play sounds when starting or exiting Linda check box not checked Alt plus P",
		"Start Linda after I sign in check box not checked Alt plus A",
		*BUTTONS,
		"Categories: list | General 1 of 20",
	]
	general = readWindow(desktop, "separator")
	assert "Start Linda after I sign in check box not checked Alt plus A" in general
	assertNoneRead(general)

	toCategory(desktop, "General", "Audio")
	assert tabAround(desktop) == [
		"Audio output device: combo box Default output device collapsed Alt plus D",
		"Volume of Linda sounds follows voice volume check box not checked",
		"Volume of Linda sounds slider 100",
		"Time to keep audio device awake after speech (seconds) spin button 30 Alt plus K",
		"Let Pipe Wire remember volume and mute for Linda (requires restart) check box not checked",
		*BUTTONS,
		"Categories: list | Audio 4 of 20",
	]
	assertNoneRead(readWindow(desktop, "separator"))

	toCategory(desktop, "Audio", "Privacy and Security")
	privacy = readWindow(desktop, "separator")
	assert privacy[privacy.index("Screen Curtain grouping") : privacy.index("General grouping")] == [
		"Screen Curtain grouping",
		"Make screen black (immediate effect) check box not checked",
		"Always show a warning when enabling Screen Curtain check box checked Alt plus S",
		"Play sound when toggling Screen Curtain check box checked Alt plus P",
	], privacy
	# The rig's debug logging flag is what disables the logging level.
	assert privacy[privacy.index("General grouping") :] == [
		"General grouping",
		"Logging level: unavailable",
		"Logging level: combo box debug unavailable collapsed Alt plus O",
		"scroll bar 0",
		"OK button Alt plus O",
		"Cancel button Alt plus C",
		"Apply button Alt plus A",
		"separator",
	], privacy
	assertNoneRead(privacy)

	toCategory(desktop, "Privacy and Security", "Browse Mode")
	browseMode = tabAround(desktop)
	assert browseMode[-5:] == [
		"Native selection mode combo box Default (Disabled) collapsed Alt plus V",
		*BUTTONS,
		"Categories: list | Browse Mode 12 of 20",
	], browseMode
	assertNoneRead(browseMode)
	assertNoneRead(readWindow(desktop, "separator"))

	toCategory(desktop, "Browse Mode", "Advanced")
	step(desktop, "Tab", "I understand that changing these settings may cause Linda to function incorrectly…")
	step(desktop, "space", "checked")
	# Enabling the controls below the box raises events of its own, which would cut the reading short.
	time.sleep(SETTLE)
	advanced = readWindow(desktop, "separator")
	assertNoneRead(advanced)
	for kept in (
		"Speak passwords in all enhanced terminals (may improve performance) check box not checked Alt plus P",
		"Diff algorithm: combo box Automatic (prefer Diff Match Patch) collapsed Alt plus D",
		"Trim leading silence in speech audio check box checked",
		"Editable Text grouping",
		"Take keys from: combo box linda-keyd when it lets Linda, otherwise the X display collapsed Alt plus K",
	):
		assert kept in advanced, advanced
	step(desktop, "Escape", *AT_START)

	step(
		desktop, "Insert+control+a", "Select Braille Display dialog", "Braille display: combo box No braille…"
	)
	step(desktop, "Up", "Automatic")
	mark = desktop.mark()
	desktop.press("Up")
	time.sleep(SETTLE)
	assert desktop.spokenSince(mark) == []
	assert readWindow(desktop, "separator")[1:] == [
		"Braille display:",
		"Braille display: combo box Automatic collapsed Alt plus D",
		"Port: unavailable",
		"Port: combo box unavailable collapsed Alt plus P",
		"OK button Alt plus O",
		"Cancel button Alt plus C",
		"separator",
	]
	step(desktop, "Escape", *AT_START)
	desktop.close()
	assertExitedCleanly(nvda)


#: The Windows-only global commands that have been removed from Linda.
REMOVED_COMMANDS = sorted(
	[
		"activateInputCompositionDialog",
		"activateMagnifierSettingsDialog",
		"activateWindowsOCRSettings",
		"cycleAudioDuckingMode",
		"cycleFilters",
		"cycleSoundSplit",
		"cycleTrackingModes",
		"moveMouseToView",
		"panDown",
		"panLeft",
		"panRight",
		"panToBottomEdge",
		"panToLeftEdge",
		"panToRightEdge",
		"panToTopEdge",
		"panUp",
		"recognizeWithUwpOcr",
		"showEntireScreenOverview",
		"test_navigatorDisplayModelText",
		"toggleAllFollow",
		"toggleFollowMouse",
		"toggleFollowNavigatorObject",
		"toggleFollowReview",
		"toggleFollowSystemFocus",
		"toggleMagnifier",
		"toggleTouchSupport",
		"touch_changeMode",
		"touch_explore",
		"touch_hoverUp",
		"touch_newExplore",
		"touch_rightClick",
		"zoomIn",
		"zoomOut",
	],
)


def test_removedWindowsCommandsAreGoneAndLinuxBrandingHolds(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		f"""
		import languageHandler

		languageHandler.setLanguage("en")
		import NVDAHelper  # noqa: F401
		import globalCommands
		import keyLabels
		from gui import blockAction

		cls = globalCommands.GlobalCommands
		removed = {REMOVED_COMMANDS!r}
		result = {{
			"stillPresent": [name for name in removed if hasattr(cls, f"script_{{name}}")],
			"boundInTheClass": sorted(
				gesture for gesture, name in vars(cls)["_GlobalCommands__gestures"].items() if name in removed
			),
			"stillBound": globalCommands.commands._gestureMap["kb:nvda+t"].__name__,
			"keys": keyLabels.getKeyCombinationLabel("leftWindows+rightWindows+windows+NVDA"),
			"passNextKey": cls.script_passNextKeyThrough.__doc__,
			"clipboard": cls.script_reportClipboardText.__doc__,
			"brailleWindows": cls.script_braille_toggleWindows.__doc__,
			"brailleWindowsShift": cls.script_braille_toggleWindowsShift.__doc__,
			"locked": blockAction.Context.WINDOWS_LOCKED.translatedMessage,
		}}
		""",
	)
	done.assertClean()
	messages = ("passNextKey", "clipboard", "brailleWindows", "brailleWindowsShift", "locked")
	# branding.py rewords these by upstream's exact English; when upstream rewords one, it says Windows again.
	reworded = {name: done.value.pop(name) for name in messages}
	assert [name for name, text in reworded.items() if "windows" in text.lower()] == [], reworded
	assert "Linda" in reworded["passNextKey"], reworded
	assert done.value == {
		"stillPresent": [],
		"boundInTheClass": [],
		"stillBound": "script_title",
		"keys": "left super+right super+super+Linda",
	}
