"""Poedit's Linux app module marks and beeps for entries needing attention.

The icon column of Poedit's entry table has no accessible name, so an entry's state is read from
its last column (empty for untranslated), the sidebar's previous source text, the editor's
translation issue panel, and the window's Needs Work toggle (checked for fuzzy or needs-work
translations). As NVDA's Windows app module does, such entries have their name prefixed with "* "
for braille and play the matching beep: 440 Hz untranslated, 495 Hz previous source text, 550 Hz
translation issue, 660 Hz needs work. The notes, comment, previous source text and translation
issue commands report the editor's texts, in browse mode on a second press.

Run under the rig:

	nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_poedit.py
"""

from pathlib import Path

import harness

CHILD = r"""
from unittest.mock import Mock

import appModuleHandler
from appModules import EXECUTABLE_NAMES_TO_APP_MODS, poedit
from linuxPlatform import processes
from linuxPlatform.atspi.client import Node
from NVDAObjects.AtSpi import TableRowItem

COLUMNS = 3


def node(path):
	return Node(":1.77", path, None)


TABLE = node("/table")
ENTRY = node("/table/cell0")
FRAME = node("/frame")
CONTAINER = node("/frame/container")
SPLIT = node("/frame/container/split")
SIDEBAR = node("/frame/container/sidebar")
EDITOR = node("/frame/container/split/editor")
WARNING = node("/editor/warning")
HIDDEN_TOGGLE = node("/editor/hidden-toggle")
TOGGLE = node("/editor/toggle")
SIDEBAR_CHILDREN = [node(f"/sidebar/{index}") for index in range(13)]
PREVIOUS_INDEX = 5
NOTES_INDEX = 8
COMMENT_INDEX = 11


class FakeClient:
	def __init__(self):
		self.checked = False
		self.issue = ""
		self.previous = None
		self.notes = None
		self.comment = None

	def role(self, n):
		if n == FRAME:
			return "frame"
		if n == TABLE:
			return "table"
		if n == ENTRY:
			return "table cell"
		if n in (HIDDEN_TOGGLE, TOGGLE):
			return "toggle button"
		return "panel"

	def parent(self, n):
		return {
			TABLE: SPLIT,
			CONTAINER: FRAME,
			SPLIT: CONTAINER,
			SIDEBAR: CONTAINER,
			EDITOR: SPLIT,
			WARNING: EDITOR,
			HIDDEN_TOGGLE: EDITOR,
			TOGGLE: EDITOR,
		}.get(n)

	def children(self, n):
		if n == FRAME:
			return [CONTAINER]
		if n == CONTAINER:
			return [SPLIT, SIDEBAR]
		if n == SPLIT:
			return [EDITOR]
		if n == EDITOR:
			return [WARNING, HIDDEN_TOGGLE, TOGGLE]
		if n == SIDEBAR:
			return SIDEBAR_CHILDREN
		return []

	def states(self, n):
		if n == FRAME:
			return frozenset({"showing"})
		if n == HIDDEN_TOGGLE:
			return frozenset({"enabled"})
		if n == TOGGLE:
			states = {"enabled", "showing"}
			if self.checked:
				states.add("checked")
			return frozenset(states)
		if n == WARNING:
			return frozenset({"showing", "enabled"} if self.issue else {"enabled"})
		if n in SIDEBAR_CHILDREN:
			values = {
				PREVIOUS_INDEX: self.previous,
				NOTES_INDEX: self.notes,
				COMMENT_INDEX: self.comment,
			}
			if values.get(SIDEBAR_CHILDREN.index(n)) is not None:
				return frozenset({"showing", "enabled"})
			return frozenset({"enabled"})
		return frozenset({"showing", "enabled"})

	def description(self, n):
		return self.issue if n == WARNING else ""

	def name(self, n):
		values = {
			SIDEBAR_CHILDREN[PREVIOUS_INDEX]: self.previous,
			SIDEBAR_CHILDREN[NOTES_INDEX]: self.notes,
			SIDEBAR_CHILDREN[COMMENT_INDEX]: self.comment,
		}
		return values.get(n) or ""

	def cellPosition(self, n):
		return (0, 0)

	def cellAt(self, table, row, column):
		return node(f"/table/cell{column}")


class FakeEntry:
	def __init__(self, source, translation):
		self.node = ENTRY
		self.source = source
		self.translation = translation
		self._rowTable = (TABLE, "table", COLUMNS)

	def _cellText(self, cell):
		assert cell == node("/table/cell2"), cell
		return self.translation


fake = FakeClient()
poedit._client = lambda: fake
module = object.__new__(poedit.AppModule)
module._controlsByTable = {}
foreground = Mock(spec=poedit.AtSpi, node=FRAME, appModule=module)
poedit.api.getForegroundObject = lambda: foreground
result = {}

classes = [TableRowItem]
module.chooseNVDAObjectOverlayClasses(None, classes)
result["overlay"] = classes[0] is poedit.PoeditEntry
result["mapping"] = EXECUTABLE_NAMES_TO_APP_MODS.get("poeditor")
result["ported"] = "poedit" in processes.portedAppModules
result["possible"] = list(appModuleHandler._getPossibleAppModuleNamesForExecutable("poeditor"))


def check(label, source, translation, **scenario):
	fake.checked = scenario.get("checked", False)
	fake.issue = scenario.get("issue", "")
	fake.previous = scenario.get("previous")
	fake.notes = scenario.get("notes")
	fake.comment = scenario.get("comment")
	entry = FakeEntry(source, translation)
	status = module.entryStatus(entry)
	base = f"{source}; Translation: {translation}"
	result[label] = {
		"status": status.name,
		"beep": status.beepHz,
		"name": poedit._entryName(base, status),
	}


check("translated", "Hello", "Hallo")
check("untranslated", "Thank you", "")
check("needsWork", "Goodbye", "Tschüss", checked=True)
check("translationIssue", "Found %d file", "Gefundene Datei", issue="Placeholder “%d” is missing.")
check("previousSource", "New source", "Neue Übersetzung", previous="Old source")
check("notes", "With note", "Mit Hinweis", notes="keep this note")
check("comment", "With comment", "Mit Kommentar", comment="translator's comment")

# The previous source text wins over a translation issue and needs work, as on Windows.
check(
	"priority",
	"Found %d file",
	"Gefundene Datei",
	previous="Old source",
	issue="Placeholder “%d” is missing.",
	checked=True,
)

# Commands report the editor texts, and browse mode on a second press.
fake.checked = False
fake.issue = "Placeholder “%d” is missing."
fake.previous = "Old source"
fake.notes = "keep this note"
fake.comment = "translator's comment"
fake.checked = False
module.entryStatus(FakeEntry("Found %d file", "Gefundene Datei"))
messages = []
browseable = []
poedit.ui.message = lambda text, *a, **kw: messages.append(text)
poedit.ui.browseableMessage = lambda text, *a, **kw: browseable.append((text, a))
poedit.getLastScriptRepeatCount = lambda: 0
module.script_reportAutoCommentsWindow(None)
module.script_reportCommentsWindow(None)
module.script_reportOldSourceText(None)
module.script_reportTranslationWarning(None)
poedit.getLastScriptRepeatCount = lambda: 1
module.script_reportAutoCommentsWindow(None)
result["messages"] = list(messages)
result["browseable"] = list(browseable)

# Without content the commands say there is nothing to report.
fake.previous = None
fake.notes = None
fake.comment = None
fake.issue = ""
messages.clear()
poedit.getLastScriptRepeatCount = lambda: 0
module.script_reportAutoCommentsWindow(None)
module.script_reportCommentsWindow(None)
module.script_reportOldSourceText(None)
module.script_reportTranslationWarning(None)
result["emptyMessages"] = list(messages)

# Two documents in one process. The first table is cached, and an untranslated row
# returns its status before consulting the editor controls.
otherFrame, split, editor, toggle, sidebar, warning, table = [node("/other/" + str(i)) for i in range(7)]
labels = [node(f"/other/label{i}") for i in range(13)]
parents = {table: split, split: otherFrame, editor: split, toggle: editor}
roles = {otherFrame: "frame", toggle: "toggle button"}
children = {otherFrame: [split, sidebar], split: [editor], editor: [toggle, warning], sidebar: labels}
names = {labels[NOTES_INDEX]: "Notes B", labels[COMMENT_INDEX]: "Comment B", labels[PREVIOUS_INDEX]: "Old B"}
fake.parent = lambda n: parents.get(n, FakeClient.parent(fake, n))
fake.role = lambda n: roles.get(n, FakeClient.role(fake, n))
fake.children = lambda n: children.get(n, FakeClient.children(fake, n))
fake.name = lambda n: names.get(n, FakeClient.name(fake, n))
fake.description = lambda n: "Issue B" if n == warning else FakeClient.description(fake, n)
fake.notes, fake.comment, fake.previous, fake.issue = "Notes A", "Comment A", "Old A", "Issue A"

def readWindow(frame, currentTable, translation):
	foreground.node = frame
	entry = FakeEntry("Hello", translation)
	entry._rowTable = (currentTable, "table", COLUMNS)
	module.entryStatus(entry)
	messages.clear()
	module.script_reportAutoCommentsWindow(None)
	module.script_reportCommentsWindow(None)
	module.script_reportOldSourceText(None)
	module.script_reportTranslationWarning(None)
	return list(messages)

result["switches"] = [
	readWindow(FRAME, TABLE, "Hallo"),
	readWindow(otherFrame, table, "Hallo"),
	readWindow(FRAME, TABLE, "Hallo"),
	readWindow(otherFrame, table, "Hallo"),
	readWindow(FRAME, TABLE, ""),
]
"""


