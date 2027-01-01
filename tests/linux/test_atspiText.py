"""Text in GTK and Qt fields as NVDA reads it: review, caret and selection and say all, with what a
password field holds echoed as stars and kept out of speech and the log.

NVDA's caret, review and say all scripts run from keys pressed on the rig's display when Linda
has a key source. Without one, a test plugin runs each script as that key would. A caret script's key
is pressed first and its gesture's send does nothing, as with the key source, which leaves every key
to the application too; so the caret has often moved before the script reads it.

nix develop . -c tests/linux/rig python3 -m pytest tests/linux/test_atspiText.py
"""

import re
import time
from collections.abc import Iterator
from pathlib import Path

import desktopSession
import pytest
import textSession
from desktopSession import DesktopSession
from textSession import TextSession


@pytest.fixture(scope="module")
def windowManager(tmp_path_factory: pytest.TempPathFactory) -> Iterator[DesktopSession]:
	"""One marco for every test here: the properties it sets on the root window outlive it, and a
	session started after one that stopped it would take them for a window manager still running."""
	with DesktopSession(tmp_path_factory.mktemp("windowManager")) as session:
		yield session


@pytest.fixture
def desktop(windowManager: DesktopSession, tmp_path: Path) -> Iterator[DesktopSession]:
	with DesktopSession(tmp_path / "desktop") as session:
		yield session


@pytest.fixture(params=["gtk3", "qt6"])
def text(request: pytest.FixtureRequest, desktop: DesktopSession, tmp_path: Path) -> TextSession:
	return TextSession(desktop, tmp_path / "text", request.param)


def test_reviewByLineAndWord(text: TextSession):
	text.focus("multi", "multi edit multi line…")
	text.expect("Zażółć gęślą jaźń", since=text.run("review_top"))
	text.expect("blank", since=text.run("review_nextLine"))
	text.expect("é café grinning face emoji Tab", since=text.run("review_nextLine"))
	# NVDA says it is a letter and a combining mark that it reads as one.
	text.expect("é normalized", since=text.run("review_startOfLine"))
	for word in ("café", "grinning face", "emoji", "Tab"):
		text.expect(word, since=text.run("review_nextWord"))
	text.finish()


@pytest.mark.parametrize("toolkit", ["gtk3", "qt6", "gtk4"])
def test_caretAndSelection(desktop: DesktopSession, tmp_path: Path, toolkit: str):
	text = TextSession(desktop, tmp_path / "text", toolkit)
	text.focus("multi", "multi edit multi line…")
	text.expect("Zażółć gęślą jaźń", since=text.run("caret_moveByLine", "ctrl+Home"))
	text.expect("blank", since=text.run("caret_moveByLine", "Down"))
	text.expect("é café grinning face emoji Tab", since=text.run("caret_moveByLine", "Down"))
	text.expect("space", since=text.run("caret_moveByCharacter", "Right"))
	text.expect("c", since=text.run("caret_moveByCharacter", "Right"))
	# Qt's own word movement stops at the emoji.
	word = "grinning face" if toolkit == "qt6" else "café"
	text.expect(word, since=text.run("caret_moveByWord", "ctrl+Right"))
	mark = text.desktop.mark()
	text.desktop.press("shift+Right")
	text.expect("… selected", since=mark)
	text.finish()


def test_sayAllReadsToTheEnd(desktop: DesktopSession, tmp_path: Path):
	text = TextSession(desktop, tmp_path / "text", "gtk3")
	text.focus("multi", "multi edit multi line…")
	text.run("caret_moveByLine", "ctrl+Home")
	mark = text.run("sayAll")
	text.expect("Zażółć gęślą jaźń…", "…ostatnia bez końca", since=mark, timeout=15)
	text.finish()


def test_passwordIsNeverHeardOrLogged(text: TextSession):
	# Its masking characters are spoken as NVDA's protected character.
	text.focus("password", "…star")
	mark = text.desktop.mark()
	text.desktop.typeText("sec")
	text.expect("star", "star", "star", since=mark)
	spoken = text.desktop.spokenSince(0)
	text.finish()
	assert not [s for s in spoken if "sec" in s], spoken
	log = (text.nvda.directory / "nvda.log").read_text(encoding="utf-8")
	assert not re.search(r"\bsec\b|'[sec]'", log), [
		line for line in log.splitlines() if re.search(r"\bsec\b|'[sec]'", line)
	]


def test_characterAfterLateCaretMove(desktop: DesktopSession, tmp_path: Path):
	text = TextSession(desktop, tmp_path / "text", "gtk3Delayed")
	desktop.press("End")
	for arrow, expected in (
		("Left", "c"),
		("Left", "e"),
		("Right", "c"),
		("Right", "blank"),
		("Right", "blank"),
	):
		mark = text.run("caret_moveByCharacter", arrow)
		text.expect(expected, since=mark)
		assert [s for s in desktop.spokenSince(mark) if s.strip()] == [expected]
	text.finish()


@pytest.mark.parametrize(
	("arrows", "gap", "offset"),
	[
		(("Left", "Left"), 0.06, 17),
		(("Left",) * 6, 0.033, 13),
		# The first arrow has nowhere to go, so the only notification is for the second
		(("Right", "Left"), 0.06, 18),
	],
)
def test_characterAfterQuickLateCaretMoves(
	desktop: DesktopSession,
	tmp_path: Path,
	arrows: tuple[str, ...],
	gap: float,
	offset: int,
):
	"""After quick arrows in a field that acts on each late, the last character spoken is the one at
	the caret once it settles, not one it passed or left."""
	text = TextSession(desktop, tmp_path / "text", "gtk3Delayed")
	entry = textSession._named(textSession.WINDOW_TITLE, "entry")
	Atspi = desktopSession._atspi()
	for _ in range(3):
		desktop.press("End")
		time.sleep(1.0)
		mark = desktop.mark()
		desktop.press(*arrows, gap=gap)
		# Past every landing and the last read
		time.sleep(1.5)
		assert Atspi.Text.get_caret_offset(entry) == offset
		settled = Atspi.Text.get_text(entry, offset, offset + 1)
		heard = [s.strip() for s in desktop.spokenSince(mark) if s.strip()]
		assert heard and heard[-1] == settled, (settled, heard)
		assert len(heard) <= len(arrows), heard
	text.finish()
