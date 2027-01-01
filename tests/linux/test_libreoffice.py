"""LibreOffice read through AT-SPI with stand-ins for the client: Writer, Calc, Impress and browse mode
through the soffice app module (issues 143, 147 to 151), and 2D document tables and spreadsheets kept as
tables rather than read as the rows of a GTK 3 tree view."""

from pathlib import Path

import harness

#: Stand-ins for the AT-SPI client and the text source, answering from the objects a test adds with
#: fake.add.
CLIENT = """
from dataclasses import dataclass, field
import os

from linuxPlatform.atspi.client import Node

#: The process the stand-ins' objects belong to unless a test says otherwise, taken for soffice.bin.
LO_PID = os.getppid()


@dataclass
class FakeInfo:
	role: str
	name: str = ""
	toolkit: str = "gtk"
	pid: int = LO_PID
	states: set[str] = field(
		default_factory=lambda: {"enabled", "sensitive", "showing", "visible"},
	)
	interfaces: set[str] = field(default_factory=lambda: {"Accessible", "Component"})
	attributes: dict[str, str] = field(default_factory=dict)
	parent: Node | None = None
	children: list[Node] = field(default_factory=list)
	tableSize: tuple[int, int] = (0, 0)
	cells: dict[tuple[int, int], Node] = field(default_factory=dict)
	cellPos: tuple[int, int] = (-1, -1)
	columnHeaders: dict[int, str] = field(default_factory=dict)
	cellTable: Node | None = None
	selectedCount: int = 0
	selectedChildren: list[Node] = field(default_factory=list)
	text: str = ""
	caretOffset: int = -1
	textAttributes: dict[str, str] = field(default_factory=dict)
	extents: tuple[int, int, int, int] = (0, 0, 200, 40)
	windowExtents: tuple[int, int, int, int] | None = None


class FakeClient:
	def __init__(self) -> None:
		self.nodes: dict[Node, FakeInfo] = {}
		self._apps: list[Node] = []

	def add(self, path: str, info: FakeInfo) -> Node:
		node = Node(":1.99", path, None)
		self.nodes[node] = info
		if info.role == "application":
			self._apps.append(node)
		if info.parent is not None:
			self.nodes[info.parent].children.append(node)
		return node

	def applications(self) -> list[Node]:
		return list(self._apps)

	def isHung(self, busName: str) -> bool:
		return False

	def role(self, node: Node) -> str:
		return self.nodes[node].role

	def name(self, node: Node) -> str:
		return self.nodes[node].name

	def description(self, node: Node) -> str:
		return ""

	def toolkit(self, node: Node) -> str:
		return self.nodes[node].toolkit

	def accessibleId(self, node: Node) -> str:
		return ""

	def states(self, node: Node) -> frozenset[str]:
		return frozenset(self.nodes[node].states)

	def interfaces(self, node: Node) -> frozenset[str]:
		return frozenset(self.nodes[node].interfaces)

	def attributes(self, node: Node) -> dict[str, str]:
		return dict(self.nodes[node].attributes)

	def relations(self, node: Node) -> list:
		return []

	def parent(self, node: Node) -> Node | None:
		return self.nodes[node].parent

	def topLevel(self, node: Node) -> Node | None:
		current = node
		for _ in range(64):
			parent = self.parent(current)
			if parent is None:
				return None
			if parent.path == ROOT_PATH:
				return None if current.path == ROOT_PATH else current
			current = parent
		return None

	def children(self, node: Node) -> list[Node]:
		return list(self.nodes[node].children)

	def childCount(self, node: Node) -> int:
		return len(self.nodes[node].children)

	def childAt(self, node: Node, index: int) -> Node | None:
		kids = self.nodes[node].children
		return kids[index] if 0 <= index < len(kids) else None

	def indexInParent(self, node: Node) -> int:
		parent = self.nodes[node].parent
		if parent is None:
			return -1
		kids = self.nodes[parent].children
		return kids.index(node) if node in kids else -1

	def firstMatchWithState(self, node: Node, state: str):
		for child in self.nodes[node].children:
			if state in self.nodes[child].states:
				return child
			found = self.firstMatchWithState(child, state)
			if found is not None:
				return found
		return None

	def matchesWithState(self, node: Node, state: str, limit: int = 16):
		found = self.firstMatchWithState(node, state)
		return [found] if found is not None else []

	def selectedChild(self, node: Node, index: int = 0) -> Node | None:
		sel = self.nodes[node].selectedChildren
		if 0 <= index < len(sel):
			return sel[index]
		for child in self.nodes[node].children:
			if "selected" in self.nodes[child].states:
				return child
		return None

	def selectedCount(self, node: Node) -> int:
		return self.nodes[node].selectedCount

	def tableSize(self, node: Node) -> tuple[int, int]:
		return self.nodes[node].tableSize

	def cellAt(self, node: Node, row: int, column: int) -> Node | None:
		return self.nodes[node].cells.get((row, column))

	def cellPosition(self, node: Node) -> tuple[int, int]:
		return self.nodes[node].cellPos

	def cellTable(self, node: Node) -> Node | None:
		return self.nodes[node].cellTable

	def columnHeader(self, node: Node, column: int) -> str:
		return self.nodes[node].columnHeaders.get(column, "")

	def columnHeaderNames(self, node: Node) -> list[str]:
		return []

	def processID(self, node: Node) -> int:
		return self.nodes[node].pid

	def text(self, node: Node, start: int = 0, end: int = -1) -> str:
		t = self.nodes[node].text
		return t[start:] if end < 0 else t[start:end]

	def characterCount(self, node: Node) -> int:
		return len(self.nodes[node].text)

	def caretOffset(self, node: Node) -> int:
		return self.nodes[node].caretOffset

	def selections(self, node: Node) -> list[tuple[int, int]]:
		return []

	def stringAtOffset(self, node: Node, offset: int, granularity: str) -> tuple[int, int, str]:
		text = self.nodes[node].text
		if not text:
			return (0, 0, "")
		if granularity == "line":
			pos = min(max(offset, 0), len(text))
			if pos == len(text) and text.endswith("\\n"):
				start = text.rfind("\\n", 0, pos - 1) + 1
				return (start, len(text), text[start:])
			start = text.rfind("\\n", 0, pos) + 1
			nl = text.find("\\n", pos)
			end = nl + 1 if nl >= 0 else len(text)
			return (start, end, text[start:end])
		return (0, len(text), text)

	def textAttributes(self, node: Node, offset: int) -> tuple[int, int, dict[str, str]]:
		info = self.nodes[node]
		return (0, len(info.text), dict(info.textAttributes))

	def defaultTextAttributes(self, node: Node) -> dict[str, str]:
		return dict(self.nodes[node].textAttributes)

	def extents(self, node: Node):
		return self.nodes[node].extents

	def windowExtents(self, node: Node):
		return self.nodes[node].windowExtents


fake = FakeClient()


class FakeTextSource:
	def __init__(self, node: Node, unit: str, toolkit: str = "") -> None:
		self.node = node
		self.unit = unit
		self.toolkit = toolkit

	def characterCount(self) -> int:
		return fake.characterCount(self.node)

	def text(self, start: int, end: int) -> str:
		return fake.text(self.node, start, end)

	def stringAtOffset(self, offset: int, granularity: str) -> tuple[int, int, str]:
		return fake.stringAtOffset(self.node, offset, granularity)

	def caretOffset(self) -> int:
		return fake.caretOffset(self.node)

	def setCaretOffset(self, offset: int) -> bool:
		fake.nodes[self.node].caretOffset = offset
		return True

	def selections(self) -> list[tuple[int, int]]:
		return []

	def setSelection(self, start: int, end: int) -> bool:
		return True

	def attributeRun(self, offset: int) -> tuple[dict[str, str], int, int]:
		info = fake.nodes[self.node]
		return (dict(info.textAttributes), 0, len(info.text))

	def defaultAttributes(self) -> dict[str, str]:
		return dict(fake.nodes[self.node].textAttributes)


"""

