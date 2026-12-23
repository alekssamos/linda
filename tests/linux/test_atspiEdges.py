"""AT-SPI objects given what toolkits and pages can give, with stand-ins for the client, so that no program
is needed, and the property caches under them emptied while another thread makes objects."""

from pathlib import Path

import harness

#: A cell of a table with no TableCell interface, as ATK's own tables and Evolution's message list have.
CELL_TABLE_CHILD = """
from linuxPlatform.atspi.client import Client, Node

table = Node(":1.5", "/table", None)
cell = Node(":1.5", "/table/cell", None)


class StandIn(Client):
	def __init__(self):
		pass

	def interfaces(self, node):
		return frozenset({"Accessible", "Table"} if node == table else {"Accessible"})

	def parent(self, node):
		return table if node == cell else None


result = StandIn().cellTable(cell) == table
"""


def test_aCellWithoutTableCellNamesItsTable(tmp_path: Path):
	"""The table of a cell with no TableCell is its parent, as cellPosition has it, so that a row of
	Evolution's message list is given its place among the rows."""
	done = harness.runChild(tmp_path, CELL_TABLE_CHILD, prepare="config", timeout=60)
	done.assertClean()
	assert done.value is True


#: The keyboard shortcut of objects whose aria-keyshortcuts is given, or is nothing but spaces.
SHORTCUT_CHILD = """
# First, which settles the import cycle that api's own imports enter.
import eventHandler  # noqa: F401
from NVDAObjects.AtSpi import AtSpi

result = {}
for name, given in (("one", "Alt+N Control+N"), ("spaces", "  ")):
	# Made without NVDAObject's construction, which would ask the bus about it.
	obj = object.__new__(AtSpi)
	obj.atspiAttributes = {"keyshortcuts": given}
	obj.atspiInterfaces = frozenset()
	result[name] = obj._get_keyboardShortcut()
"""


def test_aShortcutOfSpacesIsNoShortcut(tmp_path: Path):
	"""aria-keyshortcuts of nothing but spaces gives no shortcut, rather than raising IndexError each time
	the object is spoken; the first of several is still given."""
	done = harness.runChild(tmp_path, SHORTCUT_CHILD, prepare="config", timeout=60)
	done.assertClean()
	assert done.value["spaces"] is None, done.value
	assert done.value["one"], done.value


def test_wordReviewWhenTheLineIsShorterThanItsReportedRange(tmp_path: Path):
	"""A stale line end can still encompass a word offset beyond the text the toolkit returned."""
	code = """
from types import SimpleNamespace

import eventHandler  # noqa: F401
from NVDAObjects.AtSpi.textInfo import AtspiTextInfo

info = object.__new__(AtspiTextInfo)
info.textSourceCache = SimpleNamespace(
	unit="codepoints",
	stringAtOffset=lambda offset, unit: (2, 8, "hi"),
	characterCount=lambda: 8,
)
info._shown = lambda text: text
info._getEffectiveWordSegFlag = lambda: None
result = info._getOwnWordOffsets(6)
"""
	done = harness.runChild(tmp_path, code, prepare="config", timeout=60)
	done.assertClean()
	assert done.value == [6, 7]


#: A Chromium editor's text with a child whose text reaches the limit of what is read, and more after it.
EDITOR_CHILD = """
# First, which settles the import cycle that api's own imports enter.
import eventHandler  # noqa: F401
from linuxPlatform.atspi.client import Node, NodeGone
from NVDAObjects.AtSpi import chromium

root, first, second = (Node(":1.5", path, None) for path in ("/editor", "/editor/1", "/editor/2"))
texts = {root: "abc\\ufffcdef\\ufffcghi", first: "0123456789xyz", second: "second"}


class StandIn:
	def text(self, node):
		return texts[node]

	def children(self, node):
		return [first, second] if node == root else []

	def interfaces(self, node):
		return frozenset({"Text"})

	def attributes(self, node):
		return {"display": "inline"}

	def role(self, node):
		return "paragraph"

	def childCount(self, node):
		return 0


def refused(*args):
	raise NodeGone("no hypertext")


chromium.handler.client = StandIn
chromium.call = refused
"""