def test_entryStateBeepsNamesAndCommands(tmp_path: Path):
	done = harness.runChild(tmp_path, CHILD, prepare="config", timeout=30)
	done.assertClean()
	v = done.value
	assert v["overlay"] is True
	assert v["mapping"] == "poedit"
	assert v["ported"] is True
	assert v["possible"] == ["poeditor", "poedit"]
	base = "Hello; Translation: Hallo"
	assert v["translated"] == {"status": "TRANSLATED", "beep": None, "name": base}, v["translated"]
	assert v["untranslated"] == {
		"status": "UNTRANSLATED",
		"beep": 440,
		"name": "* Thank you; Translation: ",
	}, v["untranslated"]
	assert v["needsWork"] == {
		"status": "NEEDS_WORK",
		"beep": 660,
		"name": "* Goodbye; Translation: Tschüss",
	}, v["needsWork"]
	assert v["translationIssue"] == {
		"status": "TRANSLATION_ISSUE",
		"beep": 550,
		"name": "* Found %d file; Translation: Gefundene Datei",
	}, v["translationIssue"]
	assert v["previousSource"] == {
		"status": "PREVIOUS_SOURCE",
		"beep": 495,
		"name": "* New source; Translation: Neue Übersetzung",
	}, v["previousSource"]
	assert v["notes"] == {
		"status": "TRANSLATED",
		"beep": None,
		"name": "With note; Translation: Mit Hinweis",
	}, v["notes"]
	assert v["comment"] == {
		"status": "TRANSLATED",
		"beep": None,
		"name": "With comment; Translation: Mit Kommentar",
	}, v["comment"]
	assert v["priority"]["status"] == "PREVIOUS_SOURCE", v["priority"]
	assert v["messages"] == [
		"keep this note",
		"translator's comment",
		"Old source",
		"Placeholder “%d” is missing.",
	], v["messages"]
	assert v["browseable"] == [["keep this note", ["Notes For Translators"]]], v["browseable"]
	assert v["emptyMessages"] == [
		"No notes for translators",
		"No comment",
		"No previous source text",
		"No translation issue",
	], v["emptyMessages"]
	a = ["Notes A", "Comment A", "Old A", "Issue A"]
	b = ["Notes B", "Comment B", "Old B", "Issue B"]
	assert v["switches"] == [a, b, a, b, a]
