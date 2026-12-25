"""AT-SPI overlays for Chromium and every Electron application built on it.

Chromium joins the accessibility bus only when the desktop's accessibility status was on as it
started; then it shows its windows, but builds the accessible tree of a web page only once a client
asks for something that, by Chromium's reckoning, only a screen reader asks for: an object's
attributes or its relations. Asking for the attributes of each foreground window makes sure that
happens whatever else NVDA asks first.

A web page's landmarks are named for their kind, "main landmark" rather than "landmark", from the
ARIA roles Chromium gives with them, as NVDA does for Chromium's IAccessible2 objects on Windows.

A rich text editor, an editable element such as the one chat and IDE programs write messages in,
keeps its text in the paragraphs inside it, and its own text has an embedded object character for
each of them. Read as it is, the editor says that character and nothing of what was typed, and its
caret is nowhere. Its text is therefore read as one, its paragraphs' text with a line break between
them, as NVDA reads such an editor on Windows. Its caret, selection and text change in the paragraph,
which alone reports them, and the editor takes those reports as its own. Its lines are those the
screen shows, a paragraph wider than the editor on several, which the paragraph tells.

These behaviors are keyed on the AT-SPI toolkit name ("Chromium") rather than executable name so
they work automatically in Chromium, Chrome, Discord, Antigravity, VS Code, Brave, Slack, Obsidian,
and every other Electron or Chromium-based application.
"""

from itertools import batched
from typing import NamedTuple

import api
import aria
import textInfos
from gi.repository import Atspi
from linuxPlatform.atspi import accessibleFor, batch, handler
from linuxPlatform.atspi.client import TIMEOUT_MS, Node, NodeGone, call
from locationHelper import RectLTWH
from logHandler import log
from textInfos.offsets import OffsetsTextInfo, findEndOfLine, findStartOfLine

from NVDAObjects import NVDAObject

#: What stands in an object's text for each child that is not text.
EMBEDDED_OBJECT = "￼"
#: How deep paragraphs, spans and links nest inside an editor before the rest is left out.
MAX_DEPTH = 12
#: How far inside an editor the paragraph and the run of text that report its caret are.
INSIDE_DEPTH = 4
#: How many characters of an editor are read; a message is far shorter.
MAX_CHARACTERS = 100000
#: Below this many paragraphs, looking up each link directly is cheap.
MIN_BATCH_PARAGRAPHS = 16
#: Paragraphs asked about together before checking the editor's character limit.
PARAGRAPHS_PER_BATCH = 512


class Run:
	"""Characters flatStart to flatEnd of an editor's text, standing for nodeLength of node's own
	characters from nodeStart on: as many as they are for its text, one for the name of a picture in
	it, and none for a line break put between paragraphs."""

	__slots__ = ("flatEnd", "flatStart", "node", "nodeLength", "nodeStart")

	def __init__(self, flatStart: int, flatEnd: int, node: Node, nodeStart: int, nodeLength: int):
		self.flatStart = flatStart
		self.flatEnd = flatEnd
		self.node = node
		self.nodeStart = nodeStart
		self.nodeLength = nodeLength

	def nodeOffset(self, flatOffset: int) -> int:
		if self.nodeLength == self.flatEnd - self.flatStart:
			return self.nodeStart + flatOffset - self.flatStart
		return self.nodeStart + (self.nodeLength if flatOffset >= self.flatEnd else 0)


def _linkedChild(node: Node, offset: int) -> Node | None:
	"""The child Chromium links to the embedded object character at offset."""
	try:
		link = call(node, Atspi.Hypertext.get_link_index, offset)
		if link >= 0:
			hyperlink = call(node, Atspi.Hypertext.get_link, link)
			if hyperlink is not None:
				return handler.client().node(call(node, lambda: hyperlink.get_object(0)))
	except NodeGone:
		pass
	return None