def test_editorLooksUpFallbackChildrenAtMostOnce(tmp_path: Path):
	code = (
		EDITOR_CHILD
		+ """
from types import SimpleNamespace
from unittest.mock import Mock

client = StandIn()
client.children = Mock(wraps=client.children)
client.role = Mock(wraps=client.role)
client.node = lambda ref: ref
chromium.handler.client = lambda: client

def linkCall(node, func, *args):
	if func == chromium.Atspi.Hypertext.get_link_index:
		return args[0]
	if func == chromium.Atspi.Hypertext.get_link:
		return SimpleNamespace(get_object=lambda index: first if args[0] == 3 else second)
	return func()

chromium.call = linkCall
linked = chromium.EditorText(root)
result = [linked.text, client.children.call_count]
chromium.call = refused
fallback = chromium.EditorText(root)
result.extend((fallback.text, client.children.call_count, client.role.call_count))

# A stale hyperlink back to a node already in the tree must not reparent it.
texts[first] = "one" + chromium.EMBEDDED_OBJECT
client.children = lambda node: [first, second] if node == root else [first]
editor = chromium.EditorText(root)
result.append(editor.parents[first] == (root, 3))
"""
	)
	done = harness.runChild(tmp_path, code, prepare="config", timeout=60)
	done.assertClean()
	expected = "abc0123456789xyzdefsecondghi"
	assert done.value == [expected, 0, expected, 1, 2, True]


def test_chromiumAppModuleCanStillResolveAnEmbeddedChild(tmp_path: Path):
	code = (
		EDITOR_CHILD
		+ """
from appModules import chromium as appModule

result = appModule._embeddedChild(root, 3, [second, first], 0) == second
"""
	)
	done = harness.runChild(tmp_path, code, prepare="config", timeout=60)
	done.assertClean()
	assert done.value is True


EDITOR_LIMIT_CHILD = (
	EDITOR_CHILD
	+ """
chromium.MAX_CHARACTERS = 10
result = chromium.EditorText(root).text
"""
)


def test_anEditorIsReadUpToTheLimitAndNoFurther(tmp_path: Path):
	"""Past the characters an editor is read to, nothing more is added, rather than the rest of each
	text as it is, with the embedded object characters that stand for paragraphs."""
	done = harness.runChild(tmp_path, EDITOR_LIMIT_CHILD, prepare="config", timeout=60)
	done.assertClean()
	assert done.value == "abc0123456789xyz", done.value


def test_editorCaretAtEndOfFirstLineBeforeEmbeddedBlock(tmp_path: Path):
	"""At the end of the editor's own text the caret precedes the synthetic paragraph break."""
	code = (
		EDITOR_CHILD
		+ """
client = StandIn()
chromium.handler.client = lambda: client
client.caretOffset = lambda node: 3 if node == root else -1
client.attributes = lambda node: {"display": "block"}
client.characterCount = lambda node: len(texts[node])
texts[root] = "one" + chromium.EMBEDDED_OBJECT
texts[first] = "two"
editor = chromium.EditorText(root)
result = [editor.text, editor.caret()]
"""
	)
	done = harness.runChild(tmp_path, code, prepare="config", timeout=60)
	done.assertClean()
	assert done.value == ["one\ntwo", 3]


def test_editorCaretAtEmptyAndEmbeddedTextBoundaries(tmp_path: Path):
	code = (
		EDITOR_CHILD
		+ """
client = StandIn()
chromium.handler.client = lambda: client
client.caretOffset = lambda node: offsets.get(node, -1)
offsets = {root: 0}
texts[root] = ""
result = [chromium.EditorText(root).caret()]

# The editor reports a caret either side of the embedded paragraphs, and neither
# paragraph reports one. Prefer a paragraph's own offset once it has one.
texts[root] = chromium.EMBEDDED_OBJECT * 2
texts[first] = "one"
texts[second] = "two"
editor = chromium.EditorText(root)
for offset in (0, 1, 2):
	offsets[root] = offset
	result.append(editor.caret())
offsets[first] = 2
result.append(editor.caret())
offsets.clear()
try:
	editor.caret()
except RuntimeError:
	result.append("absent")
"""
	)
	done = harness.runChild(tmp_path, code, prepare="config", timeout=60)
	done.assertClean()
	assert done.value == [0, 0, 3, 6, 2, "absent"]


