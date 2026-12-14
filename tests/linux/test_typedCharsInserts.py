"""Typed characters spoken from the inserts that come of them: an insert that comes late, or a second
time, and one of a character a dead key put its accent on.

An application busy with what the key before did, as a GTK window that refilters a list of every album
on each key is, inserts a character well after TYPING_WINDOW, often after the next key, a Backspace or
a Tab, has gone down; the character went unspoken. And the first character typed into a Chromium
editor was spoken twice: by the fallback, as nothing had yet told that the editor reports its inserts,
and again by the insert, which Chromium sends late. Both are from a user's log.

A dead key, as the caron of the Czech layout, types nothing by itself; the key after it types its
letter with the accent on it, as ť after t. The key tells only its own letter, and a terminal's
insert had to be that letter to be spoken, so ť and š typed that way never were. Typed first at a
prompt, VTE inserts the blanks the prompt ends in together with the character, as "\xa0 ť".

	nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_typedCharsInserts.py
"""

from pathlib import Path

import harness

PRELUDE = r"""
import time
import types
import NVDAHelper  # noqa: F401
import languageHandler

languageHandler.setLanguage("en")
import api
import config
import controlTypes
import eventHandler
from config.configFlags import TypingEcho
from linuxPlatform import inputHook
from linuxPlatform.atspi import handler as atspiHandler
from linuxPlatform.atspi import typedChars
from linuxPlatform.atspi.client import Node

spoken = []
eventHandler.executeEvent = lambda name, obj, **kw: spoken.append(kw.get("ch"))
typedChars._queueEcho = lambda interrupt, speak: speak()
typedChars._layoutCheck = None
typedChars._layoutUsesInputMethod = lambda: False
# The focus, an editable text field unless FOCUS names a terminal, whose typed characters are echoed.
TERMINAL = FOCUS == "terminal"
atspiHandler.client = lambda: types.SimpleNamespace(role=lambda node: "terminal" if TERMINAL else "text")
config.conf = {
	"keyboard": {
		"speakTypedCharacters": (TypingEcho.ALWAYS if TERMINAL else TypingEcho.EDIT_CONTROLS).value,
		"speakTypedWords": TypingEcho.OFF.value,
		"speechInterruptForCharacters": False,
	},
}
api.isTypingProtected = lambda: False
VK_BACK = 0x08
VK_TAB = 0x09
focus = types.SimpleNamespace(
	node=Node(":1.9", "/terminal", None) if TERMINAL else Node(":1.7", "/entry", None),
	role=controlTypes.Role.TERMINAL if TERMINAL else controlTypes.Role.EDITABLETEXT,
	atspiRole="terminal" if TERMINAL else "text",
	atspiStates=set(),
	states=set() if TERMINAL else {controlTypes.State.EDITABLE},
	isProtected=False,
	toolkit="gtk",
	echoesDeletion=False,
)
api.getFocusObject = lambda: focus
eventHandler.lastQueuedFocusObject = focus
last = [None]
inputHook.lastKeyDown = lambda: last[0]


# A key that went down ago seconds before now, typing text, or typing nothing: the letter of its key,
# not the accent a dead key adds.
def press(text, ago=0.0, vkCode=0x41):
	key = types.SimpleNamespace(
		text=text, time=time.monotonic() - ago, typing=bool(text), reachedApplication=True, vkCode=vkCode
	)
	inputHook.deliveringKey = lambda: key
	typedChars._noteTypingKey(True)
	last[0] = key
	return key


def insert(text):
	typedChars.handleTextChange(focus, "insert", 0, len(text), text)


def replace(removed, inserted):
	typedChars.handleTextChange(focus, "delete", 0, len(removed), removed)
	typedChars.handleTextChange(focus, "insert", 0, len(inserted), inserted)
"""


def _run(tmp_path: Path, body: str, focus: str = "entry") -> list:
	done = harness.runChild(tmp_path, f"FOCUS = {focus!r}\n" + PRELUDE + body, timeout=60)
	done.assertClean()
	return done.value


