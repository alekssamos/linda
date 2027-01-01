"""Caret navigation in read-only Qt multiline text controls."""

import textInfos
from baseObject import ScriptableObject
from speech import sayAll


class QtReadOnlyText(ScriptableObject):
	"""Qt permits AT-SPI caret movement even when navigation keys only scroll."""

	def _moveQtCaret(self, gesture, unit, direction=None, position=None, lineEnd=False):
		try:
			info = self.makeTextInfo(position or textInfos.POSITION_CARET)
			if direction is not None:
				if unit == textInfos.UNIT_LINE and direction < 0:
					# Moving back one unit from inside a line only reaches the start of that line.
					info.expand(textInfos.UNIT_LINE)
					info.collapse()
				info.move(unit, direction)
			elif position is None:
				info.expand(textInfos.UNIT_LINE)
				info.collapse(end=lineEnd)
				if lineEnd:
					info.move(textInfos.UNIT_CHARACTER, -1)
			info.updateCaret()
			info = self.makeTextInfo(textInfos.POSITION_CARET)
		except (RuntimeError, NotImplementedError, LookupError):
			gesture.send()
			return
		self._caretScriptPostMovedHelper(unit, gesture, info)

	def script_qtPreviousCharacter(self, gesture):
		self._moveQtCaret(gesture, textInfos.UNIT_CHARACTER, -1)

	def script_qtNextCharacter(self, gesture):
		self._moveQtCaret(gesture, textInfos.UNIT_CHARACTER, 1)

	def script_qtPreviousWord(self, gesture):
		self._moveQtCaret(gesture, textInfos.UNIT_WORD, -1)

	def script_qtNextWord(self, gesture):
		self._moveQtCaret(gesture, textInfos.UNIT_WORD, 1)

	def script_qtPreviousLine(self, gesture):
		self._moveQtCaret(gesture, textInfos.UNIT_LINE, -1)

	script_qtPreviousLine.resumeSayAllMode = sayAll.CURSOR.CARET

	def script_qtNextLine(self, gesture):
		self._moveQtCaret(gesture, textInfos.UNIT_LINE, 1)

	script_qtNextLine.resumeSayAllMode = sayAll.CURSOR.CARET

	def script_qtHome(self, gesture):
		self._moveQtCaret(gesture, textInfos.UNIT_CHARACTER)

	def script_qtEnd(self, gesture):
		self._moveQtCaret(gesture, textInfos.UNIT_CHARACTER, lineEnd=True)

	def script_qtTop(self, gesture):
		self._moveQtCaret(gesture, textInfos.UNIT_LINE, position=textInfos.POSITION_FIRST)

	def script_qtBottom(self, gesture):
		self._moveQtCaret(gesture, textInfos.UNIT_LINE, position=textInfos.POSITION_LAST)

	__gestures = {  # noqa: RUF012
		"kb:leftArrow": "qtPreviousCharacter",
		"kb:rightArrow": "qtNextCharacter",
		"kb:control+leftArrow": "qtPreviousWord",
		"kb:control+rightArrow": "qtNextWord",
		"kb:upArrow": "qtPreviousLine",
		"kb:downArrow": "qtNextLine",
		"kb:home": "qtHome",
		"kb:end": "qtEnd",
		"kb:control+home": "qtTop",
		"kb:control+end": "qtBottom",
	}