def _embeddedChildren(node: Node, children: list[Node] | None = None) -> list[Node]:
	"""The children in embedded object order, leaving out runs of static text."""
	client = handler.client()
	try:
		if children is None:
			children = client.children(node)
		return [c for c in children if not (client.role(c) == "static" and client.childCount(c) == 0)]
	except NodeGone:
		return []


def _embeddedChild(node: Node, offset: int, children: list[Node], index: int) -> Node | None:
	"""Single lookup retained for app modules importing it through appModules.chromium."""
	child = _linkedChild(node, offset)
	if child is not None:
		return child
	others = _embeddedChildren(node, children)
	return others[index] if 0 <= index < len(others) else None


def _isBlock(node: Node) -> bool:
	try:
		display = handler.client().attributes(node).get("display", "block")
	except NodeGone:
		return False
	return not display.startswith("inline")


type _Key = tuple[str, str]


class _EditorChild(NamedTuple):
	node: Node
	text: str
	block: bool
	children: "tuple[_EditorChild | None, ...]" = ()
	isImage: bool = False


def _childKeys(counts: dict[_Key, int]) -> dict[_Key, list[_Key]]:
	"""Get children in embedded-character order. Chromium also exposes literal text as static
	children. Trust a list only when its remaining children match the embedded characters.
	"""
	timeout = TIMEOUT_MS / 1000
	groups = batch.children(list(counts), timeout)
	mixed = [
		key
		for count, children in zip(counts.values(), groups)
		if children and len(children) > count
		for key in children
	]
	static = set()
	if mixed:
		static = {key for key, role in zip(mixed, batch.roles(mixed, timeout)) if role == Atspi.Role.STATIC}
	result = {}
	for (parent, count), children in zip(counts.items(), groups):
		if not children:
			continue
		if len(children) > count:
			children = [key for key in children if key not in static]
		if len(children) == count and len(set(children)) == count and parent not in children:
			result[parent] = children
	return result


def _readChildren(keys: list[_Key]) -> dict[_Key, _EditorChild]:
	"""A missing reply leaves just that child to the ordinary hyperlink lookup."""
	result = {}
	timeout = TIMEOUT_MS / 1000
	for group in batched(keys, PARAGRAPHS_PER_BATCH):
		texts = batch.texts(group, timeout)
		displays = batch.displays(group, timeout)
		for key, text, display in zip(group, texts, displays):
			if not isinstance(text, str) or not isinstance(display, str):
				continue
			child = accessibleFor.nodeFor(*key)
			if child is not None:
				result[key] = _EditorChild(child, text, not display.startswith("inline"))
		# Pictures have a name instead of a Text interface. A failed text read alone
		# cannot distinguish a picture from an object that just went away.
		missing = [key for key, text in zip(group, texts) if text is None]
		if missing:
			images = [
				key for key, role in zip(missing, batch.roles(missing, timeout)) if role == Atspi.Role.IMAGE
			]
			for key, name in zip(images, batch.names(images, timeout)):
				if isinstance(name, str) and (child := accessibleFor.nodeFor(*key)) is not None:
					result[key] = _EditorChild(child, name, False, isImage=True)
	return result