PREAMBLE = (
	"""
import NVDAHelper  # noqa: F401
import api
import appModuleHandler
import bdDetect
import braille
import brailleTables
import characterProcessing
import config
import eventHandler
import globalCommands
import hwIo
import inputCore
import keyboardHandler
import languageHandler
import nvwave
import speech
import speechDictHandler
import textInfos
import treeInterceptorHandler
import vision
from controlTypes import OutputReason, Role, State
from linuxPlatform import processes
from linuxPlatform.atspi import client as atspiClient
from linuxPlatform.atspi import handler, typedChars
from linuxPlatform.atspi import textSource as atspiTextSource
from linuxPlatform.atspi.client import Node
from NVDAObjects.AtSpi import AtSpi, Desktop
from NVDAObjects.AtSpi import textInfo as atspiTextInfoModule
from virtualBuffers.atspi import AtSpiBuffer, AtSpiBufferTextInfo

languageHandler.setLanguage("en")
nvwave.initialize()
speechDictHandler.initialize()
characterProcessing.initialize()
config.conf["speech"]["synth"] = "silence"
config.conf["braille"]["display"] = "noBraille"
inputCore.initialize()
hwIo.initialize()
bdDetect.initialize()
brailleTables.initialize()
braille.input.initialize()
braille.initialize()
vision.initialize()
speech.initialize()

ROOT_PATH = "/org/a11y/atspi/accessible/root"
"""
	+ CLIENT
	+ """
origGetAppName = processes.getAppName
processes.getAppName = (
	lambda pid, includeExt=False: (
		"soffice.bin" if pid == LO_PID else origGetAppName(pid, includeExt=includeExt)
	)
)
atspiClient._client = fake
atspiTextSource.TextSource = FakeTextSource
atspiTextInfoModule.TextSource = FakeTextSource
handler.registerObject = lambda obj: None
desktop = Node(":1.0", ROOT_PATH, None)
fake.nodes[desktop] = FakeInfo(role="desktop frame")
handler.desktopNode = lambda: desktop
appModuleHandler.initialize()
api.setDesktopObject(Desktop())

from speech import speech as speechModule

spoken: list[str] = []
origSpeak = speechModule.speak
def _recordSpeak(seq, *a, **kw):
	spoken.extend(item for item in seq if isinstance(item, str))
	return origSpeak(seq, *a, **kw)
speech.speak = _recordSpeak
speechModule.speak = _recordSpeak
"""
)


def test_writerParagraphNavigationAndHeadings(tmp_path: Path):
	"""#147: Writer paragraphs speak line text without 'paragraph multi line editable'."""
	code = (
		PREAMBLE
		+ """
app = fake.add(ROOT_PATH, FakeInfo(role="application", name="soffice.bin"))
frame = fake.add(
	"/lo/frame",
	FakeInfo(
		role="frame",
		name="Doc.odt - LibreOffice Writer",
		states={"active", "enabled", "sensitive", "showing", "visible"},
		parent=app,
	),
)
doc = fake.add(
	"/lo/doc",
	FakeInfo(
		role="document text",
		states={"editable", "enabled", "focusable", "showing", "visible"},
		interfaces={"Accessible", "Component", "Document", "Text"},
		parent=frame,
	),
)
pStates = {"editable", "enabled", "focusable", "focused", "multi-line", "sensitive", "showing", "visible"}
h1 = fake.add(
	"/lo/h1",
	FakeInfo(
		role="heading",
		states=set(pStates),
		interfaces={"Accessible", "Component", "Text", "EditableText"},
		attributes={"level": "1"},
		parent=doc,
		text="Chapter One",
		caretOffset=0,
	),
)
p1 = fake.add(
	"/lo/p1",
	FakeInfo(
		role="paragraph",
		states=set(pStates),
		interfaces={"Accessible", "Component", "Text", "EditableText"},
		parent=doc,
		text="First line\\nSecond line",
		caretOffset=0,
	),
)
p2 = fake.add(
	"/lo/p2",
	FakeInfo(
		role="paragraph",
		states=set(pStates),
		interfaces={"Accessible", "Component", "Text", "EditableText"},
		parent=doc,
		text="Another line",
		caretOffset=0,
	),
)

h1Obj = AtSpi(node=h1)
p1Obj = AtSpi(node=p1)
p2Obj = AtSpi(node=p2)

api.setFocusObject(h1Obj)
spoken.clear()
h1Obj.reportFocus()
h1Speech = list(spoken)

api.setFocusObject(p1Obj)
spoken.clear()
p1Obj.reportFocus()
p1Speech = list(spoken)

# Moving by line within p1 speaks only the destination line.
spoken.clear()
down = keyboardHandler.KeyboardInputGesture.fromName("downArrow")
down.send = lambda: setattr(fake.nodes[p1], "caretOffset", 11)
p1Obj.getScript(down)(down)
p1DownSpeech = list(spoken)

# Crossing boundary out of p1 (blurred / caret left p1) must not repeat p1's line.
spoken.clear()
def crossBoundary():
	handler._blurred.add(p1.key)
	fake.nodes[p1].caretOffset = -1
	p1Obj.event_gainFocus = lambda: None
crossDown = keyboardHandler.KeyboardInputGesture.fromName("downArrow")
crossDown.send = crossBoundary
p1Obj.getScript(crossDown)(crossDown)
boundarySpeech = list(spoken)

api.setFocusObject(p2Obj)
spoken.clear()
p2Obj.reportFocus()
p2Speech = list(spoken)

result = {
	"multilineRemoved": State.MULTILINE not in p1Obj.states,
	"editableKept": State.EDITABLE in p1Obj.states,
	"h1Speech": h1Speech,
	"p1Speech": p1Speech,
	"p1DownSpeech": p1DownSpeech,
	"boundarySpeech": boundarySpeech,
	"p2Speech": p2Speech,
}
"""
	)
	done = harness.runChild(tmp_path, code, timeout=30)
	done.assertClean()
	v = done.value
	assert v["multilineRemoved"] is True, v
	assert v["editableKept"] is True, v

	assert any("heading" in s.lower() for s in v["h1Speech"]), v["h1Speech"]
	assert any("level 1" in s.lower() for s in v["h1Speech"]), v["h1Speech"]
	assert any("Chapter One" in s for s in v["h1Speech"]), v["h1Speech"]
	assert all("multi line" not in s.lower() and "editable" not in s.lower() for s in v["h1Speech"]), v

	assert any("First line" in s for s in v["p1Speech"]), v["p1Speech"]
	for banned in ("paragraph", "multi line", "editable"):
		assert all(banned not in s.lower() for s in v["p1Speech"]), v["p1Speech"]

	assert any("Second line" in s for s in v["p1DownSpeech"]), v["p1DownSpeech"]
	for banned in ("paragraph", "multi line", "editable"):
		assert all(banned not in s.lower() for s in v["p1DownSpeech"]), v["p1DownSpeech"]

	assert v["boundarySpeech"] == [], v["boundarySpeech"]
	assert any("Another line" in s for s in v["p2Speech"]), v["p2Speech"]
	for banned in ("paragraph", "multi line", "editable"):
		assert all(banned not in s.lower() for s in v["p2Speech"]), v["p2Speech"]


