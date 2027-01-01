# A part of NonVisual Desktop Access (NVDA)
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.
# Copyright (C) 2012-2024 Mesar Hameed, NV Access Limited, Leonard de Ruijter, Rui Fontes, Cyrille Bougot

"""App module for Poedit 3.6+ over AT-SPI on Linux.

Poedit's entry table marks untranslated, previous-source, warning and fuzzy/needs-work entries with
an icon whose accessible cell has no name. As NVDA's Windows app module does, such entries have their
name prefixed with ``* `` (shown on the braille display), and focusing one plays its status beep:
untranslated, previous source text, translation issue or needs work. The editor's notes, comment,
previous source text and translation issue can also be read with commands, which present them in
browse mode when pressed twice.
"""

from dataclasses import dataclass
from enum import Enum

import api
import appModuleHandler
import tones
import ui
from linuxPlatform.atspi.client import Node, NodeGone
from NVDAObjects.AtSpi import AtSpi, TableRowItem, _client
from scriptHandler import getLastScriptRepeatCount, script

LEFT_TO_RIGHT_EMBEDDING = "\u202a"
"""Character often found in translator comments."""

# Translators: The name of a category of NVDA commands.
SCRCAT_POEDIT = _("Poedit")

#: Length of a status beep in milliseconds, as on Windows.
BEEP_LENGTH_MS = 50
#: Top-level roles whose subtree is searched for the Needs Work toggle.
_TOP_LEVEL_ROLES = frozenset({"frame", "dialog", "window"})
#: Maximum ancestors to walk from the entry table to its window.
_ANCESTOR_LIMIT = 32
#: Maximum nodes to visit while looking for the Needs Work toggle in a window.
_SEARCH_LIMIT = 400
#: Child indices of the contents in Poedit's editor sidebar (Suggestions, previous source, notes, comment).
_SIDEBAR_PREVIOUS_SOURCE_INDEX = 5
_SIDEBAR_NOTES_INDEX = 8
_SIDEBAR_COMMENT_INDEX = 11


class _EntryStatus(Enum):
	"""Translation states Poedit reports in its entry table, with their beep and attention mark."""

	TRANSLATED = (None, False)
	UNTRANSLATED = (440, True)
	PREVIOUS_SOURCE = (495, True)
	TRANSLATION_ISSUE = (550, True)
	NEEDS_WORK = (660, True)

	def __init__(self, beepHz: int | None, needsAttention: bool) -> None:
		self.beepHz = beepHz
		self.needsAttention = needsAttention


@dataclass(frozen=True)
class _EditorControls:
	"""The editor controls of a Poedit window, found relative to its Needs Work toggle."""

	needsWorkButton: Node
	editorPanel: Node
	sidebar: Node | None


def _entryName(name: str, status: _EntryStatus) -> str:
	if name and status.needsAttention:
		return f"* {name}"
	return name


class PoeditEntry(TableRowItem):
	"""A row of Poedit's entry table, reporting its translation state when focused."""

	appModule: "AppModule"
	_entryStatus: _EntryStatus | None = None

	def _get_name(self) -> str:
		name = super().name
		if not name:
			return name
		status = self._entryStatus
		if status is None:
			status = self.appModule.entryStatus(self)
		return _entryName(name, status)

	def reportFocus(self) -> None:
		self.invalidateCache()
		self._entryStatus = self.appModule.entryStatus(self)
		super().reportFocus()
		if (pitch := self._entryStatus.beepHz) is not None:
			tones.beep(pitch, BEEP_LENGTH_MS)


