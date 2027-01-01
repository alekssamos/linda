# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2006-2026 NV Access Limited, Bill Dengler, Leonard de Ruijter, Cyrille Bougot
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""App module for LibreOffice (``soffice.bin``) over AT-SPI on Linux."""

import time

import api
import appModuleHandler
import config
import eventHandler
import speech
import textInfos
from config.configFlags import OutputMode
from controlTypes import OutputReason, Role, State, TextPosition
from linuxPlatform.atspi import client as atspiClient
from linuxPlatform.atspi import handler
from linuxPlatform.atspi.client import Node, NodeGone
from locationHelper import RectLTWH
from NVDAObjects import NVDAObject
from NVDAObjects.AtSpi import AtSpi, _client
from NVDAObjects.behaviors import EditableTextBase
from scriptHandler import script

#: How long ``script_changeTextFormatting`` waits for LibreOffice to update attributes after a shortcut.
_FORMAT_POLL_TIMEOUT = 0.15
_FORMAT_POLL_INTERVAL = 0.02
#: Children visited at most when reading text inside an Impress slide shape.
_SHAPE_CHILD_LIMIT = 32
#: AT-SPI roles treated as static text runs when walking children of a slide shape.
_SHAPE_TEXT_ROLES = frozenset({"paragraph", "heading", "list item", "static", "label"})

#: Mapping from formatting shortcut main key (lower-cased) to the FormatField key it changes.
_SHORTCUT_FORMAT_ATTR: dict[str, str] = {
	"b": "bold",
	"i": "italic",
	"u": "underline",
	"d": "underline",
	"p": "text-position",
	"l": "text-align",
	"e": "text-align",
	"r": "text-align",
	"j": "text-align",
	"[": "font-size",
	"]": "font-size",
}


def _formattingConfig() -> dict[str, object]:
	"""Document formatting configuration with every attribute enabled for change announcements."""
	fmt = config.conf["documentFormatting"].copy()
	fmt["fontAttributeReporting"] = OutputMode.SPEECH
	fmt["reportFontName"] = True
	fmt["reportFontSize"] = True
	fmt["reportStyle"] = True
	fmt["reportColor"] = True
	fmt["reportSuperscriptsAndSubscripts"] = True
	fmt["reportAlignment"] = True
	fmt["reportHeadings"] = True
	return fmt


def _flattenSpeech(sequence) -> list[object]:
	out: list[object] = []
	for item in sequence:
		if isinstance(item, list):
			out.extend(item)
		else:
			out.append(item)
	return out


def _childParagraphText(root: Node, limit: int = _SHAPE_CHILD_LIMIT) -> str | None:
	"""Text inside an Impress slide shape or text box collected from its descendant paragraphs."""
	c = _client()
	lines: list[str] = []
	try:
		stack: list[tuple[Node, int]] = [(child, 1) for child in reversed(c.children(root)[:limit])]
	except NodeGone:
		return None
	visited = 0
	while stack and visited < limit:
		node, depth = stack.pop()
		visited += 1
		try:
			ifaces = c.interfaces(node)
			text = c.text(node).strip() if "Text" in ifaces else ""
			if text:
				lines.append(text)
				continue
			name = c.name(node).strip()
			if name and c.role(node) in _SHAPE_TEXT_ROLES:
				lines.append(name)
			elif depth < 2:
				for child in reversed(c.children(node)[:limit]):
					stack.append((child, depth + 1))
		except NodeGone:
			continue
	return "\n".join(lines) if lines else None


class LibreOfficeText(NVDAObject):
	"""Editable text in LibreOffice with formatting shortcut announcements (issue #148)."""

	#: The format, role and heading level at the caret when it last moved, or None before it has.
	_lastCaretFormat: tuple[textInfos.FormatField, Role, int | None] | None = None

	def _snapshotCaretFormat(
		self,
		formatConfig: dict[str, object] | None = None,
	) -> tuple[textInfos.FormatField, Role, int | None]:
		cfg = formatConfig if formatConfig is not None else _formattingConfig()
		field = textInfos.FormatField()
		try:
			info = self.makeTextInfo(textInfos.POSITION_CARET)
		except (RuntimeError, NotImplementedError, LookupError):
			try:
				info = self.makeTextInfo(textInfos.POSITION_FIRST)
			except (RuntimeError, NotImplementedError, LookupError):
				info = None
		if info is not None:
			try:
				info.expand(textInfos.UNIT_CHARACTER)
				for item in info.getTextWithFields(cfg):
					if isinstance(item, textInfos.FieldCommand) and item.command == "formatChange":
						if isinstance(item.field, textInfos.FormatField):
							field = textInfos.FormatField(item.field)
						break
				else:
					f, _ = info._getFormatFieldAndOffsets(
						info._startOffset,
						cfg,
						calculateOffsets=False,
					)
					field = textInfos.FormatField(f)
			except (RuntimeError, NotImplementedError, LookupError):
				pass
		role = self.role
		level = self.positionInfo.get("level") if role == Role.HEADING else None
		return (field, role, level)

	def event_gainFocus(self) -> None:
		self._lastCaretFormat = self._snapshotCaretFormat()
		super().event_gainFocus()

	def event_caret(self) -> None:
		self._lastCaretFormat = self._snapshotCaretFormat()
		super().event_caret()

	def _fallbackCacheForShortcut(
		self,
		gesture,
		afterField: textInfos.FormatField,
		afterRole: Role,
		afterLevel: int | None,
	) -> tuple[textInfos.FormatField, Role, int | None]:
		mainKey = (getattr(gesture, "mainKeyName", "") or "").lower()
		mods = {str(m).lower() for m in getattr(gesture, "modifierNames", ())}
		if mainKey in ("1", "2", "3", "4", "5") and afterRole == Role.HEADING:
			return (afterField, Role.PARAGRAPH, None)
		if mainKey == "0" and afterRole == Role.PARAGRAPH:
			return (afterField, Role.HEADING, 1)
		if mainKey == "b" and "shift" in mods:
			attr = "text-position"
		else:
			attr = _SHORTCUT_FORMAT_ATTR.get(mainKey)
		if not attr:
			return (afterField, afterRole, afterLevel)
		cache = textInfos.FormatField(afterField)
		if attr in ("bold", "italic", "underline"):
			cache[attr] = not bool(afterField.get(attr))
		elif attr == "text-position":
			curPos = afterField.get("text-position", TextPosition.UNDEFINED)
			if curPos in (TextPosition.SUPERSCRIPT, TextPosition.SUBSCRIPT):
				cache[attr] = TextPosition.BASELINE
			else:
				cache[attr] = TextPosition.SUPERSCRIPT if mainKey == "p" else TextPosition.SUBSCRIPT
				if curPos == TextPosition.UNDEFINED:
					afterField[attr] = TextPosition.BASELINE
		elif attr in ("text-align", "font-size"):
			cache.pop(attr, None)
		return (cache, afterRole, afterLevel)

	@script(
		gestures=[
			"kb:control+b",
			"kb:control+i",
			"kb:control+u",
			"kb:control+d",
			"kb:control+shift+p",
			"kb:control+shift+b",
			"kb:control+l",
			"kb:control+e",
			"kb:control+r",
			"kb:control+j",
			"kb:control+0",
			"kb:control+1",
			"kb:control+2",
			"kb:control+3",
			"kb:control+4",
			"kb:control+5",
			"kb:control+[",
			"kb:control+]",
		],
	)
	def script_changeTextFormatting(self, gesture) -> None:
		"""Pass a formatting shortcut to LibreOffice and announce the resulting change."""
		fmtConfig = _formattingConfig()
		before = self._snapshotCaretFormat(fmtConfig)
		lastKnown = self._lastCaretFormat
		gesture.send()
		deadline = time.monotonic() + _FORMAT_POLL_TIMEOUT
		self.invalidateCache()
		after = self._snapshotCaretFormat(fmtConfig)
		while after == before and time.monotonic() < deadline:
			time.sleep(_FORMAT_POLL_INTERVAL)
			self.invalidateCache()
			after = self._snapshotCaretFormat(fmtConfig)
		if after == before and lastKnown is not None and lastKnown != after:
			before = lastKnown
		self._lastCaretFormat = after

		beforeField, beforeRole, beforeLevel = before
		afterField, afterRole, afterLevel = after
		if before == after:
			beforeField, beforeRole, beforeLevel = self._fallbackCacheForShortcut(
				gesture,
				afterField,
				afterRole,
				afterLevel,
			)

		sequence: list[object] = []
		if (afterRole, afterLevel) != (beforeRole, beforeLevel):
			if afterRole == Role.HEADING:
				sequence.extend(
					speech.getObjectPropertiesSpeech(
						self,
						reason=OutputReason.FOCUS,
						role=True,
						positionInfo_level=True,
					),
				)
			elif afterRole == Role.PARAGRAPH:
				sequence.append(Role.PARAGRAPH.displayString)
		sequence.extend(
			speech.getFormatFieldSpeech(
				textInfos.FormatField(afterField),
				attrsCache=beforeField,
				formatConfig=fmtConfig,
			),
		)
		if sequence:
			speech.speak(sequence)


class LibreOfficeParagraph(LibreOfficeText):
	"""A paragraph, heading, or block quote in LibreOffice Writer (issue #147):

	Speaks the line at the caret on focus (plus role/level only on headings and block quotes),
	omits redundant multiline chatter, and avoids repeating the old paragraph when crossing into
	another paragraph.
	"""

	def _get_states(self) -> set[State]:
		states = super().states
		states.discard(State.MULTILINE)
		return states

	def reportFocus(self) -> None:
		speech.getObjectPropertiesSpeech(self, reason=OutputReason.ONLYCACHE)
		sequence: list[object] = []
		if self.role == Role.HEADING:
			sequence.extend(
				speech.getObjectPropertiesSpeech(
					self,
					reason=OutputReason.FOCUS,
					role=True,
					positionInfo_level=True,
				),
			)
		elif self.role == Role.BLOCKQUOTE:
			sequence.extend(
				speech.getObjectPropertiesSpeech(
					self,
					reason=OutputReason.FOCUS,
					role=True,
				),
			)
		try:
			info = self.makeTextInfo(textInfos.POSITION_SELECTION)
		except (NotImplementedError, RuntimeError):
			try:
				info = self.makeTextInfo(textInfos.POSITION_FIRST)
			except (NotImplementedError, RuntimeError):
				info = None
		if info is not None:
			if not info.isCollapsed:
				sequence.extend(speech.getPreselectedTextSpeech(info.text))
			else:
				info.expand(textInfos.UNIT_LINE)
				sequence.extend(
					_flattenSpeech(
						speech.getTextInfoSpeech(
							info,
							unit=textInfos.UNIT_LINE,
							reason=OutputReason.CARET,
						),
					),
				)
		if sequence:
			speech.speak(sequence)

	def _hasCaretMoved(self, bookmark, retryInterval=0.01, timeout=None, origWord=None):
		if handler.isBlurred(self.node) or eventHandler.isPendingEvents("gainFocus"):
			return (False, None)
		try:
			self.makeTextInfo(textInfos.POSITION_CARET)
		except RuntimeError:
			return (False, None)
		return super()._hasCaretMoved(
			bookmark,
			retryInterval=retryInterval,
			timeout=timeout,
			origWord=origWord,
		)

	def _caretMovementScriptHelper(self, gesture, unit) -> None:
		try:
			info = self.makeTextInfo(textInfos.POSITION_CARET)
		except Exception:  # noqa: BLE001
			gesture.send()
			return
		bookmark = info.bookmark
		gesture.send()
		caretMoved, newInfo = self._hasCaretMoved(bookmark)
		if newInfo is None or handler.isBlurred(self.node) or eventHandler.isPendingEvents("gainFocus"):
			return
		if not caretMoved and self.shouldFireCaretMovementFailedEvents:
			eventHandler.executeEvent("caretMovementFailed", self, gesture=gesture)
		self._caretScriptPostMovedHelper(unit, gesture, newInfo)


class CalcCellOverlay(EditableTextBase, LibreOfficeText):
	"""In-place editing overlay for LibreOffice Calc spreadsheet cells (issue #149):

	Passes navigation keys straight through while moving across cells, and enables character/word
	caret reading and formatting announcements once inline editing is active.
	"""

	def _get_location(self) -> RectLTWH | None:
		if atspiClient.windowCoordinates():
			return AtSpi._get_location(self)
		c = _client()
		try:
			frame = c.topLevel(self.node)
			if frame is not None and frame != self.node:
				window = c.windowExtents(self.node)
				frameRect = c.extents(frame)
				if window is not None and frameRect is not None:
					# LibreOffice's AT-SPI SCREEN extents put descendants above their real place; its
					# WINDOW extents measured from the top-level frame's screen origin are accurate.
					return RectLTWH(
						frameRect[0] + window[0],
						frameRect[1] + window[1],
						window[2],
						window[3],
					)
		except NodeGone:
			pass
		return AtSpi._get_location(self)

	def initOverlayClass(self) -> None:
		# Enter commits the cell edit in Calc rather than inserting a newline inside it.
		pass

	def script_caret_newLine(self, gesture) -> None:
		gesture.send()

	def script_changeTextFormatting(self, gesture) -> None:
		if not self._isEditing:
			gesture.send()
			return
		super().script_changeTextFormatting(gesture)

	def _caretMovementScriptHelper(self, gesture, unit) -> None:
		if not self._isEditing:
			gesture.send()
			return
		super()._caretMovementScriptHelper(gesture, unit)

	def _caretMoveBySentenceHelper(self, gesture, direction: int) -> None:
		if not self._isEditing:
			gesture.send()
			return
		super()._caretMoveBySentenceHelper(gesture, direction)

	def _backspaceScriptHelper(self, unit, gesture) -> None:
		if not self._isEditing:
			gesture.send()
			return
		super()._backspaceScriptHelper(unit, gesture)

	def _deleteScriptHelper(self, unit, gesture) -> None:
		if not self._isEditing:
			gesture.send()
			return
		super()._deleteScriptHelper(unit, gesture)


class ImpressShape(NVDAObject):
	"""A shape, drawing frame, or text box on an Impress slide (issue #150)."""

	def _get_role(self) -> Role:
		raw = self.atspiRole
		if raw in ("shape", "drawing frame"):
			return Role.SHAPE
		if raw == "text frame":
			return Role.TEXTFRAME
		return super().role

	def _get_states(self) -> set[State]:
		states = super().states
		states.discard(State.EDITABLE)
		states.discard(State.MULTILINE)
		return states

	def _get__hasNavigableText(self) -> bool:
		return False

	def _get_value(self) -> str | None:
		childText = _childParagraphText(self.node)
		if childText:
			return childText
		return super().value


class AppModule(appModuleHandler.AppModule):
	def chooseNVDAObjectOverlayClasses(self, obj, clsList) -> None:
		if not isinstance(obj, AtSpi):
			return
		if obj._isSpreadsheetCell:
			clsList.insert(0, CalcCellOverlay)
		elif obj.atspiRole in ("shape", "drawing frame", "text frame") or (
			obj.atspiParentRole == "document presentation"
			and obj.role not in (Role.PARAGRAPH, Role.HEADING, Role.EDITABLETEXT, Role.TABLE, Role.TABLECELL)
		):
			clsList.insert(0, ImpressShape)
		elif "Text" in obj.atspiInterfaces and (
			"editable" in obj.atspiStates or obj.role == Role.EDITABLETEXT
		):
			if obj.role in (Role.PARAGRAPH, Role.HEADING, Role.BLOCKQUOTE):
				clsList.insert(0, LibreOfficeParagraph)
			else:
				clsList.insert(0, LibreOfficeText)

	def searchStatusBar(self, obj: NVDAObject, max_depth: int = 5) -> NVDAObject | None:
		"""Searches for and returns the status bar object among *obj*'s descendants."""
		if obj.role == Role.STATUSBAR:
			return obj
		if max_depth < 1 or obj.role not in {
			Role.DIALOG,
			Role.FRAME,
			Role.OPTIONPANE,
			Role.ROOTPANE,
			Role.WINDOW,
		}:
			return None
		for child in obj.children:
			if (statusBar := self.searchStatusBar(child, max_depth - 1)) is not None:
				return statusBar
		return None

	def _get_statusBar(self) -> NVDAObject | None:
		return self.searchStatusBar(api.getForegroundObject())

	def getStatusBarText(self, obj: NVDAObject) -> str:
		parts = [child.name or child.value for child in obj.children if child.name or child.value]
		return " ".join(part for part in parts if part)