class _ParagraphCache:
	"""Paragraphs of a focused editor, keyed by their AT-SPI identity, never by their position."""

	def __init__(self) -> None:
		self._container: Node | None = None
		#: Remember the order separately so an edit in the current paragraph can discard
		#: its old text without having to fetch every child's identity again.
		self._order: list[_Key] = []
		self._known: dict[_Key, _EditorChild] = {}

	def discard(self, node: Node) -> None:
		if node == self._container:
			self._order = []
			self._known.clear()
		elif self._known.pop(node.key, None) is None:
			for key, paragraph in self._known.items():
				if any(c and c.node == node for c in paragraph.children):
					del self._known[key]
					break

	def _store(self, fresh: dict[_Key, _EditorChild]) -> None:
		"""Read inline objects such as links across all new paragraphs in one more batch.
		Leave deeper nesting to the usual recursive reader.
		"""
		counts = {
			key: p.text.count(EMBEDDED_OBJECT)
			for key, p in fresh.items()
			if not p.isImage and EMBEDDED_OBJECT in p.text
		}
		if counts:
			groups = _childKeys(counts)
			parts = _readChildren([key for group in groups.values() for key in group])
			for key, group in groups.items():
				fresh[key] = fresh[key]._replace(children=tuple(parts.get(k) for k in group))
		self._known.update(fresh)

	def read(self, root: Node, text: str) -> list[_EditorChild | None] | None:
		"""A move can precede its edit event, so always check the current paragraph and its text."""
		count = text.count(EMBEDDED_OBJECT)
		if count < MIN_BATCH_PARAGRAPHS or root != self._container:
			self._container = root
			self._order = []
			self._known.clear()
		if count < MIN_BATCH_PARAGRAPHS:
			return None
		client = handler.client()
		try:
			offset = client.caretOffset(root)
			if not 0 <= offset < len(text) or text[offset] != EMBEDDED_OBJECT:
				offset = text.index(EMBEDDED_OBJECT)
			index = text.count(EMBEDDED_OBJECT, 0, offset)
			if len(self._order) == count:
				key = self._order[index]
				child = client.childAt(root, index) if count == len(text) else _linkedChild(root, offset)
				current = self._known.get(key)
				if (
					child is not None
					and child.key == key
					and (not current.isImage if current else "Text" in client.interfaces(child))
				):
					self._store({key: _EditorChild(child, client.text(child), _isBlock(child))})
					if len(self._known) == count:
						return [self._known[k] for k in self._order]
		except NodeGone:
			return None

		children = _childKeys({root.key: count}).get(root.key)
		self._order = children or []
		if children is None:
			self._known.clear()
			return None
		self._known.pop(children[index], None)
		# Bound each batch and stop fetching once the ordinary text alone reaches the read limit.
		paragraphs = []
		length = 0
		for group in batched(children, PARAGRAPHS_PER_BATCH):
			self._store(_readChildren([key for key in group if key not in self._known]))
			for key in group:
				paragraph = self._known.get(key)
				paragraphs.append(paragraph)
				if paragraph is not None and EMBEDDED_OBJECT not in paragraph.text:
					length += len(paragraph.text)
			if length >= MAX_CHARACTERS:
				break
		self._known = {p.node.key: p for p in paragraphs if p is not None}
		return paragraphs