class AppModule(appModuleHandler.AppModule):
	def __init__(self, *args, **kwargs) -> None:
		super().__init__(*args, **kwargs)
		self._controlsByTable: dict[Node, _EditorControls] = {}

	def chooseNVDAObjectOverlayClasses(self, obj, clsList) -> None:
		if TableRowItem in clsList:
			clsList.insert(0, PoeditEntry)

	@staticmethod
	def _findShowingToggleButton(root: Node) -> Node | None:
		c = _client()
		stack = [root]
		visited = 0
		try:
			while stack and visited < _SEARCH_LIMIT:
				node = stack.pop()
				visited += 1
				states = c.states(node)
				if c.role(node) == "toggle button" and "showing" in states:
					return node
				if node != root and "showing" not in states:
					continue
				stack.extend(reversed(c.children(node)))
		except NodeGone:
			pass
		return None

	@staticmethod
	def _controlsFromButton(button: Node) -> _EditorControls | None:
		c = _client()
		try:
			editorPanel = c.parent(button)
			if editorPanel is None:
				return None
			split = c.parent(editorPanel)
			container = c.parent(split) if split is not None else None
			sidebar = None
			if split is not None and container is not None:
				for sibling in c.children(container):
					if sibling != split and c.role(sibling) == "panel":
						sidebar = sibling
						break
		except NodeGone:
			return None
		return _EditorControls(button, editorPanel, sidebar)

	def _entryControls(self, table: Node) -> _EditorControls | None:
		if (controls := self._controlsByTable.get(table)) is not None:
			return controls
		c = _client()
		try:
			root = table
			for _ in range(_ANCESTOR_LIMIT):
				parent = c.parent(root)
				if parent is None:
					break
				role = c.role(parent)
				root = parent
				if role in _TOP_LEVEL_ROLES or role == "application":
					break
			button = self._findShowingToggleButton(root)
			if button is None:
				return None
			controls = self._controlsFromButton(button)
		except NodeGone:
			return None
		if controls is not None:
			self._controlsByTable[table] = controls
		return controls

	def _currentControls(self) -> _EditorControls | None:
		# A command can run in another window without a row focus event in between.
		# Use its own editor even when the previous window's controls are still showing.
		foreground = api.getForegroundObject()
		if not isinstance(foreground, AtSpi) or foreground.appModule is not self:
			return None
		button = self._findShowingToggleButton(foreground.node)
		return self._controlsFromButton(button) if button is not None else None

	@staticmethod
	def _labelText(node: Node) -> str:
		c = _client()
		try:
			text = c.name(node) or c.description(node)
		except NodeGone:
			return ""
		return text.replace(LEFT_TO_RIGHT_EMBEDDING, "")

	def _sidebarText(self, sidebar: Node | None, index: int) -> str | None:
		if sidebar is None:
			return None
		c = _client()
		try:
			children = c.children(sidebar)
			if len(children) <= index:
				return None
			node = children[index]
			if "showing" not in c.states(node):
				return None
		except NodeGone:
			return None
		return self._labelText(node)

	@staticmethod
	def _translationIssueText(editorPanel: Node) -> str | None:
		c = _client()
		try:
			children = c.children(editorPanel)
		except NodeGone:
			return None
		for child in children:
			try:
				if c.role(child) != "panel" or "showing" not in c.states(child):
					continue
				if text := c.description(child).strip():
					return text.replace(LEFT_TO_RIGHT_EMBEDDING, "")
			except NodeGone:
				continue
		return None

	def entryStatus(self, entry: PoeditEntry) -> _EntryStatus:
		rowTable = entry._rowTable
		if rowTable is None:
			return _EntryStatus.TRANSLATED
		table, _tableRole, columns = rowTable
		if columns < 2:
			return _EntryStatus.TRANSLATED
		c = _client()
		try:
			row, _column = c.cellPosition(entry.node)
			translationCell = c.cellAt(table, row, columns - 1)
			if translationCell is None:
				return _EntryStatus.TRANSLATED
			translation = entry._cellText(translationCell)
			if not translation.strip():
				return _EntryStatus.UNTRANSLATED
			controls = self._entryControls(table)
			if controls is None:
				return _EntryStatus.TRANSLATED
			if self._sidebarText(controls.sidebar, _SIDEBAR_PREVIOUS_SOURCE_INDEX) is not None:
				return _EntryStatus.PREVIOUS_SOURCE
			if self._translationIssueText(controls.editorPanel) is not None:
				return _EntryStatus.TRANSLATION_ISSUE
			if "checked" in c.states(controls.needsWorkButton):
				return _EntryStatus.NEEDS_WORK
			return _EntryStatus.TRANSLATED
		except NodeGone:
			self._controlsByTable.pop(table, None)
			return _EntryStatus.TRANSLATED

	def _announceControlText(self, message: str | None, description: str) -> None:
		if message:
			if getLastScriptRepeatCount() == 0:
				ui.message(message)
			else:
				ui.browseableMessage(message, description.title())
			return
		ui.message(
			# Translators: this message is reported when there is nothing
			# to be presented to the user in Poedit.
			# {description} is replaced by the description of the window to be reported,
			# e.g. translator notes
			pgettext("poedit", "No {description}").format(description=description),
		)

	def _reportMissingWindow(self, description: str) -> None:
		ui.message(
			# Translators: this message is reported when NVDA is unable to find
			# a requested window in Poedit.
			# {description} is replaced by the description of the window to be reported, e.g. translator notes
			pgettext("poedit", "Could not find {description} window.").format(description=description),
		)

	def _reportSidebarSection(self, index: int, description: str) -> None:
		controls = self._currentControls()
		if controls is None or controls.sidebar is None:
			self._reportMissingWindow(description)
			return
		self._announceControlText(self._sidebarText(controls.sidebar, index), description)

	def _reportTranslationIssue(self, description: str) -> None:
		controls = self._currentControls()
		if controls is None:
			self._reportMissingWindow(description)
			return
		self._announceControlText(self._translationIssueText(controls.editorPanel), description)

	@script(
		description=pgettext(
			"poedit",
			# Translators: The description of an NVDA command for Poedit.
			"Reports any notes for translators. If pressed twice, presents the notes in browse mode",
		),
		gesture="kb:control+shift+a",
		category=SCRCAT_POEDIT,
		speakOnDemand=True,
	)
	def script_reportAutoCommentsWindow(self, gesture):
		self._reportSidebarSection(
			_SIDEBAR_NOTES_INDEX,
			# Translators: The description of the "Translator notes" window in poedit.
			# This text is reported when the given window contains no item to report or could not be found.
			pgettext("poedit", "notes for translators"),
		)

	@script(
		description=pgettext(
			"poedit",
			# Translators: The description of an NVDA command for Poedit.
			"Reports any comment in the comments window. "
			"If pressed twice, presents the comment in browse mode",
		),
		gesture="kb:control+shift+c",
		category=SCRCAT_POEDIT,
		speakOnDemand=True,
	)
	def script_reportCommentsWindow(self, gesture):
		self._reportSidebarSection(
			_SIDEBAR_COMMENT_INDEX,
			# Translators: The description of the "comment" window in poedit.
			# This text is reported when the given window contains no item to report or could not be found.
			pgettext("poedit", "comment"),
		)

	@script(
		description=pgettext(
			"poedit",
			# Translators: The description of an NVDA command for Poedit.
			"Reports the previous source text, if any. If pressed twice, presents the text in browse mode",
		),
		gesture="kb:control+shift+o",
		category=SCRCAT_POEDIT,
		speakOnDemand=True,
	)
	def script_reportOldSourceText(self, gesture):
		self._reportSidebarSection(
			_SIDEBAR_PREVIOUS_SOURCE_INDEX,
			# Translators: The description of the "previous source text" window in poedit.
			# This text is reported when the given window contains no item to report or could not be found.
			pgettext("poedit", "previous source text"),
		)

	@script(
		description=pgettext(
			"poedit",
			# Translators: The description of an NVDA command for Poedit.
			"Reports a translation issue, if any. If pressed twice, presents the warning in browse mode",
		),
		gesture="kb:control+shift+w",
		category=SCRCAT_POEDIT,
		speakOnDemand=True,
	)
	def script_reportTranslationWarning(self, gesture):
		self._reportTranslationIssue(
			# Translators: The description of the "translation issue" window in poedit.
			# This text is reported when the given window contains no item to report or could not be found.
			pgettext("poedit", "translation issue"),
		)