def test_insertAfterBackspaceIsStillTheKeys(tmp_path: Path):
	"""'0', then 't' whose insert comes 0.85 s later, after Backspace has gone down: both are spoken,
	each once."""
	value = _run(
		tmp_path,
		r"""
press("0", ago=1.2)
insert("0")
press("t", ago=0.85)
press("", ago=0.05, vkCode=VK_BACK)
insert("t")
insert("t")
result = spoken
""",
	)
	assert value == ["0", "t"]


def test_insertsAfterTabEachFindTheirKey(tmp_path: Path):
	"""Two keys typed, then Tab, before the busy application inserted either: each insert is the
	character of the key that typed it, in order."""
	value = _run(
		tmp_path,
		r"""
press("x", ago=0.6)
press("h", ago=0.4)
press("", ago=0.2, vkCode=VK_TAB)
insert("x")
insert("h")
result = spoken
""",
	)
	assert value == ["x", "h"]


def test_typingFastPairsEachInsertWithItsKey(tmp_path: Path):
	"""'a' and 'b' typed fast: the insert of 'a' comes once 'b' has gone down, and 'b' is still spoken
	when its own insert comes."""
	value = _run(
		tmp_path,
		r"""
press("a", ago=0.1)
press("b", ago=0.0)
insert("a")
insert("b")
result = spoken
""",
	)
	assert value == ["a", "b"]


def test_fallbackThenInsertSpeaksOnce(tmp_path: Path):
	"""The fallback speaks the first character typed into an editor not yet known to report its
	inserts; the insert that follows, late, is not spoken again, and the next character is spoken by
	its insert, the fallback leaving the editor alone."""
	value = _run(
		tmp_path,
		r"""
key = press("d", ago=0.1)
typedChars._fallbackEcho(key)
insert("d")
knows = focus.node.key in typedChars._textChangeNodes
press("u", ago=0.0)
insert("u")
result = [spoken, knows]
""",
	)
	assert value == [["d", "u"], True]


def test_applicationsOwnInsertIsNotSpoken(tmp_path: Path):
	"""An insert no key typed, after a Backspace, and one of a key typed longer ago than the late window,
	are not spoken."""
	value = _run(
		tmp_path,
		r"""
press("q", ago=typedChars.LATE_TYPING_WINDOW + 0.5)
press("", ago=0.05, vkCode=VK_BACK)
insert("q")
insert("z")
result = spoken
""",
	)
	assert value == []


def test_accentedLetterOfTheKeyIsSpoken(tmp_path: Path):
	"""ť after t, Š after S, á after a: each is spoken as the character typed."""
	value = _run(
		tmp_path,
		r"""
for letter, typed in (("t", "ť"), ("S", "Š"), ("a", "á")):
	press(letter)
	insert(typed)
result = spoken
""",
		focus="terminal",
	)
	assert value == ["ť", "Š", "á"]


def test_accentedLetterFirstAtAPrompt(tmp_path: Path):
	"""Typed first at a prompt, the insert carries the prompt's blanks before it: the character alone
	is spoken, as a plain letter there is."""
	value = _run(
		tmp_path,
		r"""
press("t")
insert("\xa0 ť")
press("t")
insert("\xa0 t")
result = spoken
""",
		focus="terminal",
	)
	assert value == ["ť", "t"]


def test_accentedLetterInAChangedLine(tmp_path: Path):
	"""VTE reports a changed line as what it removed and what replaced it: the accented letter added to
	it is spoken."""
	value = _run(
		tmp_path,
		r"""
press("s")
replace("$ ab", "$ abš")
result = spoken
""",
		focus="terminal",
	)
	assert value == ["š"]


def test_otherAccentedTextIsNotSpoken(tmp_path: Path):
	"""What the key did not type is not spoken: another letter with an accent, the key's letter in the
	other case, the accent and the letter both inserted, or the character after other text."""
	value = _run(
		tmp_path,
		r"""
for letter, typed in (("s", "ť"), ("t", "Ť"), ("š", "´š"), ("t", "x ť"), ("t", "ťt")):
	press(letter)
	insert(typed)
result = spoken
""",
		focus="terminal",
	)
	assert value == []