class EditorText:
	"""An editor's text read as one, and where each of its characters comes from."""

	def __init__(self, root: Node, cache: _ParagraphCache | None = None) -> None:
		self.root = root
		self.runs: list[Run] = []
		self.depths: dict[Node, int] = {}
		self._parts: list[str] = []
		self.length = 0
		#: The line break owed after a paragraph, given once something follows it, as (its node, its length).
		self._break: tuple[Node, int] | None = None
		#: Each object's parent and the offset of its embedded object character there.
		self.parents: dict[Node, tuple[Node, int]] = {}
		#: Caret positions with no text run of their own, in the whole editor's offsets.
		self.boundaries: dict[tuple[Node, int], int] = {}
		#: The objects that are paragraphs, which say where the screen breaks their lines: the editor
		#: itself, and each block inside it.
		self.blocks: set[Node] = {root}
		self._embedded: dict[tuple[Node, int], Node] = {}
		self._add(root, 0, cache=cache)
		self.text = "".join(self._parts)

	def _append(self, text: str, node: Node, nodeStart: int, nodeLength: int | None = None) -> None:
		if not text:
			return
		if nodeLength is None:
			nodeLength = len(text)
		if self._break is not None and nodeLength:
			breakNode, end = self._break
			self._break = None
			if not self._parts[-1].endswith("\n"):
				self._append("\n", breakNode, end, 0)
		self.runs.append(Run(self.length, self.length + len(text), node, nodeStart, nodeLength))
		self._parts.append(text)
		self.length += len(text)

	def _add(
		self, node: Node, depth: int, entry: _EditorChild | None = None, cache: _ParagraphCache | None = None
	) -> None:
		client = handler.client()
		self.depths[node] = depth
		try:
			text = entry.text if entry else client.text(node)
		except NodeGone:
			return
		if not text:
			self.boundaries[node, 0] = self.length
			return
		if EMBEDDED_OBJECT not in text or depth >= MAX_DEPTH:
			self._append(text, node, 0)
			return
		# A single wrapper, such as a quotation, can hold all the paragraphs.
		inside = cache if text == EMBEDDED_OBJECT else None
		paragraphs = entry.children if entry else None
		if cache and inside is None:
			paragraphs = cache.read(node, text)
		children = None
		runStart = 0
		index = 0
		for offset, character in enumerate(text):
			if self.length >= MAX_CHARACTERS:
				# Nothing more is read, rather than the rest of this text as it is, its embedded object
				# characters and all, and each parent's after it.
				return
			if character != EMBEDDED_OBJECT:
				continue
			self._append(text[runStart:offset], node, runStart)
			runStart = offset + 1
			paragraph = paragraphs[index] if paragraphs and index < len(paragraphs) else None
			child = paragraph.node if paragraph else _linkedChild(node, offset)
			if child is None:
				# Enumerating and classifying the whole paragraph takes several round trips
				# per child. Do it once, and only when a hyperlink did not give the answer.
				if children is None:
					children = _embeddedChildren(node)
				if index < len(children):
					child = children[index]
			index += 1
			if child in self.depths:
				# A stale link must not introduce a cycle in the parents followed by shownLine.
				child = None
			if child is not None and paragraph and paragraph.isImage:
				self._append(paragraph.text or EMBEDDED_OBJECT, node, offset, 1)
				continue
			try:
				hasText = child is not None and (paragraph is not None or "Text" in client.interfaces(child))
			except NodeGone:
				hasText = False
			if not hasText:
				# A picture, as a chat program shows an emoji, said by its name.
				try:
					name = client.name(child) if child is not None else ""
				except NodeGone:
					name = ""
				self._append(name or EMBEDDED_OBJECT, node, offset, 1)
				continue
			block = paragraph.block if paragraph else _isBlock(child)
			if block and self._break is None and self._parts and not self._parts[-1].endswith("\n"):
				self._append("\n", node, offset, 0)
			self.parents[child] = (node, offset)
			if block:
				self.blocks.add(child)
			before = self.length
			self.boundaries[node, offset] = before
			self._add(child, depth + 1, paragraph, cache=inside)
			self.boundaries[node, offset + 1] = self.length
			if block and self.length > before:
				try:
					self._break = (child, len(paragraph.text) if paragraph else client.characterCount(child))
				except NodeGone:
					self._break = (child, 0)
		self._append(text[runStart:], node, runStart)
		if cache and paragraphs:
			self._embedded = {position: child for child, position in self.parents.items()}

	def runAt(self, offset: int) -> Run | None:
		return next((run for run in self.runs if run.flatStart <= offset < run.flatEnd), None)

	def locate(self, offset: int) -> tuple[Node, int]:
		"""The object and its own offset for the character at offset, or for the end."""
		run = self.runAt(offset)
		if run is not None:
			return run.node, run.nodeOffset(offset)
		if self.runs:
			last = self.runs[-1]
			return last.node, last.nodeOffset(last.flatEnd)
		return self.root, 0

	def offsetOf(self, node: Node, nodeOffset: int) -> int | None:
		"""The offset in the whole text of node's own nodeOffset."""
		ending = None
		for run in self.runs:
			if run.node != node or not run.nodeLength:
				continue
			if run.nodeStart <= nodeOffset < run.nodeStart + run.nodeLength:
				if run.nodeLength == run.flatEnd - run.flatStart:
					return run.flatStart + nodeOffset - run.nodeStart
				return run.flatStart
			if nodeOffset == run.nodeStart + run.nodeLength:
				ending = run.flatEnd
		# A caret at the end of the parent's own text precedes the line break
		# we inserted before the next embedded paragraph.
		return ending if ending is not None else self.boundaries.get((node, nodeOffset))

	def _flatOffset(self, node: Node, nodeOffset: int) -> int | None:
		"""For a screen line, an embedded paragraph starts after its inserted break."""
		start = self.boundaries.get((node, nodeOffset))
		return start if start is not None else self.offsetOf(node, nodeOffset)

	def shownLine(self, offset: int) -> tuple[int, int] | None:
		"""The line of the screen the character at offset is on, as (start, end) in the whole text,
		from the paragraph holding it; None when it cannot say. The text of a bold word or a link is
		an object of its own, inside the paragraph, which knows only its own part of the line."""
		run = self.runAt(offset)
		if run is None or not run.nodeLength:
			return None
		node, nodeOffset = run.node, run.nodeOffset(offset)
		while node not in self.blocks:
			parent = self.parents.get(node)
			if parent is None:
				return None
			node, nodeOffset = parent
		try:
			line = call(node, Atspi.Text.get_string_at_offset, nodeOffset, Atspi.TextGranularity.LINE)
		except NodeGone:
			return None
		if not line.start_offset <= nodeOffset < line.end_offset:
			return None
		start = self._flatOffset(node, line.start_offset)
		end = self._flatOffset(node, line.end_offset)
		if start is None or end is None or not start <= offset < end:
			return None
		return (start, end)

	def caret(self) -> int:
		"""Where the caret is in the whole text; the deepest object holding it says."""
		client = handler.client()
		if self._embedded:
			# The editor says which paragraph holds the caret. Follow the same hint through
			# embedded spans. When a child has no caret, its parent can hold it at the boundary.
			node = self.root
			found = None
			while node is not None:
				try:
					offset = client.caretOffset(node)
				except NodeGone:
					break
				if offset < 0:
					break
				# During typing the live caret can already be past the text in this
				# snapshot. Keep the last mapped parent instead of scanning unrelated
				# paragraphs for a more precise position they cannot provide.
				mapped = self.offsetOf(node, offset)
				if mapped is not None:
					found = mapped
				node = self._embedded.get((node, offset))
			if found is not None:
				return found
		holders = sorted(self.depths, key=self.depths.__getitem__, reverse=True)
		for node in holders:
			try:
				offset = client.caretOffset(node)
			except NodeGone:
				continue
			if offset < 0:
				continue
			found = self.offsetOf(node, offset)
			if found is not None:
				return found
		raise RuntimeError("no caret in this editor")

	def selection(self) -> tuple[int, int] | None:
		"""The selected part of the whole text, from the start of the first paragraph's selection to
		the end of the last's, or None when nothing is selected."""
		client = handler.client()
		found: list[int] = []
		if self._embedded and hasattr(Atspi.Document, "get_text_selections"):
			# Counting selections on the editor makes Chromium traverse every paragraph.
			# Its Document interface gives both endpoints, even for a selection across paragraphs.
			try:
				if "Document" in client.interfaces(self.root):
					selections = call(self.root, Atspi.Document.get_text_selections)
					if not selections:
						return None
					if len(selections) == 1:
						selection = selections[0]
						start = self.offsetOf(client.node(selection.start_object), selection.start_offset)
						end = self.offsetOf(client.node(selection.end_object), selection.end_offset)
						if start is not None and end is not None:
							return (min(start, end), max(start, end)) if start != end else None
			except NodeGone:
				pass
		for node, depth in self.depths.items():
			if depth == 0 and len(self.depths) > 1:
				# Its own selection covers whole paragraphs, as embedded object characters.
				continue
			try:
				selections = client.selections(node)
			except NodeGone:
				continue
			for start, end in selections:
				if start == end:
					continue
				for offset in (start, end):
					mapped = self.offsetOf(node, offset)
					if mapped is not None:
						found.append(mapped)
		if not found:
			return None
		return (min(found), max(found))