def test_writerFormattingShortcuts(tmp_path: Path):
	"""#148: Formatting and alignment shortcuts announce formatting changes."""
	code = (
		PREAMBLE
		+ """
app = fake.add(ROOT_PATH, FakeInfo(role="application", name="soffice.bin"))
frame = fake.add(
	"/lo/frame",
	FakeInfo(role="frame", states={"active", "enabled", "sensitive", "showing", "visible"}, parent=app),
)
doc = fake.add(
	"/lo/doc",
	FakeInfo(
		role="document text",
		states={"editable", "enabled", "focusable", "showing", "visible"},
		parent=frame,
	),
)
p = fake.add(
	"/lo/p",
	FakeInfo(
		role="paragraph",
		states={
			"editable",
			"enabled",
			"focusable",
			"focused",
			"multi-line",
			"sensitive",
			"showing",
			"visible",
		},
		interfaces={"Accessible", "Component", "Text", "EditableText"},
		parent=doc,
		text="Sample text",
		caretOffset=0,
		textAttributes={"weight": "400", "style": "normal", "underline": "none"},
	),
)
from linuxPlatform import inputHook as _inputHook

_origVkKeyScan = _inputHook.vkKeyScan
_inputHook.vkKeyScan = (
	lambda ch: (0, ord(ch)) if len(ch) == 1 and ch.isdigit() else _origVkKeyScan(ch)
)

obj = AtSpi(node=p)
api.setFocusObject(obj)
obj.event_gainFocus()

def pressFmt(name: str, mutate) -> list[str]:
	spoken.clear()
	gesture = keyboardHandler.KeyboardInputGesture.fromName(name)
	gesture.send = mutate
	scriptFn = obj.getScript(gesture)
	assert scriptFn is not None, name
	scriptFn(gesture)
	return list(spoken)

def setAttr(**updates):
	fake.nodes[p].textAttributes.update(updates)

def toHeading(lvl: str):
	fake.nodes[p].role = "heading"
	fake.nodes[p].attributes["level"] = lvl

def toPara():
	fake.nodes[p].role = "paragraph"
	fake.nodes[p].attributes.pop("level", None)

result = {
	"boldOn": pressFmt("control+b", lambda: setAttr(weight="700")),
	"boldOff": pressFmt("control+b", lambda: setAttr(weight="400")),
	"italicOn": pressFmt("control+i", lambda: setAttr(style="italic")),
	"italicOff": pressFmt("control+i", lambda: setAttr(style="normal")),
	"underlineOn": pressFmt("control+u", lambda: setAttr(underline="single")),
	"underlineOff": pressFmt("control+u", lambda: setAttr(underline="none")),
	"alignCenter": pressFmt("control+e", lambda: setAttr(**{"text-align": "center"})),
	"alignLeft": pressFmt("control+l", lambda: setAttr(**{"text-align": "left"})),
	"superOn": pressFmt("control+shift+p", lambda: setAttr(**{"text-position": "super"})),
	"subOn": pressFmt("control+shift+b", lambda: setAttr(**{"text-position": "sub"})),
	"heading1": pressFmt("control+1", lambda: toHeading("1")),
	"para0": pressFmt("control+0", toPara),
}
"""
	)
	done = harness.runChild(tmp_path, code, timeout=30)
	done.assertClean()
	v = done.value
	assert "bold" in v["boldOn"], v["boldOn"]
	assert "no bold" in v["boldOff"], v["boldOff"]
	assert "italic" in v["italicOn"], v["italicOn"]
	assert "no italic" in v["italicOff"], v["italicOff"]
	assert "underlined" in v["underlineOn"], v["underlineOn"]
	assert "not underlined" in v["underlineOff"], v["underlineOff"]
	assert "align center" in v["alignCenter"], v["alignCenter"]
	assert "align left" in v["alignLeft"], v["alignLeft"]
	assert "superscript" in v["superOn"], v["superOn"]
	assert "subscript" in v["subOn"], v["subOn"]
	assert any("heading" in s.lower() for s in v["heading1"]) and any(
		"level 1" in s.lower() for s in v["heading1"]
	), v["heading1"]
	assert any("paragraph" in s.lower() for s in v["para0"]), v["para0"]


