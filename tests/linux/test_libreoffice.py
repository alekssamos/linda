"""Regression tests for LibreOffice Writer, Calc, Impress, and browse mode (issues #143, #147-#151)."""

from pathlib import Path

import harness

PREAMBLE = """
from dataclasses import dataclass, field
import os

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
from NVDAObjects.AtSpi import AtSpi, Desktop, SpreadsheetCell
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
	cellTable: Node | None = None
	selectedCount: int = 0
	selectedChildren: list[Node] = field(default_factory=list)
	text: str = ""
	caretOffset: int = -1
	textAttributes: dict[str, str] = field(default_factory=dict)


class FakeClient:
	def __init__(self) -> None:
		self.nodes: dict[Node, FakeInfo] = {}
		self._apps: list[Node] = []
		self._listener = None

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
		return ""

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

	def extents(self, node: Node):
		return (0, 0, 200, 40)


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


def test_writerParagraphNavigationAndHeadings(tmp_path: Path):
	"""#147: Writer paragraphs speak line text without 'paragraph multi line editable'."""
	code = (
		PREAMBLE
		+ """
from appModules.soffice import LibreOfficeParagraph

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
p1AppMod = p1Obj.appModule.appModuleName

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
	"appMod": p1AppMod,
	"p2AppMod": p2Obj.appModule.appModuleName,
	"isLoPara": isinstance(p1Obj, LibreOfficeParagraph),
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
	assert v["appMod"] == "soffice", v
	assert v["p2AppMod"] == "soffice", v
	assert v["isLoPara"] is True, v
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
from appModules.soffice import CalcCellOverlay, LibreOfficeParagraph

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
	"isOverlay": isinstance(cellObj, CalcCellOverlay),
	"isSpreadsheetCell": isinstance(cellObj, SpreadsheetCell),
	"notEditingEditable": notEditingEditable,
	"notEditingFocusEditable": notEditingFocusEditable,
	"sentArrows": sentArrows,
	"editingEditable": editingEditable,
	"editingFocusEditable": editingFocusEditable,
	"rightSpoken": rightSpoken,
	"endedFocusEditable": endedFocusEditable,
	"childIsPara": isinstance(childFocused, LibreOfficeParagraph),
	"childNode": getattr(childFocused, "node", None) == editPara,
}
"""
	)
	done = harness.runChild(tmp_path, code, timeout=30)
	done.assertClean()
	v = done.value
	assert v["isOverlay"] is True, v
	assert v["isSpreadsheetCell"] is True, v
	assert v["notEditingEditable"] is False, v
	assert v["notEditingFocusEditable"] is False, v
	assert v["sentArrows"] == ["downArrow"], v
	assert v["editingEditable"] is True, v
	assert v["editingFocusEditable"] is True, v
	assert any("l" in s.lower() for s in v["rightSpoken"]), v["rightSpoken"]
	assert v["endedFocusEditable"] is False, v
	assert v["childIsPara"] is True, v
	assert v["childNode"] is True, v


def test_impressSlideElementsAndTextBoxes(tmp_path: Path):
	"""#150: Tabbing between Impress slide shapes and text boxes focuses and reads contents."""
	code = (
		PREAMBLE
		+ """
from appModules.soffice import ImpressShape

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
	"firstIsShape": isinstance(firstObj, ImpressShape),
	"firstRole": firstObj.role.name,
	"firstValue": firstObj.value,
	"firstSpeech": firstSpeech,
	"secondIsShape": isinstance(secondObj, ImpressShape),
	"secondRole": secondObj.role.name,
	"secondValue": secondObj.value,
	"secondSpeech": secondSpeech,
}
"""
	)
	done = harness.runChild(tmp_path, code, timeout=30)
	done.assertClean()
	v = done.value
	assert v["firstIsShape"] is True, v
	assert v["firstRole"] == "SHAPE", v
	assert v["firstValue"] == "Quarterly Review", v
	assert any("Title Box" in s for s in v["firstSpeech"]), v["firstSpeech"]
	assert any("Quarterly Review" in s for s in v["firstSpeech"]), v["firstSpeech"]

	assert v["secondIsShape"] is True, v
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
	"writerCls": docObj.treeInterceptorClass is AtSpiBuffer,
	"calcCls": calcObj.treeInterceptorClass is AtSpiBuffer,
	"presCls": presObj.treeInterceptorClass is AtSpiBuffer,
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
	assert v["writerCls"] is True, v
	assert v["calcCls"] is True, v
	assert v["presCls"] is True, v
	assert v["afterFirstToggle"] == [True, False, True], v
	assert v["stayInBrowseFocus"] is False, v
	assert v["stayInBrowseCaret"] is False, v
	assert v["focusModeState"] is True, v
	assert v["backToBrowseState"] is False, v
	assert v["stillHoldsBrowse"] is False, v
	assert "EDITABLE" not in v["paraStates"] and "MULTILINE" not in v["paraStates"], v
	assert "EDITABLE" not in v["headingStates"] and "MULTILINE" not in v["headingStates"], v