class EditorTextInfo(OffsetsTextInfo):
	"""One snapshot of the editor's text, shared by queries in the same core cycle."""

	detectFormattingAfterCursorMaybeSlow = False
	encoding = None

	def _get_editorText(self) -> EditorText:
		editorText = self.__dict__.get("editorTextCache")
		if editorText is None:
			editorText = self.editorTextCache = self.obj.editorText
		return editorText

	def _getStoryText(self) -> str:
		return self.editorText.text

	def _getStoryLength(self) -> int:
		return self.editorText.length

	def _getTextRange(self, start: int, end: int) -> str:
		return self.editorText.text[start:end]

	def _getCaretOffset(self) -> int:
		return self.editorText.caret()

	def _setCaretOffset(self, offset: int) -> None:
		node, nodeOffset = self.editorText.locate(offset)
		try:
			handler.client().setCaretOffset(node, nodeOffset)
		except NodeGone:
			pass

	def _getSelectionOffsets(self) -> tuple[int, int]:
		selection = self.editorText.selection()
		if selection is not None:
			return selection
		caret = self._getCaretOffset()
		return (caret, caret)

	def _setSelectionOffsets(self, start: int, end: int) -> None:
		self._setCaretOffset(start)

	def _getCharacterOffsets(self, offset: int) -> tuple[int, int]:
		run = self.editorText.runAt(offset)
		if run is not None and run.nodeLength == 1 and run.flatEnd - run.flatStart > 1:
			# A picture's name is one character of the editor's.
			return (run.flatStart, run.flatEnd)
		return super()._getCharacterOffsets(offset)

	def _getLineOffsets(self, offset: int) -> tuple[int, int]:
		"""The line of the screen offset is on, as NVDA reads a line on Windows: a paragraph longer than
		the editor is wide is broken onto several, which Chromium tells. A paragraph's line break goes
		with its last line, and the caret at the end of the paragraph is on that line."""
		start, end = self._getParagraphOffsets(offset)
		text = self.editorText.text
		atEnd = offset >= len(text) or text[offset] == "\n"
		shown = self.editorText.shownLine(offset - 1 if atEnd and offset > start else offset)
		if shown is None:
			return (start, end)
		shownStart, shownEnd = max(start, shown[0]), min(end, shown[1])
		if text[shownEnd:end] in ("", "\n"):
			shownEnd = end
		if not (shownStart <= offset < shownEnd or offset == shownEnd == end):
			return (start, end)
		return (shownStart, shownEnd)

	def _getParagraphOffsets(self, offset: int) -> tuple[int, int]:
		text = self.editorText.text
		return (findStartOfLine(text, offset), findEndOfLine(text, offset))

	def _getBoundingRectFromOffset(self, offset: int) -> RectLTWH:
		node, nodeOffset = self.editorText.locate(offset)
		try:
			extents = call(
				node,
				Atspi.Text.get_character_extents,
				nodeOffset,
				Atspi.CoordType.SCREEN,
			)
		except NodeGone as e:
			raise LookupError(str(e)) from None
		if extents.width <= 0 and extents.height <= 0:
			raise LookupError(f"no extents at offset {offset}")
		return RectLTWH(extents.x, extents.y, extents.width, extents.height)

	def _getFormatFieldAndOffsets(self, offset, formatConfig, calculateOffsets=True):
		return (textInfos.FormatField(), self._getLineOffsets(offset))