def test_calcEditingCellActsAsEditableField(tmp_path: Path):
	"""#149: Calc cell acts as an edit field when editing and returns to cell reading afterward."""
	code = (
		PREAMBLE
		+ """
app = fake.add(ROOT_PATH, FakeInfo(role="application", name="soffice.bin"))
frame = fake.add(
	"/lo/calc_frame",
	FakeInfo(role="frame", states={"active", "enabled", "sensitive", "showing", "visible"}, parent=app),
)
doc = fake.add(
	"/lo/calc_doc",
	FakeInfo(
		role="document spreadsheet",
		states={"enabled", "focusable", "showing", "visible"},
		parent=frame,
	),
)
sheet = fake.add(
	"/lo/sheet",
	FakeInfo(
		role="table",
		name="Sheet1",
		states={"enabled", "focusable", "focused", "manages-descendants", "sensitive", "showing", "visible"},
		interfaces={"Accessible", "Component", "Selection", "Table"},
		parent=doc,
		tableSize=(100, 26),
	),
)
cell = fake.add(
	"/lo/cell/A1",
	FakeInfo(
		role="table cell",
		name="A1",
		states={
			"editable",
			"enabled",
			"focusable",
			"focused",
			"multi-line",
			"selectable",
			"sensitive",
			"showing",
			"visible",
		},
		interfaces={"Accessible", "Component", "TableCell", "Text", "Value"},
		parent=sheet,
		cellPos=(0, 0),
		cellTable=sheet,
		text="Alpha",
		caretOffset=-1,
	),
)
fake.nodes[sheet].cells[(0, 0)] = cell
editPara = fake.add(
	"/lo/cell/editPara",
	FakeInfo(
		role="paragraph",
		states={"editable", "enabled", "focusable", "sensitive", "showing", "visible"},
		interfaces={"Accessible", "Component", "Text", "EditableText"},
		parent=doc,
		text="x",
		caretOffset=1,
	),
)

cellObj = AtSpi(node=cell)
api.setFocusObject(cellObj)
cellObj.event_gainFocus()
notEditingEditable = State.EDITABLE in cellObj.states
notEditingFocusEditable = speechModule.isFocusEditable()

# When not editing, arrow keys pass directly to Calc.
sentArrows = []
down = keyboardHandler.KeyboardInputGesture.fromName("downArrow")
down.send = lambda: sentArrows.append("downArrow")
cellObj.getScript(down)(down)

# Start inline editing (F2 -> active + caretOffset=0 + event_caret).
fake.nodes[cell].states.add("active")
fake.nodes[cell].caretOffset = 0
cellObj.event_caret()
editingEditable = State.EDITABLE in cellObj.states
editingFocusEditable = speechModule.isFocusEditable()

# Moving right inside edited cell speaks the next character.
spoken.clear()
right = keyboardHandler.KeyboardInputGesture.fromName("rightArrow")
right.send = lambda: setattr(fake.nodes[cell], "caretOffset", 1)
cellObj.getScript(right)(right)
rightSpoken = list(spoken)

# Ending edit returns to cell navigation mode.
fake.nodes[cell].states.discard("active")
fake.nodes[cell].caretOffset = -1
cellObj.event_gainFocus()
endedFocusEditable = speechModule.isFocusEditable()

# Case B: child edit paragraph receives focused + text-changed:insert while cell held focus.
handler._setForeground(frame)
queuedFocus = []
origQueueEvent = eventHandler.queueEvent
def recQueue(eventName, obj, **kw):
	if eventName == "gainFocus":
		queuedFocus.append(obj)
		eventHandler.lastQueuedFocusObject = obj
	origQueueEvent(eventName, obj, **kw)
eventHandler.queueEvent = recQueue
eventHandler.lastQueuedFocusObject = cellObj
fake.nodes[editPara].states.add("focused")
with handler._queueLock:
	handler._queue.clear()
	handler._queue.append(("object:text-changed:insert", editPara, 0, 1, "x"))
handler.pumpAll()

childFocused = queuedFocus[-1] if queuedFocus else None

result = {
	"notEditingEditable": notEditingEditable,
	"notEditingFocusEditable": notEditingFocusEditable,
	"sentArrows": sentArrows,
	"editingEditable": editingEditable,
	"editingFocusEditable": editingFocusEditable,
	"rightSpoken": rightSpoken,
	"endedFocusEditable": endedFocusEditable,
	"childNode": getattr(childFocused, "node", None) == editPara,
}
"""
	)
	done = harness.runChild(tmp_path, code, timeout=30)
	done.assertClean()
	v = done.value
	assert v["notEditingEditable"] is False, v
	assert v["notEditingFocusEditable"] is False, v
	assert v["sentArrows"] == ["downArrow"], v
	assert v["editingEditable"] is True, v
	assert v["editingFocusEditable"] is True, v
	assert any("l" in s.lower() for s in v["rightSpoken"]), v["rightSpoken"]
	assert v["endedFocusEditable"] is False, v
	assert v["childNode"] is True, v


def test_calcInlineEditContainerDelegatesFocusToParagraph(tmp_path: Path):
	"""#208: Calc F2 or direct typing focuses an unfocused Cell panel whose child paragraph is focused."""
	code = (
		PREAMBLE
		+ """
app = fake.add(ROOT_PATH, FakeInfo(role="application", name="soffice.bin"))
frame = fake.add(
	"/lo/calc_frame",
	FakeInfo(role="frame", states={"active", "enabled", "sensitive", "showing", "visible"}, parent=app),
)
doc = fake.add(
	"/lo/calc_doc",
	FakeInfo(
		role="document spreadsheet",
		states={"enabled", "focusable", "showing", "visible"},
		parent=frame,
	),
)
sheet = fake.add(
	"/lo/sheet",
	FakeInfo(
		role="table",
		name="Sheet1",
		states={"enabled", "focusable", "manages-descendants", "sensitive", "showing", "visible"},
		interfaces={"Accessible", "Component", "Selection", "Table"},
		parent=doc,
		tableSize=(100, 26),
	),
)
cell = fake.add(
	"/lo/cell/A1",
	FakeInfo(
		role="table cell",
		name="A1",
		states={"enabled", "focusable", "selectable", "sensitive", "showing", "visible"},
		interfaces={"Accessible", "Component", "TableCell", "Text", "Value"},
		parent=sheet,
		cellPos=(0, 0),
		cellTable=sheet,
		text="hello",
		caretOffset=-1,
	),
)
fake.nodes[sheet].cells[(0, 0)] = cell
panel = fake.add(
	"/lo/cell/editPanel",
	FakeInfo(
		role="panel",
		name="Cell A1",
		states={"enabled", "sensitive", "showing", "visible"},
		parent=doc,
	),
)
para = fake.add(
	"/lo/cell/editPara",
	FakeInfo(
		role="paragraph",
		states={"active", "editable", "enabled", "focusable", "focused", "multi-line", "sensitive", "showing", "visible"},
		interfaces={"Accessible", "Component", "Text", "EditableText"},
		parent=panel,
		text="hello",
		caretOffset=5,
	),
)
textFrame = fake.add(
	"/lo/cell/textFrame",
	FakeInfo(role="text frame", states={"enabled", "sensitive", "showing", "visible"}, parent=doc),
)
frameChild = fake.add(
	"/lo/cell/textFrame/p",
	FakeInfo(
		role="paragraph",
		states={"editable", "enabled", "focusable", "focused", "sensitive", "showing", "visible"},
		interfaces={"Accessible", "Component", "Text", "EditableText"},
		parent=textFrame,
		text="tf",
	),
)
editbar = fake.add(
	"/lo/cell/editbar",
	FakeInfo(role="editbar", states={"enabled", "sensitive", "showing", "visible"}, parent=doc),
)
barChild = fake.add(
	"/lo/cell/editbar/p",
	FakeInfo(
		role="paragraph",
		states={"editable", "enabled", "focusable", "focused", "sensitive", "showing", "visible"},
		interfaces={"Accessible", "Component", "Text", "EditableText"},
		parent=editbar,
		text="eb",
	),
)

cellObj = AtSpi(node=cell)
api.setFocusObject(cellObj)
eventHandler.lastQueuedFocusObject = cellObj
handler._setForeground(frame)

queuedFocus = []
origQueueEvent = eventHandler.queueEvent
def recQueue(eventName, obj, **kw):
	if eventName == "gainFocus":
		queuedFocus.append(obj)
		eventHandler.lastQueuedFocusObject = obj
	origQueueEvent(eventName, obj, **kw)
eventHandler.queueEvent = recQueue

rawPanel = handler._rawFocusCandidate(("object:state-changed:focused", panel, 1, 0, None))
rawTextFrame = handler._rawFocusCandidate(("object:state-changed:focused", textFrame, 1, 0, None))
rawEditbar = handler._rawFocusCandidate(("object:state-changed:focused", editbar, 1, 0, None))
rawBlur = handler._rawFocusCandidate(("object:state-changed:focused", panel, 0, 0, None))

spoken.clear()
with handler._queueLock:
	handler._queue.clear()
	handler._queue.append(("object:state-changed:focused", panel, 1, 0, None))
handler.pumpAll()

focusedObj = queuedFocus[-1] if queuedFocus else None

fake.nodes[para].states.discard("focused")
rawNoFocusedChild = handler._rawFocusCandidate(("object:state-changed:focused", panel, 1, 0, None))

result = {
	"rawPanel": rawPanel == para,
	"rawTextFrame": rawTextFrame == frameChild,
	"rawEditbar": rawEditbar == barChild,
	"rawBlur": rawBlur is None,
	"rawNoFocusedChild": rawNoFocusedChild is None,
	"queuedPara": getattr(focusedObj, "node", None) == para,
	"editableState": focusedObj is not None and State.EDITABLE in focusedObj.states,
	"spoken": list(spoken),
}
"""
	)
	done = harness.runChild(tmp_path, code, timeout=30)
	done.assertClean()
	v = done.value
	assert v["rawPanel"] is True, v
	assert v["rawTextFrame"] is True, v
	assert v["rawEditbar"] is True, v
	assert v["rawBlur"] is True, v
	assert v["rawNoFocusedChild"] is True, v
	assert v["queuedPara"] is True, v
	assert v["editableState"] is True, v


