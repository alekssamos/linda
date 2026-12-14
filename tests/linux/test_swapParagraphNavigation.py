"""Swapping line (Up/Down) and paragraph (Ctrl+Up/Down) navigation in browse mode, from Document
Navigation settings.

LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_swapParagraphNavigation.py
"""

import time
from pathlib import Path

import webSession
from desktopSession import DesktopSession

STARTUP_BOUND = 60.0
LOAD_BOUND = 10.0
STEP_BOUND = 5.0
SETTLE = 0.5
#: The name paragraphs.html gives itself, which NVDA says as the page loads and as it comes back.
TITLE = "Paragraph navigation"


def _step(desktop: DesktopSession, chord: str, *expected: str, timeout: float = STEP_BOUND) -> int:
	mark = desktop.mark()
	desktop.press(chord)
	desktop.expect(*expected, since=mark, timeout=timeout)
	time.sleep(SETTLE)
	return mark


def _stepText(desktop: DesktopSession, chord: str, timeout: float = STEP_BOUND) -> str:
	mark = desktop.mark()
	desktop.press(chord)
	deadline = time.monotonic() + timeout
	while not desktop.spokenSince(mark):
		assert time.monotonic() < deadline, f"{chord} spoke nothing"
		time.sleep(0.05)
	time.sleep(SETTLE)
	return " ".join(desktop.spokenSince(mark))


def _turnSwapOnInDocumentNavigation(desktop: DesktopSession) -> None:
	"""Check 'Swap line and paragraph navigation', not checked till then, in NVDA's Document
	Navigation settings, and close them with OK, back to the page."""
	_step(desktop, "Insert+n", "Preferences sub Menu P 1 of 9")
	_step(desktop, "Return", "Settings... S 1 of 4")
	_step(
		desktop,
		"Return",
		"Linda Settings: General (normal configuration) dialog",
		"Categories: list",
		"General 1 of 19",
	)
	for index, category in enumerate(
		(
			"Speech",
			"Braille",
			"Audio",
			"Sound Themes",
			"Privacy and Security",
			"Vision",
			"Keyboard",
			"Mouse",
			"Review Cursor",
			"Object Presentation",
			"Browse Mode",
			"Document Formatting",
			"Document Navigation",
		),
		start=2,
	):
		_step(desktop, "Down", f"{category} {index} of 19")
	_step(desktop, "Tab", "Paragraph style: combo box…")
	_step(desktop, "Tab", "Swap line and paragraph navigation check box not checked Alt plus S")
	_step(desktop, "space", "checked")
	mark = desktop.mark()
	desktop.press("Return")
	deadline = time.monotonic() + STEP_BOUND
	while not any(TITLE in text for text in desktop.spokenSince(mark)):
		assert time.monotonic() < deadline, f"not back on the page: {desktop.spokenSince(mark)}"
		time.sleep(0.05)
	time.sleep(SETTLE)


def test_swapIsSetInDocumentNavigationAndSwapsLinesAndParagraphs(tmp_path: Path):
	"""With swap off, Up/Down move by line and Ctrl+Up/Down move by paragraph. Document Navigation
	settings has 'Swap line and paragraph navigation', off till then; with it checked, Up/Down move by
	paragraph and Ctrl+Up/Down move by line (and Shift selection swaps to match), and saving the
	configuration writes it to nvda.ini."""
	webSession.requireBrowseLibraries()
	with DesktopSession(tmp_path / "desktop") as desktop:
		nvda = desktop.startNVDA(webSession.BROWSE_CONFIG)
		nvda.waitForLog("NVDA initialized", STARTUP_BOUND)
		mark = desktop.mark()
		webSession.startFirefox(desktop, "paragraphs.html")
		desktop.expect(TITLE, since=mark, timeout=LOAD_BOUND)
		desktop.press("Control_L")
		time.sleep(SETTLE)

		# Start at top of document (heading "Paragraph navigation").
		_step(desktop, "control+Home", "heading level 1 Paragraph navigation")
		# Plain Down moves by wrapped line (< full paragraph).
		line1 = _stepText(desktop, "Down")
		assert "Alpha one" in line1 and "alpha twelve" not in line1, line1
		line2 = _stepText(desktop, "Down")
		assert "alpha twelve" in line2 and "Alpha one" not in line2, line2

		# Ctrl+Down moves to paragraph 2 as a whole paragraph.
		para2 = _stepText(desktop, "control+Down")
		assert "Bravo one" in para2 and "bravo twelve" in para2, para2

		# Ctrl+Up moves back to paragraph 1 as a whole paragraph.
		para1 = _stepText(desktop, "control+Up")
		assert "Alpha one" in para1 and "alpha twelve" in para1, para1

		# Shift+Down selects one line; Shift+Ctrl+Down selects the whole paragraph.
		selLine = _stepText(desktop, "shift+Down")
		assert "Alpha one" in selLine and "alpha twelve" not in selLine, selLine
		_step(desktop, "control+Home", "heading level 1 Paragraph navigation")
		_step(desktop, "Down", "Alpha one…")
		selPara = _stepText(desktop, "shift+control+Down")
		assert "Alpha one" in selPara and "alpha twelve" in selPara, selPara

		_turnSwapOnInDocumentNavigation(desktop)
		_step(desktop, "control+Home", "heading level 1 Paragraph navigation")
		# Plain Down moves by whole paragraph!
		para1 = _stepText(desktop, "Down")
		assert "Alpha one" in para1 and "alpha twelve" in para1, para1
		para2 = _stepText(desktop, "Down")
		assert "Bravo one" in para2 and "bravo twelve" in para2, para2
		para3 = _stepText(desktop, "Down")
		assert "Charlie final paragraph" in para3, para3

		# Plain Up moves back by whole paragraph!
		back2 = _stepText(desktop, "Up")
		assert "Bravo one" in back2 and "bravo twelve" in back2, back2
		back1 = _stepText(desktop, "Up")
		assert "Alpha one" in back1 and "alpha twelve" in back1, back1

		# Ctrl+Down moves by wrapped line (from line 1 of para1 to line 2 of para1).
		line2 = _stepText(desktop, "control+Down")
		assert "alpha twelve" in line2 and "Alpha one" not in line2, line2

		# Ctrl+Up moves back to line 1 of para1.
		line1 = _stepText(desktop, "control+Up")
		assert "Alpha one" in line1 and "alpha twelve" not in line1, line1

		# Shift+Down selects the whole paragraph; Shift+Ctrl+Down selects one line.
		selPara = _stepText(desktop, "shift+Down")
		assert "Alpha one" in selPara and "alpha twelve" in selPara, selPara
		_step(desktop, "control+Home", "heading level 1 Paragraph navigation")
		_step(desktop, "Down", "Alpha one…")
		selLine = _stepText(desktop, "shift+control+Down")
		assert "Alpha one" in selLine and "alpha twelve" not in selLine, selLine

		_step(desktop, "Insert+control+c", "Configuration saved")
		saved = (nvda.directory / "config" / "nvda.ini").read_text(encoding="utf-8")
		assert "[documentNavigation]" in saved and "swapLineAndParagraphNavigation = True" in saved, saved
		desktop.close()
		assert nvda.process.returncode == 0, nvda.describe()
		nvda.assertClean(logNames=("nvda.log",))