class ChromiumRichTextEditor(NVDAObject):
	"""Overlay for a Chromium/Electron rich text editor whose text spans child paragraphs."""

	def _get_TextInfo(self):
		return EditorTextInfo

	_paragraphCache: _ParagraphCache | None = None

	def _get_editorText(self) -> EditorText:
		if self._paragraphCache is None and self is api.getFocusObject():
			self._paragraphCache = _ParagraphCache()
		return EditorText(self.node, self._paragraphCache or _ParagraphCache())

	def _textChanged(self, child: Node | None) -> None:
		if self._paragraphCache is not None:
			if child is None:
				self._paragraphCache = None
			else:
				self._paragraphCache.discard(child)
		self._propertyCache.pop(ChromiumRichTextEditor._get_editorText, None)
		super().event_textChange()

	def event_textChange(self) -> None:
		self._textChanged(None)

	def event_loseFocus(self) -> None:
		self._paragraphCache = None
		self._propertyCache.pop(ChromiumRichTextEditor._get_editorText, None)
		super().event_loseFocus()

	def event_gainFocus(self) -> None:
		super().event_gainFocus()
		_lookForUnshownLinesSoon(self)


RichTextEditor = ChromiumRichTextEditor


#: Characters with no width of their own, which a program may give no place on the screen whatever
#: it tells: an empty paragraph's in Discord's editor among them.
NO_WIDTH = frozenset("\ufeff\u200b\u2060" + EMBEDDED_OBJECT)
#: The programs, by process, looked at for whether they tell where their lines wrap.
_linesLookedAt: set[int] = set()
#: Milliseconds from the focus coming to a message box to looking at its program, when the focus has
#: moved no further: as a window comes to the front or a page loads, the focus moves several times.
UNSHOWN_LINES_DELAY_MS = 300
#: Objects with text looked at, at most, for one with something to see.
SHOWN_TEXT_LIMIT = 20
#: How far up from the focus the document holding it is looked for.
DOCUMENT_DEPTH = 40
_pendingLook = None