def test_impressSlideElementsAndTextBoxes(tmp_path: Path):
	"""#150: Tabbing between Impress slide shapes and text boxes focuses and reads contents."""
	code = (
		PREAMBLE
		+ """
app = fake.add(ROOT_PATH, FakeInfo(role="application", name="soffice.bin"))
frame = fake.add(
	"/lo/imp_frame",
	FakeInfo(role="frame", states={"active", "enabled", "sensitive", "showing", "visible"}, parent=app),
)
pres = fake.add(
	"/lo/pres",
	FakeInfo(
		role="document presentation",
		name="Slide 1",
		states={"enabled", "focusable", "focused", "sensitive", "showing", "visible"},
		interfaces={"Accessible", "Component", "Selection"},
		parent=frame,
	),
)
shape1 = fake.add(
	"/lo/shape1",
	FakeInfo(
		role="shape",
		name="Title Box",
		states={"enabled", "focusable", "selectable", "selected", "sensitive", "showing", "visible"},
		parent=pres,
	),
)
fake.add(
	"/lo/shape1/p1",
	FakeInfo(
		role="paragraph",
		interfaces={"Accessible", "Component", "Text"},
		parent=shape1,
		text="Quarterly Review",
	),
)
shape2 = fake.add(
	"/lo/shape2",
	FakeInfo(
		role="text frame",
		name="Body Box",
		states={"enabled", "focusable", "selectable", "sensitive", "showing", "visible"},
		parent=pres,
	),
)
fake.add(
	"/lo/shape2/p1",
	FakeInfo(role="paragraph", interfaces={"Accessible", "Component", "Text"}, parent=shape2, text="Point 1"),
)
fake.add(
	"/lo/shape2/p2",
	FakeInfo(role="paragraph", interfaces={"Accessible", "Component", "Text"}, parent=shape2, text="Point 2"),
)

handler._setForeground(frame)
queued = []
origQueueEvent = eventHandler.queueEvent
def captureQueue(eventName, obj, **kw):
	if eventName == "gainFocus":
		queued.append(obj)
		eventHandler.lastQueuedFocusObject = obj
	origQueueEvent(eventName, obj, **kw)
eventHandler.queueEvent = captureQueue

with handler._queueLock:
	handler._queue.clear()
	handler._queue.append(("object:state-changed:selected", shape1, 1, 0, None))
handler.pumpAll()

firstObj = queued[-1]
firstSpeech = [
	s for s in speech.getObjectSpeech(firstObj, reason=OutputReason.FOCUS) if isinstance(s, str)
]

fake.nodes[shape1].states.discard("selected")
fake.nodes[shape2].states.add("selected")
fake.nodes[pres].selectedChildren = [shape2]
with handler._queueLock:
	handler._queue.clear()
	handler._queue.append(("object:active-descendant-changed", pres, 0, 0, shape2))
handler.pumpAll()

secondObj = queued[-1]
secondSpeech = [
	s for s in speech.getObjectSpeech(secondObj, reason=OutputReason.FOCUS) if isinstance(s, str)
]

result = {
	"firstRole": firstObj.role.name,
	"firstValue": firstObj.value,
	"firstSpeech": firstSpeech,
	"secondRole": secondObj.role.name,
	"secondValue": secondObj.value,
	"secondSpeech": secondSpeech,
}
"""
	)
	done = harness.runChild(tmp_path, code, timeout=30)
	done.assertClean()
	v = done.value
	assert v["firstRole"] == "SHAPE", v
	assert v["firstValue"] == "Quarterly Review", v
	assert any("Title Box" in s for s in v["firstSpeech"]), v["firstSpeech"]
	assert any("Quarterly Review" in s for s in v["firstSpeech"]), v["firstSpeech"]

	assert v["secondRole"] == "TEXTFRAME", v
	assert v["secondValue"] == "Point 1\\nPoint 2" or v["secondValue"] == "Point 1\nPoint 2", v
	assert any("Body Box" in s for s in v["secondSpeech"]), v["secondSpeech"]
	assert any("Point 1" in s and "Point 2" in s for s in v["secondSpeech"]), v["secondSpeech"]