#: A program that draws its own cursor, whose typed-in row was cleared by a key NVDA does not follow, as
#: Control+U, while NVDA's column for its cursor is still where typing left it.
DRAWN_ROW_CHILD = """
import types

# First, which settles the import cycle that api's own imports enter.
import eventHandler  # noqa: F401
import speech
import textInfos
from NVDAObjects.AtSpi.terminal import VteTerminal

speech.speakMessage = speech.speakSpelling = lambda *args, **kwargs: None
# Made without NVDAObject's construction, which would ask the bus about it.
term = object.__new__(VteTerminal)
term._rawRows = ["\\u203a "]
term._tracker = types.SimpleNamespace(inputColumn=19)
term._inputRowNow = lambda: 0
term._cursorIsDrawn = lambda: True
columns = []
term._setDrawnColumn = columns.append
sent = []
result = {}
for name, key, modifiers in (("wordLeft", "leftArrow", ["control"]), ("wordRight", "rightArrow", ["control"])):
	gesture = types.SimpleNamespace(mainKeyName=key, modifierNames=modifiers, send=lambda: sent.append(key))
	result[name] = term._drawnMove(gesture)
gesture = types.SimpleNamespace(mainKeyName="backspace", modifierNames=["control"], send=lambda: sent.append("bs"))
term._backspaceScriptHelper(textInfos.UNIT_WORD, gesture)
result["columns"] = columns
result["sent"] = sent
"""


def test_aDrawnCursorPastItsClearedRowStaysOnIt(tmp_path: Path):
	"""Word moves and Control+Backspace in a row the program cleared, which NVDA's column for its drawn
	cursor did not follow, take the cursor as on the row rather than raising IndexError."""
	done = harness.runChild(tmp_path, DRAWN_ROW_CHILD, prepare="config", timeout=60)
	done.assertClean()
	assert done.value == {"wordLeft": True, "wordRight": True, "columns": [2, 2], "sent": ["bs"]}, done.value


#: The process of an application marked hung, and text inserted into a Qt field and into a GTK one,
#: with stand-ins for libatspi's calls.
CLIENT_CHILD = """
import time

from linuxPlatform.atspi import client as atspiClient
from linuxPlatform.atspi import handler
from linuxPlatform.atspi.client import Client, Node

node = Node(":1.30", "/field", None)
# Made without its construction, which would connect to the accessibility bus.
c = object.__new__(Client)
atspiClient.Atspi.Accessible.get_process_id = lambda ref: 4321
atspiClient._hungSince[node.busName] = time.monotonic()
result = {"hungProcess": c.processID(node)}
atspiClient._hungSince.clear()

asked = []
atspiClient.call = lambda node, func, *args: asked.append(args[-1]) or True
for toolkit in ("Qt", "GTK"):
	c.toolkit = lambda node, toolkit=toolkit: toolkit
	c.insertText(node, 0, "\\u00e9\\U0001f600")
result["lengths"] = asked

handler.processIDOf = lambda node: 0
before = dict(handler._evolutionBuses)
handler._isEvolution(node)
result["evolutionCached"] = node.busName in handler._evolutionBuses
"""


def test_whatTheClientAsksOfAHungOrAnotherToolkit(tmp_path: Path):
	"""The process of an application marked hung is still known, as the bus says it and not the
	application; text inserted is measured as each toolkit measures it, UTF-16 units for Qt, whose bridge
	cuts the text to it, and UTF-8 bytes for ATK; and a process that cannot be known is not taken for
	Evolution's absence for good."""
	done = harness.runChild(tmp_path, CLIENT_CHILD, prepare="config", timeout=60)
	done.assertClean()
	assert done.value == {"hungProcess": 4321, "lengths": [3, 6], "evolutionCached": False}, done.value