def _lookForUnshownLinesSoon(obj) -> None:
	"""Look at obj's program once the focus has stayed on obj a moment, unless it was looked at."""
	global _pendingLook
	import core

	if obj.processID in _linesLookedAt:
		return
	if _pendingLook is not None:
		_pendingLook.Stop()
	_pendingLook = core.callLater(UNSHOWN_LINES_DELAY_MS, _logUnshownLines, obj)


def _firstSeen(text: str) -> int | None:
	"""The offset of text's first character with something to see, or None."""
	return next((i for i, c in enumerate(text) if not c.isspace() and c not in NO_WIDTH), None)


def _documentHolding(node: Node) -> Node | None:
	client = handler.client()
	for _level in range(DOCUMENT_DEPTH):
		try:
			if call(node, Atspi.Accessible.get_role) == Atspi.Role.DOCUMENT_WEB:
				return node
			node = client.parent(node)
		except NodeGone:
			return None
		if node is None:
			return None
	return None


def _shownCharacter(obj) -> tuple[Node, int] | None:
	"""A character the screen shows in or near obj, a message box, as the object holding it and its
	offset there: the box's own first; else, with nothing typed in it, the first in the document
	holding it, as even Electron 37 gives an empty paragraph's zero-width space a place. None when obj
	is not a message box or nothing shown has more than spaces."""
	if not isinstance(obj, ChromiumRichTextEditor):
		# Asked where text other than the focus's is, Chromium loses the next key's caret movement
		# now and then: a page that is loading has the focus on the document a moment, and a key
		# soon after would go unread. A message box is where lines matter.
		return None
	text = obj.editorText
	offset = _firstSeen(text.text)
	if offset is not None:
		return text.locate(offset)
	document = _documentHolding(obj.node)
	if document is None:
		return None
	client = handler.client()
	rule = Atspi.MatchRule.new(
		Atspi.StateSet.new([Atspi.StateType.SHOWING]),
		Atspi.CollectionMatchType.ALL,
		None,
		Atspi.CollectionMatchType.NONE,
		None,
		Atspi.CollectionMatchType.NONE,
		["Text"],
		Atspi.CollectionMatchType.ALL,
		False,
	)
	try:
		matches = call(
			document,
			Atspi.Collection.get_matches,
			rule,
			Atspi.CollectionSortOrder.CANONICAL,
			SHOWN_TEXT_LIMIT,
			True,
		)
	except NodeGone:
		return None
	for match in matches or ():
		node = client.node(match)
		if node is None:
			continue
		try:
			offset = _firstSeen(client.text(node))
		except NodeGone:
			continue
		if offset is not None:
			return (node, offset)
	return None