def test_libreofficeBrowseModeWithNVDAPlusSpace(tmp_path: Path):
	"""#151: LibreOffice documents start in editing mode and enter browse mode via NVDA+Space."""
	code = (
		PREAMBLE
		+ """
from unittest.mock import patch

app = fake.add(ROOT_PATH, FakeInfo(role="application", name="soffice.bin"))
frame = fake.add(
	"/lo/frame",
	FakeInfo(role="frame", states={"active", "enabled", "sensitive", "showing", "visible"}, parent=app),
)
writerDoc = fake.add(
	"/lo/writer_doc",
	FakeInfo(
		role="document text",
		states={"editable", "enabled", "focusable", "showing", "visible"},
		interfaces={"Accessible", "Component", "Document", "Text"},
		parent=frame,
	),
)
calcDoc = fake.add(
	"/lo/calc_doc",
	FakeInfo(
		role="document spreadsheet",
		states={"enabled", "focusable", "showing", "visible"},
		interfaces={"Accessible", "Component", "Document"},
		parent=frame,
	),
)
presDoc = fake.add(
	"/lo/pres_doc",
	FakeInfo(
		role="document presentation",
		states={"enabled", "focusable", "showing", "visible"},
		interfaces={"Accessible", "Component", "Document"},
		parent=frame,
	),
)
para = fake.add(
	"/lo/writer_doc/p1",
	FakeInfo(
		role="paragraph",
		states={
			"editable",
			"enabled",
			"focusable",
			"focused",
			"multi-line",
			"sensitive",
			"showing",
			"visible",
		},
		interfaces={"Accessible", "Component", "Text", "EditableText"},
		parent=writerDoc,
		text="Hello browse mode",
		caretOffset=0,
	),
)

docObj = AtSpi(node=writerDoc)
calcObj = AtSpi(node=calcDoc)
presObj = AtSpi(node=presDoc)
paraObj = AtSpi(node=para)

api.setFocusObject(paraObj)

with patch.object(AtSpiBuffer, "prepare", lambda self: setattr(self, "shouldPrepare", False)):
	g = keyboardHandler.KeyboardInputGesture.fromName("NVDA+space")
	globalCommands.commands.script_toggleVirtualBufferPassThrough(g)
	ti = paraObj.treeInterceptor
	afterFirstToggle = (
		ti is not None,
		getattr(ti, "passThrough", None),
		getattr(ti, "disableAutoPassThrough", None),
	)
	stayInBrowseFocus = ti.shouldPassThrough(paraObj, reason=OutputReason.FOCUS) if ti else None
	stayInBrowseCaret = ti.shouldPassThrough(paraObj, reason=OutputReason.CARET) if ti else None

	# Toggle into focus mode, then back to browse mode, and ensure browse mode still holds.
	globalCommands.commands.script_toggleVirtualBufferPassThrough(g)
	focusModeState = getattr(ti, "passThrough", None)
	globalCommands.commands.script_toggleVirtualBufferPassThrough(g)
	backToBrowseState = getattr(ti, "passThrough", None)
	stillHoldsBrowse = ti.shouldPassThrough(paraObj, reason=OutputReason.FOCUS) if ti else None
	if ti is not None:
		treeInterceptorHandler.killTreeInterceptor(ti)

info = AtSpiBufferTextInfo.__new__(AtSpiBufferTextInfo)
normPara = info._normalizeControlField(
	{
		"role": str(Role.PARAGRAPH.value),
		"atspi::role": "paragraph",
		f"state_{State.EDITABLE.value}": "1",
		f"state_{State.MULTILINE.value}": "1",
		f"state_{State.FOCUSABLE.value}": "1",
	},
)
normHeading = info._normalizeControlField(
	{
		"role": str(Role.HEADING.value),
		"atspi::role": "heading",
		f"state_{State.EDITABLE.value}": "1",
		f"state_{State.MULTILINE.value}": "1",
		"level": "1",
	},
)

result = {
	"defaultCreateWriter": docObj.shouldCreateTreeInterceptor,
	"defaultCreateCalc": calcObj.shouldCreateTreeInterceptor,
	"defaultCreatePres": presObj.shouldCreateTreeInterceptor,
	"afterFirstToggle": afterFirstToggle,
	"stayInBrowseFocus": stayInBrowseFocus,
	"stayInBrowseCaret": stayInBrowseCaret,
	"focusModeState": focusModeState,
	"backToBrowseState": backToBrowseState,
	"stillHoldsBrowse": stillHoldsBrowse,
	"paraStates": sorted(s.name for s in normPara["states"]),
	"headingStates": sorted(s.name for s in normHeading["states"]),
}
"""
	)
	done = harness.runChild(tmp_path, code, timeout=30)
	done.assertClean()
	v = done.value
	assert v["defaultCreateWriter"] is False, v
	assert v["defaultCreateCalc"] is False, v
	assert v["defaultCreatePres"] is False, v
	assert v["afterFirstToggle"] == [True, False, True], v
	assert v["stayInBrowseFocus"] is False, v
	assert v["stayInBrowseCaret"] is False, v
	assert v["focusModeState"] is True, v
	assert v["backToBrowseState"] is False, v
	assert v["stillHoldsBrowse"] is False, v
	assert "EDITABLE" not in v["paraStates"] and "MULTILINE" not in v["paraStates"], v
	assert "EDITABLE" not in v["headingStates"] and "MULTILINE" not in v["headingStates"], v