#: Rows of GTK 4 lists, one holding another row as pwvucontrol 0.5.3's do, and one shallow.
DESCENDANT_TEXT_CHILD = """
import NVDAHelper  # noqa: F401
import languageHandler

languageHandler.setLanguage("en")
import api  # noqa: F401
import NVDAObjects.AtSpi as atspiObjects
from linuxPlatform.atspi.client import Node

roles = {}
names = {}
children = {}


def make(path, role, name="", kids=()):
	node = Node(":1.80", path, None)
	roles[node] = role
	names[node] = name
	children[node] = list(kids)
	return node


# pwvucontrol 0.5.3, volumebox.blp inside streambox.blp: a ListBoxRow holding a ListBoxRow.
title = make("/title", "label", "Firefox")
subtitle = make("/subtitle", "label", "AudioStream")
labels = make("/labels", "panel", kids=[title, subtitle])
icon = make("/icon", "image")
extra = make("/extra", "panel")
mute = make("/mute", "toggle button", "Mute audio")
lock = make("/lock", "toggle button", "Lock channels together")
header = make("/header", "panel", kids=[icon, labels, extra, mute, lock])
body = make("/body", "panel", kids=[header])
inner = make("/inner", "list item", kids=[body])
row = make("/row", "list item", kids=[inner])

# A shallow GTK 4 row: the label right inside the row.
plain = make("/plain", "list item", kids=[make("/plainLabel", "label", "Documents")])


class FakeClient:
	def name(self, node):
		return names[node]

	def role(self, node):
		return roles[node]


fake = FakeClient()
atspiObjects._client = lambda: fake
atspiObjects.childNodes = lambda node, states=None, limit=40: children[node][:limit]

result = {
	"nested": atspiObjects._descendantText(row),
	"plain": atspiObjects._descendantText(plain),
}
"""


def test_aNestedGtk4RowIsNamedByItsTitle(tmp_path: Path):
	"""An unnamed GTK 4 list item is named by the first names inside it, deep enough to reach the title of
	a row that holds another row, as pwvucontrol's playback and output rows do: before, the walk stopped a
	level above the labels and named the row by its icon buttons' tooltips alone."""
	done = harness.runChild(tmp_path, DESCENDANT_TEXT_CHILD, timeout=60)
	assert done.error is None, f"{done.error}\n{done.stderr[-4000:]}"
	assert done.value == {
		"nested": "Firefox AudioStream Mute audio Lock channels together",
		"plain": "Documents",
	}, done.value


#: wnck-applet's Window List and Workspace Switcher, as MATE's and Kali's panels give them.
WNCK_APPLET_CHILD = r"""
import os

import NVDAHelper  # noqa: F401
import languageHandler

languageHandler.setLanguage("en")
import appModuleHandler
import appModules
import controlTypes
from linuxPlatform import processes
from NVDAObjects import NVDAObject
from appModules import wnck_applet

alias = appModules.EXECUTABLE_NAMES_TO_APP_MODS.get("wnck-applet")
usable = processes.isAppModuleUsable(
	"wnck_applet", wnck_applet.__file__, os.path.dirname(appModules.__file__)
)
exists = appModuleHandler.doesAppModuleExist("wnck_applet")
imported = appModuleHandler._importAppModuleForExecutable("wnck-applet") is wnck_applet

app = object.__new__(wnck_applet.AppModule)


class FakeObj(NVDAObject):
	def _get_name(self):
		return self._name

	def _get_role(self):
		return self._role


def makeObj(rawRole, mappedRole, name=""):
	obj = object.__new__(FakeObj)
	obj._propertyCache = {}
	obj.atspiRole = rawRole
	obj.atspiName = name
	obj._role = mappedRole
	obj._name = name
	clsList = [FakeObj, NVDAObject]
	app.chooseNVDAObjectOverlayClasses(obj, clsList)
	obj.__class__ = type("TestWnckObj", tuple(clsList), {})
	return obj


emptyList = makeObj("panel", controlTypes.Role.PANEL, "")
namedPanel = makeObj("panel", controlTypes.Role.PANEL, "Custom Panel")
pager = makeObj("unknown", controlTypes.Role.UNKNOWN, "")

result = {
	"alias": alias,
	"usable": usable,
	"exists": exists,
	"imported": imported,
	"emptyList": (emptyList.name, emptyList.role.name, emptyList.isPresentableFocusAncestor),
	"namedPanel": (namedPanel.name, namedPanel.role.name),
	"pager": (pager.name, pager.role.name),
}
"""