def _logUnshownLines(obj) -> None:
	"""Log, once while a program runs, that it does not tell where its lines wrap, as an Electron
	program such as Discord does not before Electron 45 unless it was started with
	--force-renderer-accessibility: Up and Down in its message box then read a paragraph whole, from
	its start to the next line break typed. Such a program gives no place on the screen to any of its
	text."""
	global _pendingLook
	_pendingLook = None
	if api.getFocusObject() != obj or obj.processID in _linesLookedAt:
		return
	shown = _shownCharacter(obj)
	if shown is None:
		# Nothing to look at yet; the next time the focus comes to a message box, there may be.
		return
	_linesLookedAt.add(obj.processID)
	node, offset = shown
	try:
		extents = call(node, Atspi.Text.get_character_extents, offset, Atspi.CoordType.SCREEN)
	except NodeGone:
		return
	if extents.width > 0 or extents.height > 0:
		return
	# The name the program gives the bus, as Discord, else its executable's.
	program = handler._applicationName(obj.node.busName) or obj.appModule.appName
	log.warning(
		f"Chromium: {program} does not tell where its lines wrap (gives its text no place on the "
		"screen), so Up and Down arrow read whole paragraphs. "
		"Start it with the option --force-renderer-accessibility to read each line.",
	)


def _editorHolding(obj) -> ChromiumRichTextEditor | None:
	"""The focus, when it is a rich text editor and obj is inside it."""
	focus = api.getFocusObject()
	if not isinstance(focus, ChromiumRichTextEditor) or obj is focus:
		return None
	node = getattr(obj, "node", None)
	if not isinstance(node, Node) or node.busName != focus.node.busName:
		return None
	try:
		for _ in range(INSIDE_DEPTH):
			node = handler.client().parent(node)
			if node is None:
				return None
			if node == focus.node:
				return focus
	except NodeGone:
		pass
	return None


class WebLandmark(NVDAObject):
	"""Overlay for a Chromium/Electron ARIA landmark, naming it by its specific landmark role."""

	def _get_landmark(self) -> str | None:
		xmlRoles = self.atspiAttributes.get("xml-roles", "").split(" ")
		return next((role for role in xmlRoles if role in aria.landmarkRoles), None)


class ChromiumObject(NVDAObject):
	"""Top-of-MRO overlay for AT-SPI objects from Chromium/Electron applications: wakes Chromium's
	web accessibility tree on foreground, and forwards caret/text events from a rich text editor's
	paragraphs up to the focused editor before EditableText consumes them."""

	def event_caret(self) -> None:
		editor = _editorHolding(self)
		if editor is not None:
			editor.event_caret()
			return
		super().event_caret()

	def event_textChange(self) -> None:
		editor = _editorHolding(self)
		if editor is not None:
			editor._textChanged(self.node)
			return
		if hasattr(super(), "event_textChange"):
			super().event_textChange()

	def event_textInsert(self) -> None:
		editor = _editorHolding(self)
		if editor is not None:
			editor.event_textInsert()
			return
		if hasattr(super(), "event_textInsert"):
			super().event_textInsert()

	def event_textRemove(self) -> None:
		editor = _editorHolding(self)
		if editor is not None:
			editor.event_textRemove()
			return
		if hasattr(super(), "event_textRemove"):
			super().event_textRemove()

	def event_foreground(self) -> None:
		try:
			handler.client().attributes(self.node)
		except NodeGone:
			pass
		super().event_foreground()