#: Tables a GTK 3 tree view, LibreOffice Calc and Writer give, read by AT-SPI's own classes.
TABLES_CHILD = (
	"""
import NVDAHelper  # noqa: F401
import characterProcessing
import config
import languageHandler
import nvwave
import speech
import speechDictHandler
import textInfos
from controlTypes import OutputReason, Role, State
from linuxPlatform.atspi import client as atspiClient
from linuxPlatform.atspi import handler
from linuxPlatform.atspi.client import Node
from NVDAObjects.AtSpi import AtSpi
from NVDAObjects.AtSpi import textInfo as atspiTextInfoModule
from NVDAObjects.AtSpi.deletion import DeletionEcho
from NVDAObjects.behaviors import EditableTextWithAutoSelectDetection

languageHandler.setLanguage("en")
nvwave.initialize()
speechDictHandler.initialize()
characterProcessing.initialize()
config.conf["speech"]["synth"] = "silence"
speech.initialize()


"""
	+ CLIENT
	+ """
atspiClient.client = fake
# Not soffice.bin's: these objects are read as AT-SPI's own, with no app module of LibreOffice's.
fake.processID = lambda node: os.getpid()
atspiTextInfoModule.TextSource = FakeTextSource
handler.registerObject = lambda obj: None
handler.desktopNode = lambda: Node(":1.0", "/org/a11y/atspi/accessible/root", None)
handler.getObject = lambda node: AtSpi(node=node)

app = fake.add("/app", FakeInfo(role="application", name="soffice.bin"))
frame = fake.add("/frame", FakeInfo(role="frame", name="Untitled 1 - LibreOffice Calc", parent=app))

# 1. LibreOffice Calc spreadsheet: document spreadsheet -> table (1048576x16384, manages-descendants, no toolkit attr)
doc = fake.add("/calc/doc", FakeInfo(role="document spreadsheet", name="Untitled 1", parent=frame))
sheet = fake.add(
	"/calc/sheet",
	FakeInfo(
		role="table",
		name="Sheet1",
		states=frozenset({"enabled", "focusable", "focused", "manages-descendants", "sensitive", "showing", "visible"}),
		interfaces=frozenset({"Accessible", "Component", "Selection", "Table"}),
		attributes={},
		parent=doc,
		tableSize=(1048576, 16384),
	),
)
cellStates = frozenset(
	{"editable", "enabled", "focusable", "focused", "multi-line", "selectable", "sensitive", "showing", "transient", "visible"}
)
cellIfaces = frozenset({"Accessible", "Component", "TableCell", "Text", "Value"})
calcCells = {}
for rowIdx, rowNum in enumerate((1, 2)):
	for colIdx, colLetter in enumerate(("A", "B", "C", "D")):
		coord = f"{colLetter}{rowNum}"
		text = ""
		attrs = {}
		if coord == "B1":
			text = "Total"
		elif coord == "B2":
			text = "42"
			attrs = {"Formula": "=SUM(A1:A10)"}
		cellNode = fake.add(
			f"/calc/cell/{coord}",
			FakeInfo(
				role="table cell",
				name=coord,
				states=cellStates,
				interfaces=cellIfaces,
				attributes=attrs,
				parent=sheet,
				cellPos=(rowIdx, colIdx),
				cellTable=sheet,
				text=text,
			),
		)
		fake.nodes[sheet].cells[(rowIdx, colIdx)] = cellNode
		calcCells[coord] = cellNode

# 1b. A spreadsheet table that ALSO sets toolkit=gtk (e.g. a native GTK widget inside document spreadsheet)
doc2 = fake.add("/calc2/doc", FakeInfo(role="document spreadsheet", name="Sheet doc", parent=frame))
sheet2 = fake.add(
	"/calc2/sheet",
	FakeInfo(
		role="table",
		name="Sheet2",
		states=frozenset({"enabled", "focusable", "manages-descendants", "sensitive", "showing", "visible"}),
		interfaces=frozenset({"Accessible", "Component", "Table"}),
		attributes={"toolkit": "gtk"},
		parent=doc2,
		tableSize=(100, 10),
	),
)
sheet2Cell = fake.add(
	"/calc2/cell/A1",
	FakeInfo(
		role="table cell",
		name="A1",
		states=cellStates,
		interfaces=cellIfaces,
		parent=sheet2,
		cellPos=(0, 0),
		cellTable=sheet2,
		text="Hello",
	),
)
fake.nodes[sheet2].cells[(0, 0)] = sheet2Cell

# 1c. A wide >64 column GTK table without a document ancestor
wideGrid = fake.add(
	"/wide/grid",
	FakeInfo(
		role="table",
		name="Grid",
		states=frozenset({"enabled", "focusable", "manages-descendants", "sensitive", "showing", "visible"}),
		interfaces=frozenset({"Accessible", "Component", "Table"}),
		attributes={"toolkit": "gtk"},
		parent=frame,
		tableSize=(500, 256),
	),
)
wideCell = fake.add(
	"/wide/cell/A1",
	FakeInfo(
		role="table cell",
		name="A1",
		states=frozenset({"enabled", "focusable", "focused", "sensitive", "showing", "visible"}),
		interfaces=frozenset({"Accessible", "Component", "TableCell"}),
		parent=wideGrid,
		cellPos=(0, 0),
		cellTable=wideGrid,
	),
)
fake.nodes[wideGrid].cells[(0, 0)] = wideCell

# 1d. Edit mode paragraph inside Calc spreadsheet (must still get EditableTextWithAutoSelectDetection)
editPara = fake.add(
	"/calc/edit",
	FakeInfo(
		role="paragraph",
		name="",
		states=frozenset({"editable", "enabled", "focusable", "focused", "multi-line", "sensitive", "showing", "visible"}),
		interfaces=frozenset({"Accessible", "Component", "Text"}),
		parent=doc,
		text="Editing",
		caretOffset=7,
	),
)

# 2. LibreOffice Writer 3x3 document table (small column count, inside document text, no toolkit attr)
writerDoc = fake.add("/writer/doc", FakeInfo(role="document text", name="Document", parent=frame))
writerTable = fake.add(
	"/writer/table",
	FakeInfo(
		role="table",
		name="Table1",
		states=frozenset({"enabled", "focusable", "manages-descendants", "sensitive", "showing", "visible"}),
		interfaces=frozenset({"Accessible", "Component", "Table"}),
		attributes={},
		parent=writerDoc,
		tableSize=(3, 3),
	),
)
writerCell0 = fake.add(
	"/writer/c0",
	FakeInfo(
		role="table cell",
		name="First",
		states=frozenset({"enabled", "focusable", "focused", "sensitive", "showing", "visible"}),
		interfaces=frozenset({"Accessible", "Component", "TableCell"}),
		parent=writerTable,
		cellPos=(0, 0),
		cellTable=writerTable,
	),
)
writerCell1 = fake.add(
	"/writer/c1",
	FakeInfo(
		role="table cell",
		name="Second",
		states=frozenset({"enabled", "focusable", "sensitive", "showing", "visible"}),
		interfaces=frozenset({"Accessible", "Component", "TableCell"}),
		parent=writerTable,
		cellPos=(0, 1),
		cellTable=writerTable,
	),
)
fake.nodes[writerTable].cells[(0, 0)] = writerCell0
fake.nodes[writerTable].cells[(0, 1)] = writerCell1

# 3. Native GTK 3 GtkTreeView (3-column list view & 1-column tree view)
gtkPanel = fake.add("/gtk/panel", FakeInfo(role="filler", parent=frame))
listView = fake.add(
	"/gtk/list",
	FakeInfo(
		role="table",
		name="Files",
		states=frozenset({"enabled", "focusable", "manages-descendants", "sensitive", "showing", "visible"}),
		interfaces=frozenset({"Accessible", "Component", "Selection", "Table"}),
		attributes={"toolkit": "gtk"},
		parent=gtkPanel,
		tableSize=(2, 3),
		columnHeaders={1: "Name", 2: "Size"},
	),
)
lv0 = fake.add(
	"/gtk/list/c0",
	FakeInfo(
		role="table cell",
		name="",
		states=frozenset({"checked", "enabled", "focusable", "selectable", "selected", "sensitive", "showing", "visible"}),
		interfaces=frozenset({"Accessible", "Component", "TableCell"}),
		parent=listView,
		cellPos=(0, 0),
		cellTable=listView,
	),
)
lv1 = fake.add(
	"/gtk/list/c1",
	FakeInfo(
		role="table cell",
		name="a.txt",
		states=frozenset({"enabled", "focusable", "focused", "selectable", "selected", "sensitive", "showing", "visible"}),
		interfaces=frozenset({"Accessible", "Component", "TableCell", "Text"}),
		parent=listView,
		cellPos=(0, 1),
		cellTable=listView,
	),
)
lv2 = fake.add(
	"/gtk/list/c2",
	FakeInfo(
		role="table cell",
		name="6 bytes",
		states=frozenset({"enabled", "focusable", "selectable", "selected", "sensitive", "showing", "visible"}),
		interfaces=frozenset({"Accessible", "Component", "TableCell", "Text"}),
		parent=listView,
		cellPos=(0, 2),
		cellTable=listView,
	),
)
fake.nodes[listView].cells[(0, 0)] = lv0
fake.nodes[listView].cells[(0, 1)] = lv1
fake.nodes[listView].cells[(0, 2)] = lv2

treeView = fake.add(
	"/gtk/tree",
	FakeInfo(
		role="tree table",
		name="Folders",
		states=frozenset({"enabled", "focusable", "manages-descendants", "sensitive", "showing", "visible"}),
		interfaces=frozenset({"Accessible", "Component", "Selection", "Table"}),
		attributes={"toolkit": "gtk"},
		parent=gtkPanel,
		tableSize=(5, 1),
	),
)
tv0 = fake.add(
	"/gtk/tree/c0",
	FakeInfo(
		role="table cell",
		name="Home",
		states=frozenset({"enabled", "focusable", "focused", "selectable", "selected", "sensitive", "showing", "visible"}),
		interfaces=frozenset({"Accessible", "Component", "TableCell"}),
		parent=treeView,
		cellPos=(0, 0),
		cellTable=treeView,
	),
)
fake.nodes[treeView].cells[(0, 0)] = tv0


def spokenText(obj) -> list[str]:
	return [item for item in speech.getObjectSpeech(obj, reason=OutputReason.FOCUS) if isinstance(item, str)]


sheetObj = AtSpi(node=sheet)
a1Obj = AtSpi(node=calcCells["A1"])
b1Obj = AtSpi(node=calcCells["B1"])
b2Obj = AtSpi(node=calcCells["B2"])
c2Obj = AtSpi(node=calcCells["C2"])

a1Speech = spokenText(a1Obj)
b1Speech = spokenText(b1Obj)
b2Speech = spokenText(b2Obj)
c2Speech = spokenText(c2Obj)

# Verify review TextInfo on populated cell B1
b1Info = b1Obj.makeTextInfo(textInfos.POSITION_FIRST)
b1Info.expand(textInfos.UNIT_LINE)
b1LineText = b1Info.text

# Verify multi-cell selection reports State.SELECTED
fake.nodes[sheet].selectedCount = 2
b1MultiObj = AtSpi(node=calcCells["B1"])
b1MultiSelected = State.SELECTED in b1MultiObj.states
fake.nodes[sheet].selectedCount = 0

sheet2Obj = AtSpi(node=sheet2)
sheet2CellObj = AtSpi(node=sheet2Cell)
wideGridObj = AtSpi(node=wideGrid)
wideCellObj = AtSpi(node=wideCell)
editParaObj = AtSpi(node=editPara)
writerTableObj = AtSpi(node=writerTable)
writerCellObj = AtSpi(node=writerCell0)
listViewObj = AtSpi(node=listView)
listItemObj = AtSpi(node=lv1)
treeViewObj = AtSpi(node=treeView)
treeItemObj = AtSpi(node=tv0)

result = {
	"sheetRole": sheetObj.role.name,
	"a1Role": a1Obj.role.name,
	"a1IsEditable": isinstance(a1Obj, EditableTextWithAutoSelectDetection),
	"a1IsDeletionEcho": isinstance(a1Obj, DeletionEcho),
	"a1Speech": a1Speech,
	"b1Speech": b1Speech,
	"b2Speech": b2Speech,
	"c2Speech": c2Speech,
	"b1LineText": b1LineText,
	"b1MultiSelected": b1MultiSelected,
	"sheet2Role": sheet2Obj.role.name,
	"sheet2CellRole": sheet2CellObj.role.name,
	"sheet2CellSpeech": spokenText(sheet2CellObj),
	"wideGridRole": wideGridObj.role.name,
	"wideCellRole": wideCellObj.role.name,
	"editParaIsEditable": isinstance(editParaObj, EditableTextWithAutoSelectDetection),
	"writerTableRole": writerTableObj.role.name,
	"writerCellRole": writerCellObj.role.name,
	"writerCellSpeech": spokenText(writerCellObj),
	"listViewRole": listViewObj.role.name,
	"listItemRole": listItemObj.role.name,
	"listItemName": listItemObj.name,
	"treeViewRole": treeViewObj.role.name,
	"treeItemRole": treeItemObj.role.name,
}
"""
)


