"""Speech for word movement in AT-SPI editors."""

import eventHandler
import speech
import textInfos
from controlTypes import OutputReason
from scriptHandler import isScriptWaiting, willSayAllResume

from .textInfo import _isPathPunctuation, _isPunctuationRun


class WordMovement:
	"""Keep a caret stop on trailing punctuation from reading the attached word again."""

	def _caretScriptPostMovedHelper(self, speakUnit, gesture, info=None) -> None:
		if (
			speakUnit == textInfos.UNIT_WORD
			and info is not None
			and getattr(gesture, "mainKeyName", None) in ("leftArrow", "rightArrow")
			and not self.isProtected
		):
			punctuation = _punctuationAtCaret(info)
			if punctuation is not None:
				super()._caretScriptPostMovedHelper(None, gesture, info)
				_speakWord(punctuation, gesture)
				return
		super()._caretScriptPostMovedHelper(speakUnit, gesture, info)


class EndOfWordMovement(WordMovement):
	"""A field whose Control+Right stops at the end of the word it moves over on Linux (Gecko,
	Chromium/Electron, and GTK), where on Windows it stops at the start of the next word; Control+Left
	stops at the start of a word on both. NVDA reads the word the caret comes to, which on Windows is
	the one Control+Right moved onto; here it is the word the caret passed, after Control+Right as
	before it. Without this, moving over the last word of a line lands past its end and speaks "blank"
	instead of the word (issue #66), and at the end of "isn" of "isn't" in Firefox the word at the
	caret is already "t".
	"""

	#: Where a caret script last left the caret, until the text changes or a character is typed.
	_lastWordMovementCaret: textInfos.TextInfo | None = None

	def event_gainFocus(self) -> None:
		self._lastWordMovementCaret = None
		super().event_gainFocus()

	def event_typedCharacter(self, ch: str) -> None:
		self._lastWordMovementCaret = None
		super().event_typedCharacter(ch=ch)

	def event_textChange(self) -> None:
		self._lastWordMovementCaret = None
		super().event_textChange()

	def _caretScriptPostMovedHelper(self, speakUnit, gesture, info=None) -> None:
		# The upstream helper can expand info to the word it speaks.
		self._lastWordMovementCaret = info.copy() if info is not None else None
		super()._caretScriptPostMovedHelper(speakUnit, gesture, info)

	def _caretMovementScriptHelper(self, gesture, unit) -> None:
		if unit != textInfos.UNIT_WORD:
			super()._caretMovementScriptHelper(gesture, unit)
			return
		try:
			before = self.makeTextInfo(textInfos.POSITION_CARET)
		except (RuntimeError, NotImplementedError, LookupError):
			gesture.send()
			return
		bookmark = before.bookmark
		gesture.send()
		moved, info = self._hasCaretMoved(bookmark)
		if not moved and self.shouldFireCaretMovementFailedEvents:
			eventHandler.executeEvent("caretMovementFailed", self, gesture=gesture)
		# On Linux the arrow key reaches the application in parallel with NVDA, so the caret may
		# already have moved before `before` was read (in MonacoEditor, GTK, Chromium, or Gecko);
		# compare against the last caret position seen by a caret script when _hasCaretMoved sees no move.
		previous = before
		alreadyMoved = False
		lastCaret = self._lastWordMovementCaret
		if info is not None and lastCaret is not None:
			try:
				current = info.bookmark
				if current == bookmark and current != lastCaret.bookmark:
					previous = lastCaret
					alreadyMoved = True
			except (RuntimeError, NotImplementedError):
				alreadyMoved = False
		passed = (
			_wordPassed(info)
			if (moved or alreadyMoved) and info is not None and _forward(gesture, before, info)
			else None
		)
		if passed is None:
			self._caretScriptPostMovedHelper(unit, gesture, info)
			return
		# The review cursor and braille follow the caret; the word passed is spoken.
		self._caretScriptPostMovedHelper(None, gesture, info)
		punctuation = None if self.isProtected else _punctuationPassed(previous, info, passed)
		_speakWord(passed if punctuation is None else punctuation, gesture)


#: Backwards-compatible alias for earlier callers.
GeckoWordMovement = EndOfWordMovement


def _speakWord(info: textInfos.TextInfo, gesture) -> None:
	if not isScriptWaiting() and not willSayAllResume(gesture):
		speech.speakTextInfo(info, unit=textInfos.UNIT_WORD, reason=OutputReason.CARET)


def _punctuationAtCaret(caret: textInfos.TextInfo) -> textInfos.TextInfo | None:
	character = caret.copy()
	character.expand(textInfos.UNIT_CHARACTER)
	char = character.text
	if not char or not _isPathPunctuation(char[0]):
		return None
	word = caret.copy()
	word.expand(textInfos.UNIT_WORD)
	if word.compareEndPoints(character, "startToStart") < 0:
		word.setEndPoint(character, "startToStart")
		if _onlyPunctuation(word.text):
			return character
	return None


def _punctuationPassed(
	previous: textInfos.TextInfo,
	caret: textInfos.TextInfo,
	word: textInfos.TextInfo,
) -> textInfos.TextInfo | None:
	# A forward move from inside a word may cross just its trailing punctuation, for example
	# moving from before the final period to the end of a GTK text field.
	if not (
		previous.compareEndPoints(word, "startToStart") > 0
		and previous.compareEndPoints(caret, "startToStart") < 0
	):
		return None
	crossed = previous.copy()
	crossed.setEndPoint(caret, "endToStart")
	if _onlyPunctuation(crossed.text):
		return crossed
	return None


def _onlyPunctuation(text: str) -> bool:
	text = text.rstrip()
	return bool(text) and _isPathPunctuation(text[0]) and all(_isPunctuationRun(ch) for ch in text)


def _wordPassed(caret: textInfos.TextInfo) -> textInfos.TextInfo | None:
	"""The word holding the character before caret, which a forward word move has passed; None when that
	character is a space or ends a line, as when the caret has moved onto a line or past spaces to the
	start of a word, where the word at the caret is the one to read."""
	before = caret.copy()
	before.collapse()
	if before.move(textInfos.UNIT_CHARACTER, -1) == 0:
		return None
	before.expand(textInfos.UNIT_CHARACTER)
	if not before.text or before.text.isspace():
		return None
	before.expand(textInfos.UNIT_WORD)
	return before


def _forward(gesture, before: textInfos.TextInfo, after: textInfos.TextInfo) -> bool:
	"""Whether the word move went forward. The key reaches Firefox as it reaches NVDA, so the caret has
	often moved already when the script reads where it was: where it was and where it is are the same
	then, and the key tells, Control+Right being forward."""
	moved = after.compareEndPoints(before, "startToStart")
	if moved:
		return moved > 0
	return getattr(gesture, "mainKeyName", None) == "rightArrow"