def test_wnckAppletNamesEmptyWindowListAndWorkspaceSwitcher(tmp_path: Path) -> None:
	"""wnck-applet maps to wnck_applet, names unnamed empty Window List panels, and exposes
	the Workspace Switcher unknown node as a named panel (issue #160)."""
	done = harness.runChild(tmp_path, WNCK_APPLET_CHILD, timeout=60)
	done.assertClean()
	assert done.value == {
		"alias": "wnck_applet",
		"usable": True,
		"exists": True,
		"imported": True,
		"emptyList": ["Window List", "PANEL", False],
		"namedPanel": ["Custom Panel", "PANEL"],
		"pager": ["Workspace Switcher", "PANEL"],
	}, done.value


#: Every core pump empties the caches; a thread makes instances all the while, its turn coming every
#: microsecond so that it comes in the middle of the main thread's look at them.
RACE_CHILD = r"""
import sys, threading, baseObject

sys.setswitchinterval(1e-6)


class Thing(baseObject.AutoPropertyObject):
	pass


stop = threading.Event()


def make():
	kept = []
	while not stop.is_set():
		kept.append(Thing())
		if len(kept) > 500:
			kept.clear()


maker = threading.Thread(target=make)
maker.start()
errors = 0
for _turn in range(3000):
	try:
		baseObject.AutoPropertyObject.invalidateCaches()
	except RuntimeError:
		errors += 1
stop.set()
maker.join()
result = {"errors": errors}
"""


def test_cachesEmptiedWhileAnotherThreadMakesInstances(tmp_path: Path):
	"""AutoPropertyObject's caches, under every NVDA object, emptied on the main thread while another
	thread makes instances, as the key sources' threads make a gesture for every key, raise nothing."""
	done = harness.runChild(tmp_path, RACE_CHILD, timeout=120)
	assert done.error is None, f"{done.error}\n{done.stderr[-4000:]}"
	assert done.value == {"errors": 0}


def test_simpleReviewSkipsCyclesAndLongRunsOfLayoutObjects(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
		import eventHandler
		from linuxPlatform.atspi.client import Node
		from NVDAObjects.AtSpi import AtSpi

		class Item:
			presType_content = AtSpi.presType_content
			presType_layout = AtSpi.presType_layout
			_findSimpleNext = AtSpi._findSimpleNext
			parent = next = previous = firstChild = lastChild = None

			def __init__(self, path, presentation=AtSpi.presType_layout):
				self.node = Node(":1.2", path, None)
				self.presentationType = presentation

		start = Item("/start", AtSpi.presType_content)
		start.parent = outer = Item("/outer")
		outer.previous = panel = Item("/panel")
		panel.lastChild = Item("/loop")
		panel.lastChild.previous = Item("/loop")
		panel.lastChild.previous.previous = panel.lastChild
		panel.previous = target = Item("/target", AtSpi.presType_content)
		assert start._findSimpleNext(goPrevious=True) is target
		panel.previous = Item("/panel")
		outer.parent = Item("/outer")
		assert start._findSimpleNext(goPrevious=True) is None
		current = start
		for i in range(1500):
			current.next = Item(f"/row{i}")
			current = current.next
		current.firstChild = Item("/hidden", AtSpi.presType_unavailable)
		current.firstChild.firstChild = start
		current.firstChild.next = target
		assert start._findSimpleNext() is target
		result = True
		""",
		prepare="config",
	)
	done.assertClean()
	assert done.value