def test_spreadsheetAndDocumentTablesAnnounceOnlyActiveCell(tmp_path: Path):
	"""LibreOffice Calc under GTK 3 reports its sheet as a table with manages-descendants under a document
	spreadsheet ancestor, and its cells as table cells named by their coordinates ("A1", "B1", ...).
	Unlike a native GtkTreeView list, a spreadsheet or document table keeps Role.TABLE and
	Role.TABLECELL and announces only the active cell, not several columns across the row; a cell being
	moved over is no edit field, while the paragraph that edits it is."""
	done = harness.runChild(tmp_path, TABLES_CHILD, timeout=30)
	done.assertClean()
	v = done.value

	# LibreOffice Calc sheet and cells
	assert v["sheetRole"] == "TABLE", v
	assert v["a1Role"] == "TABLECELL", v
	assert v["a1IsEditable"] is False, v
	assert v["a1IsDeletionEcho"] is False, v

	# Moving across Calc cells announces only the active cell, never adjacent coordinates or noisy states.
	assert v["a1Speech"] == ["A1"], v["a1Speech"]
	assert v["b1Speech"] == ["Total", "B1"], v["b1Speech"]
	assert v["b1LineText"] == "Total", v

	assert "B2" in v["b2Speech"] and "42" in v["b2Speech"], v["b2Speech"]
	assert any("formula" in part.lower() for part in v["b2Speech"]), v["b2Speech"]
	assert all("A2" not in part and "C2" not in part for part in v["b2Speech"]), v["b2Speech"]

	assert v["c2Speech"] == ["C2"], v["c2Speech"]

	assert v["b1MultiSelected"] is True, v

	# Spreadsheet table with toolkit=gtk still stays TABLE / TABLECELL
	assert v["sheet2Role"] == "TABLE", v
	assert v["sheet2CellRole"] == "TABLECELL", v
	assert "A1" in v["sheet2CellSpeech"] and "Hello" in v["sheet2CellSpeech"], v["sheet2CellSpeech"]

	# Wide grid (>64 columns) without document ancestor stays TABLE / TABLECELL
	assert v["wideGridRole"] == "TABLE", v
	assert v["wideCellRole"] == "TABLECELL", v

	# Cell edit paragraph still receives EditableTextWithAutoSelectDetection
	assert v["editParaIsEditable"] is True, v

	# Writer 3x3 document table stays TABLE / TABLECELL, not TableRowItem
	assert v["writerTableRole"] == "TABLE", v
	assert v["writerCellRole"] == "TABLECELL", v
	assert "First" in v["writerCellSpeech"] and all("Second" not in p for p in v["writerCellSpeech"]), v[
		"writerCellSpeech"
	]

	# Native GTK 3 GtkTreeView list & tree still keep LIST/LISTITEM and TREEVIEW/TREEVIEWITEM
	assert v["listViewRole"] == "LIST", v
	assert v["listItemRole"] == "LISTITEM", v
	assert v["listItemName"] == "a.txt; Size: 6 bytes", v
	assert v["treeViewRole"] == "TREEVIEW", v
	assert v["treeItemRole"] == "TREEVIEWITEM", v


def test_calcCellLocationUsesWindowExtentsFromTopLevelFrame(tmp_path: Path):
	"""LibreOffice's AT-SPI SCREEN extents for descendants of its window can sit above the widget they
	describe; a Calc cell's WINDOW extents measured from the top-level frame's screen origin give its
	actual screen rectangle for Visual Highlight and the navigator object."""
	code = (
		PREAMBLE
		+ """
app = fake.add(ROOT_PATH, FakeInfo(role="application", name="soffice.bin"))
frame = fake.add(
	"/lo/frame",
	FakeInfo(
		role="frame",
		name="Book.ods - LibreOffice Calc",
		states={"active", "enabled", "sensitive", "showing", "visible"},
		parent=app,
		extents=(116, 56, 1008, 728),
	),
)
doc = fake.add(
	"/lo/doc",
	FakeInfo(
		role="document spreadsheet",
		name="Book",
		states={"enabled", "focusable", "showing", "visible"},
		interfaces={"Accessible", "Component", "Document"},
		parent=frame,
	),
)
sheet = fake.add(
	"/lo/sheet",
	FakeInfo(
		role="table",
		name="Sheet1",
		states={"enabled", "focusable", "manages-descendants", "showing", "visible"},
		interfaces={"Accessible", "Component", "Selection", "Table"},
		parent=doc,
		tableSize=(100, 100),
	),
)
cell = fake.add(
	"/lo/cell/A1",
	FakeInfo(
		role="table cell",
		name="A1",
		states={
			"editable",
			"enabled",
			"focusable",
			"focused",
			"multi-line",
			"sensitive",
			"showing",
			"visible",
		},
		interfaces={"Accessible", "Component", "TableCell", "Text"},
		parent=sheet,
		cellPos=(0, 0),
		cellTable=sheet,
		text="Cell",
		extents=(156, 221, 82, 17),
		windowExtents=(40, 192, 82, 17),
	),
)
fake.nodes[sheet].cells[(0, 0)] = cell
cellObj = AtSpi(node=cell)
location = cellObj.location
result = {
	"hasOverlay": "CalcCellOverlay" in type(cellObj).__name__,
	"left": location.left,
	"top": location.top,
	"width": location.width,
	"height": location.height,
}
"""
	)
	done = harness.runChild(tmp_path, code, timeout=30)
	done.assertClean()
	assert done.value == {
		"hasOverlay": True,
		"left": 156,
		"top": 248,
		"width": 82,
		"height": 17,
	}, done.value
