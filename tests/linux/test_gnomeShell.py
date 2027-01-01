"""GNOME Shell 51 app module behaviour: Alt+Tab initial selection ordering (issue 64) and Super+V
message list notifications (issue 65).

Run under the rig:
	nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_gnomeShell.py
"""

from pathlib import Path

import harness

PRELUDE = r"""
import NVDAHelper  # noqa: F401
import languageHandler

languageHandler.setLanguage("en")
import api
import controlTypes
import speech
import ui
from appModules import gnome_shell
from linuxPlatform.atspi.client import Node


class FakeObj(gnome_shell.ShellObject):
	def _get_name(self):
		return self._name

	def _get_states(self):
		return set(self._states)


class FakePanel(gnome_shell.UnnamedPanel, FakeObj):
	pass


def makeObj(cls, role, name="", states=(), parent=None, node=None):
	obj = object.__new__(cls)
	obj._propertyCache = {}
	obj.role = role
	obj._name = name
	obj._states = set(states)
	obj.parent = parent
	obj.node = node
	obj.atspiName = name
	obj.atspiRole = obj.atspiParentRole = ""
	return obj


class FakeApp(gnome_shell.AppModule):
	def __init__(self):
		pass
"""


def _run(tmp_path: Path, body: str):
	done = harness.runChild(tmp_path, PRELUDE + body, timeout=60)
	assert done.error is None, f"{done.error}\n{done.stderr[-4000:]}"
	return done.value


def test_switcherAnnouncesItsChoiceWhateverComesFirst(tmp_path: Path):
	"""GNOME 51 may mark the first Alt+Tab item SELECTED before the switcher popup gains focus: gainFocus
	on the popup announces that selection, of a named app switcher item or of an unnamed window switcher
	icon whose label was renamed just before (issue 64), even after event_foreground has cancelled
	speech, the popup already focused in AT-SPI (issue 104). A popup that gains focus with an item already
	selected and nothing said of it is scanned for the item, whether Alt is known to be held or not, as
	without linda-keyd. Calendar selections and panels holding a calendar stay silent."""
	value = _run(
		tmp_path,
		r"""
import eventHandler
import NVDAObjects.AtSpi as atspiObjects

spoken = []
ui.message = lambda text, **kw: spoken.append(text)
gnome_shell._isSwitcherModifierHeld = lambda: False
eventHandler.isPendingEvents = lambda *args, **kwargs: False
nextHandler = lambda: None

app = FakeApp()
otherFocus = makeObj(FakeObj, controlTypes.Role.EDITABLETEXT, "Search")
api.getFocusObject = lambda: otherFocus
speech.cancelSpeech = lambda: None

# 1. App switcher: item selected BEFORE switcher popup gains focus.
popup = makeObj(FakePanel, controlTypes.Role.PANEL, "", states=())
item1 = makeObj(FakeObj, controlTypes.Role.BUTTON, "Files", states={controlTypes.State.SELECTED}, parent=popup)
app.event_stateChange(item1, nextHandler)
beforeFocus = list(spoken)
popup._states.add(controlTypes.State.FOCUSED)
popup.invalidateCache()
app.event_gainFocus(popup, nextHandler)
afterFirstFocus = list(spoken)

# Subsequent Tab while popup is already focused still speaks directly on stateChange.
item2 = makeObj(
	FakeObj, controlTypes.Role.BUTTON, "Google Chrome", states={controlTypes.State.SELECTED}, parent=popup
)
app.event_stateChange(item2, nextHandler)
afterSecondTab = list(spoken)

# 2. Window switcher: unnamed icon selected + title label renamed BEFORE popup gains focus.
winPopup = makeObj(FakePanel, controlTypes.Role.PANEL, "", states=())
winIcon = makeObj(FakeObj, controlTypes.Role.BUTTON, "", states={controlTypes.State.SELECTED}, parent=winPopup)
winLabel = makeObj(FakeObj, controlTypes.Role.STATICTEXT, "Terminal — bash", states=(), parent=winPopup)
app.event_stateChange(winIcon, nextHandler)
app.event_nameChange(winLabel, nextHandler)
beforeWinFocus = list(spoken)
winPopup._states.add(controlTypes.State.FOCUSED)
winPopup.invalidateCache()
app.event_gainFocus(winPopup, nextHandler)
afterWinFocus = list(spoken)

# 3. Lock screen calendar day button selected without any popup focus stays silent.
calBox = makeObj(FakePanel, controlTypes.Role.PANEL, "", states=())
dayBtn = makeObj(FakeObj, controlTypes.Role.BUTTON, "28", states={controlTypes.State.SELECTED}, parent=calBox)
app.event_stateChange(dayBtn, nextHandler)
afterCalendar = list(spoken)

# 4. The popup ALREADY focused in AT-SPI: stateChange arrives before gainFocus, which runs
# event_foreground, cancelling speech, before event_gainFocus.
spoken.clear()
speech.cancelSpeech = lambda: spoken.clear()
app = FakeApp()
desktopFocus = makeObj(FakeObj, controlTypes.Role.PANE, "Desktop")
api.getFocusObject = lambda: desktopFocus
focusedPopup = makeObj(FakePanel, controlTypes.Role.PANEL, "", states={controlTypes.State.FOCUSED})
focusedPopup.appModule = app
item = makeObj(
	FakeObj, controlTypes.Role.BUTTON, "Terminal", states={controlTypes.State.SELECTED}, parent=focusedPopup
)
app.event_stateChange(item, nextHandler)
api.getFocusObject = lambda: focusedPopup
speech.cancelSpeech()
app.event_gainFocus(focusedPopup, nextHandler)
afterCancel = list(spoken)

# 5. Popups that gain focus with an item already selected and nothing said of it, found by a scan.
childrenMap = {}
rolesMap = {}
namesMap = {}
statesMap = {}
objectsMap = {}


def makeNode(path, role, name="", states=(), children=()):
	n = Node(":1.10", path, None)
	rolesMap[n] = role
	namesMap[n] = name
	statesMap[n] = frozenset(states)
	childrenMap[n] = list(children)
	return n


class FakeClient:
	def role(self, n):
		return rolesMap[n]

	def name(self, n):
		return namesMap[n]

	def states(self, n):
		return statesMap[n]

	def attributes(self, n):
		return {}

	def relations(self, n):
		return []

	def interfaces(self, n):
		return frozenset()

	def parent(self, n):
		return None


fakeClient = FakeClient()
gnome_shell.atspiHandler.client = lambda: fakeClient
gnome_shell.childNodes = lambda n, limit=120: childrenMap.get(n, [])
gnome_shell.atspiHandler.getObject = lambda n: objectsMap.get(n)
atspiObjects._client = lambda: fakeClient
atspiObjects.childNodes = lambda n, states=None, limit=40: childrenMap.get(n, [])


def scanned(panelNode, alt):
	spoken.clear()
	gnome_shell._isSwitcherModifierHeld = lambda: alt
	panel = makeObj(FakePanel, controlTypes.Role.PANEL, "", states={controlTypes.State.FOCUSED}, node=panelNode)
	FakeApp().event_gainFocus(panel, nextHandler)
	return list(spoken)


# 5a. An app switcher's selected item, with Alt held.
selNode = makeNode("/sw/item", "push button", "Firefox", ("selected", "showing"))
objectsMap[selNode] = makeObj(
	FakeObj, controlTypes.Role.BUTTON, "Firefox", states={controlTypes.State.SELECTED}, node=selNode
)
altHeld = scanned(makeNode("/sw", "panel", "", ("focused", "showing"), [selNode]), True)

# 5b. A window switcher's selected icon and its title label, without Alt known to be held.
iconNode = makeNode("/ws/icon", "push button", "", ("selected", "showing"))
titleNode = makeNode("/ws/label", "label", "Terminal — bash", ("showing",))
objectsMap[iconNode] = makeObj(FakeObj, controlTypes.Role.BUTTON, "", states={controlTypes.State.SELECTED}, node=iconNode)
withoutKeyd = scanned(makeNode("/ws", "panel", "", ("focused", "showing"), [iconNode, titleNode]), False)

# 5c. The date menu's panel holding a calendar, with Alt held.
calNode = makeNode("/date/cal", "calendar", "")
hdrNode = makeNode("/date/hdr", "label", "Saturday November 28")
dateMenu = scanned(makeNode("/date", "panel", "", ("focused", "showing"), [hdrNode, calNode]), True)

# 5d. A panel holding a calendar AND a selected day button, without Alt known to be held.
dayNode = makeNode("/cal/day", "push button", "1", ("selected", "showing"))
calWidget = makeNode("/cal/widget", "calendar", "", ("showing",), [dayNode])
objectsMap[dayNode] = makeObj(FakeObj, controlTypes.Role.BUTTON, "1", states={controlTypes.State.SELECTED}, node=dayNode)
calendarPanel = scanned(makeNode("/cal", "panel", "", ("focused", "showing"), [calWidget]), False)

result = {
	"backgroundEvents": sorted(gnome_shell.AppModule.backgroundEvents),
	"beforeFocus": beforeFocus,
	"afterFirstFocus": afterFirstFocus,
	"afterSecondTab": afterSecondTab,
	"beforeWinFocus": beforeWinFocus,
	"afterWinFocus": afterWinFocus,
	"afterCalendar": afterCalendar,
	"afterCancel": afterCancel,
	"altHeld": altHeld,
	"withoutKeyd": withoutKeyd,
	"dateMenu": dateMenu,
	"calendarPanel": calendarPanel,
}
""",
	)
	assert value == {
		"backgroundEvents": ["nameChange", "stateChange"],
		"beforeFocus": [],
		"afterFirstFocus": ["Files"],
		"afterSecondTab": ["Files", "Google Chrome"],
		"beforeWinFocus": ["Files", "Google Chrome"],
		"afterWinFocus": ["Files", "Google Chrome", "Terminal — bash"],
		"afterCalendar": ["Files", "Google Chrome", "Terminal — bash"],
		"afterCancel": ["Terminal"],
		"altHeld": ["Firefox"],
		"withoutKeyd": ["Terminal — bash"],
		"dateMenu": [],
		"calendarPanel": [],
	}, value


def test_switcherWindowActivateBatchQueuesGainFocusBeforeSelection(tmp_path: Path):
	"""When GNOME Shell activates Main stage, focuses the switcher popup, and selects the first
	item in the same pumpAll batch (issue #104), gainFocus is queued BEFORE stateChange/nameChange
	so event_foreground's cancelSpeech() does not silence the first Alt+Tab announcement."""
	value = _run(
		tmp_path,
		r"""
import types

import core
import eventHandler
from linuxPlatform.atspi import client as atspiClient
from linuxPlatform.atspi import handler
from linuxPlatform.atspi.client import ROOT_PATH

core.callLater = lambda *args, **kwargs: None
core.requestPump = lambda: None
DESKTOP = Node("org.a11y.atspi.Registry", ROOT_PATH, None)
shell = Node(":1.10", ROOT_PATH, None)
stage = Node(":1.10", "/stage", None)
popup = Node(":1.10", "/popup", None)
item = Node(":1.10", "/item", None)
label = Node(":1.10", "/label", None)

parents = {
	shell.key: DESKTOP,
	stage.key: shell,
	popup.key: stage,
	item.key: popup,
	label.key: popup,
}
roles = {
	shell.key: "application",
	stage.key: "window",
	popup.key: "panel",
	item.key: "push button",
	label.key: "label",
}
names = {
	shell.key: "gnome-shell",
	stage.key: "Main stage",
	popup.key: "",
	item.key: "Terminal",
	label.key: "Terminal — bash",
}
states = {
	stage.key: frozenset({"active", "showing"}),
	popup.key: frozenset({"focused", "showing"}),
	item.key: frozenset({"selected", "showing"}),
	label.key: frozenset({"showing"}),
}


class Client:
	def applications(self):
		return [shell]

	def desktop(self):
		return DESKTOP

	def processID(self, n):
		return 0

	def parent(self, n):
		return parents.get(n.key)

	def attributes(self, n):
		return {}

	def role(self, n):
		return roles[n.key]

	def name(self, n):
		return names[n.key]

	def states(self, n):
		return states.get(n.key, frozenset())

	def toolkit(self, n):
		return "clutter"

	def isHung(self, busName):
		return False


atspiClient._client = Client()
handler._waylandRules = True
handler._setForeground(None)
handler._settleStartedAt = None
handler._applicationNames.clear()
handler._roles.clear()
handler._retries.clear()
handler._rescans.clear()
handler.liveRegions.handle = lambda event: False
handler._isWithheldWhileLocked = lambda node: False
handler._shouldAccept = lambda nvdaEvent, node: True
other = Node(":1.20", "/other", None)
eventHandler.lastQueuedFocusObject = types.SimpleNamespace(node=other)

queued = []
eventHandler.queueEvent = lambda name, obj: queued.append((name, obj.node.path))
handler.eventObject = lambda n: types.SimpleNamespace(
	node=n,
	role=None,
	name=names.get(n.key, ""),
	states=set(),
	value=None,
	description=None,
	keyboardShortcut=None,
	positionInfo={},
	atspiRole=roles.get(n.key, "panel"),
)

with handler._queueLock:
	handler._queue.clear()
	handler._queue.extend([
		("window:activate", stage, 0, 0, None),
		("object:state-changed:focused", popup, 1, 0, None),
		("object:state-changed:selected", item, 1, 0, None),
		("object:property-change:accessible-name", label, 0, 0, "Terminal — bash"),
	])
handler.pumpAll()
result = queued
""",
	)
	assert value == [
		["gainFocus", "/popup"],
		["stateChange", "/item"],
		["nameChange", "/label"],
	], value


def test_overviewSearchReportsTheSelectedResult(tmp_path: Path):
	"""As the user types in the overview's search entry, the shell selects the first result while the
	entry keeps the keyboard: that result is reported as a focused object, cutting off what was being
	said, and becomes the navigator object. A selected item outside the overview's controls, a result
	selected while focus is not a text field, and the deselection of the previous result stay
	silent."""
	value = _run(
		tmp_path,
		r"""
events = []
speech.cancelSpeech = lambda: events.append("cancel")
speech.speakObject = lambda obj, reason=None, **kw: events.append(("speak", obj.name, reason.name))
ui.message = lambda text, **kw: events.append(("message", text))
navigator = []
api.setNavigatorObject = lambda obj, isFocus=False: navigator.append((obj.name, isFocus)) or True
import braille


class FakeBraille:
	def message(self, text):
		events.append(("braille", text))


braille.handler = FakeBraille()

app = FakeApp()
nextHandler = lambda: None


def chain(top, roles):
	node = top
	for role in roles:
		node = makeObj(FakeObj, role, "", parent=node)
	return node


# The overview's controls hold the search entry's bin and the results view (overviewControls.js).
stage = makeObj(FakeObj, controlTypes.Role.WINDOW, "Main stage")
controls = makeObj(FakePanel, controlTypes.Role.PANEL, "", parent=stage)
entry = chain(controls, [controlTypes.Role.PANEL, controlTypes.Role.PANEL])
text = makeObj(FakeObj, controlTypes.Role.EDITABLETEXT, "", states={controlTypes.State.FOCUSED}, parent=entry)
text.appModule = app
api.getFocusObject = lambda: text
# A grid result lies nine levels below the controls: view, controller, scroll view, content, the
# provider's results, their bin, the grid, then the icon.
grid = chain(controls, [controlTypes.Role.PANEL] * 7)
first = makeObj(FakeObj, controlTypes.Role.BUTTON, "Files", states={controlTypes.State.SELECTED}, parent=grid)
app.event_stateChange(first, nextHandler)
afterFirst = list(events)

# The previous result loses its selection: nothing to say.
events.clear()
first._states.discard(controlTypes.State.SELECTED)
first.invalidateCache()
app.event_stateChange(first, nextHandler)
afterDeselect = list(events)

# A selected item elsewhere in the shell, outside the controls, while typing.
events.clear()
elsewhere = chain(stage, [controlTypes.Role.PANEL] * 3)
day = makeObj(FakeObj, controlTypes.Role.BUTTON, "28", states={controlTypes.State.SELECTED}, parent=elsewhere)
app.event_stateChange(day, nextHandler)
afterElsewhere = list(events)

# The same result selected while a password field has the focus.
events.clear()
text.role = controlTypes.Role.PASSWORDEDIT
second = makeObj(FakeObj, controlTypes.Role.BUTTON, "Settings", states={controlTypes.State.SELECTED}, parent=grid)
app.event_stateChange(second, nextHandler)
afterPassword = list(events)

result = {
	"afterFirst": afterFirst,
	"navigator": navigator,
	"afterDeselect": afterDeselect,
	"afterElsewhere": afterElsewhere,
	"afterPassword": afterPassword,
}
""",
	)
	assert value == {
		"afterFirst": ["cancel", ["speak", "Files", "FOCUS"], ["braille", "Files btn"]],
		"navigator": [["Files", True]],
		"afterDeselect": [],
		"afterElsewhere": [],
		"afterPassword": [],
	}, value


def test_overviewSearchSpeaksItsSettledStatus(tmp_path: Path):
	"""With no result, the overview shows a status label in place of the results, renamed "Searching"
	and then "No results" as each keystroke searches again: the text it settles on is spoken once the
	renaming stops, a result cancels it, and a label renamed beside a text field in a dialog, as the
	run dialog's is, is left to the rest of the module."""
	value = _run(
		tmp_path,
		r"""
import core

events = []
speech.cancelSpeech = lambda: events.append("cancel")
speech.speakObject = lambda obj, reason=None, **kw: events.append(("speak", obj.name))
ui.message = lambda text, **kw: events.append(("message", text))
api.setNavigatorObject = lambda obj, isFocus=False: True
import braille


class FakeBraille:
	def message(self, text):
		pass


braille.handler = FakeBraille()


class Timer:
	def __init__(self, delay, callback, *args):
		self.delay, self.callback, self.args, self.stopped = delay, callback, args, False

	def Stop(self):
		self.stopped = True


timers = []


def callLater(delay, callback, *args, **kwargs):
	timer = Timer(delay, callback, *args)
	timers.append(timer)
	return timer


core.callLater = callLater


def fire():
	for timer in list(timers):
		timers.remove(timer)
		if not timer.stopped:
			timer.callback(*timer.args)


app = FakeApp()
nextHandler = lambda: None


def chain(top, roles):
	node = top
	for role in roles:
		node = makeObj(FakeObj, role, "", parent=node)
	return node


stage = makeObj(FakeObj, controlTypes.Role.WINDOW, "Main stage")
controls = makeObj(FakePanel, controlTypes.Role.PANEL, "", parent=stage)
entry = chain(controls, [controlTypes.Role.PANEL, controlTypes.Role.PANEL])
text = makeObj(FakeObj, controlTypes.Role.EDITABLETEXT, "", states={controlTypes.State.FOCUSED}, parent=entry)
text.appModule = app
api.getFocusObject = lambda: text
# The results view, under the search controller, holds the status box with its label.
statusBox = chain(controls, [controlTypes.Role.PANEL] * 3)
status = makeObj(FakeObj, controlTypes.Role.LABEL, "Searching", parent=statusBox)

# A keystroke: "Searching", then "No results" before the settling time is up.
app.event_nameChange(status, nextHandler)
status._name = "No results"
app.event_nameChange(status, nextHandler)
beforeSettle = list(events)
fire()
afterSettle = list(events)

# Renamed again, then a result is selected before it settles: only the result is spoken.
events.clear()
status._name = "Searching"
app.event_nameChange(status, nextHandler)
grid = chain(controls, [controlTypes.Role.PANEL] * 7)
first = makeObj(FakeObj, controlTypes.Role.BUTTON, "Files", states={controlTypes.State.SELECTED}, parent=grid)
app.event_stateChange(first, nextHandler)
fire()
afterResult = list(events)

# A label inside a result is renamed, as its description is highlighted: not a status.
events.clear()
inResult = makeObj(FakeObj, controlTypes.Role.LABEL, "Folder", parent=first)
app.event_nameChange(inResult, nextHandler)
fire()
afterResultLabel = list(events)

# The run dialog: its text field, its content and the dialog's layout lie in a dialog.
events.clear()
dialog = makeObj(FakeObj, controlTypes.Role.DIALOG, "", parent=stage)
layout = chain(dialog, [controlTypes.Role.PANEL, controlTypes.Role.PANEL])
runText = makeObj(FakeObj, controlTypes.Role.EDITABLETEXT, "", parent=chain(layout, [controlTypes.Role.PANEL]))
runText.appModule = app
api.getFocusObject = lambda: runText
description = makeObj(FakeObj, controlTypes.Role.LABEL, "Press ESC to close", parent=layout)
app.event_nameChange(description, nextHandler)
fire()
afterDialog = list(events)

result = {
	"beforeSettle": beforeSettle,
	"afterSettle": afterSettle,
	"afterResult": afterResult,
	"afterResultLabel": afterResultLabel,
	"afterDialog": afterDialog,
}
""",
	)
	assert value == {
		"beforeSettle": [],
		"afterSettle": ["cancel", ["message", "No results"]],
		"afterResult": ["cancel", ["speak", "Files"]],
		"afterResultLabel": [],
		"afterDialog": [],
	}, value


def test_notificationActionsAnnouncedAndInvoked(tmp_path: Path):
	"""Focused Super+V notifications report their hidden action count and open an action menu on
	Applications or Shift+F10 that invokes AT-SPI doAction(0) on the chosen button (issue #65)."""
	value = _run(
		tmp_path,
		r"""
import types

from baseObject import ScriptableObject
import gui
import keyboardHandler
import wx
from linuxPlatform import menuWindow

spoken = []
ui.message = lambda text, **kw: spoken.append(text)
doActions = []

childrenMap = {}
rolesMap = {}
namesMap = {}
statesMap = {}
ifacesMap = {}


def makeNode(path, role, name="", states=(), ifaces=(), children=()):
	n = Node(":1.9", path, None)
	rolesMap[n] = role
	namesMap[n] = name
	statesMap[n] = frozenset(states)
	ifacesMap[n] = frozenset(ifaces)
	childrenMap[n] = list(children)
	return n


class FakeClient:
	def role(self, n):
		return rolesMap[n]

	def name(self, n):
		return namesMap[n]

	def states(self, n):
		return statesMap[n]

	def interfaces(self, n):
		return ifacesMap[n]

	def description(self, n):
		return ""

	def attributes(self, n):
		return {}

	def relations(self, n):
		return {}

	def parent(self, n):
		return None

	def doAction(self, n, index):
		doActions.append((n.path, index))
		return True


fakeClient = FakeClient()
gnome_shell.atspiHandler.client = lambda: fakeClient
gnome_shell.childNodes = lambda n, limit=120: childrenMap.get(n, [])
gnome_shell.atspiHandler.getObject = lambda n: None
gnome_shell._isSwitcherModifierHeld = lambda: False
import NVDAObjects.AtSpi as atspiObjects

atspiObjects._client = lambda: fakeClient
atspiObjects.childNodes = lambda n, states=None, limit=40: childrenMap.get(n, [])

app = FakeApp()
nextHandler = lambda: None

# 1. Message panel with 1 hidden action (plus unnamed close button ignored).
closeBtn = makeNode("/msg1/close", "push button", "", ("showing",), ("Action",))
openBtn = makeNode("/msg1/open", "push button", "Open fridge", (), ("Action",))
msg1Node = makeNode(
	"/msg1",
	"panel",
	"",
	("focusable", "focused", "showing"),
	children=[
		makeNode("/msg1/t", "label", "Google Chrome"),
		makeNode("/msg1/b", "label", "Download done"),
		closeBtn,
		openBtn,
	],
)
msg1Panel = makeObj(
	FakePanel, controlTypes.Role.PANEL, "", states={controlTypes.State.FOCUSABLE}, node=msg1Node
)
ScriptableObject.__init__(msg1Panel)
app.event_gainFocus(msg1Panel, nextHandler)
oneActionSpoken = spoken[-1]
oneActionDesc = msg1Panel.description

# Verify gesture bindings resolve on UnnamedPanel via ScriptableObject.
appsScript = msg1Panel.getScript(keyboardHandler.KeyboardInputGesture.fromName("applications"))
shiftF10Script = msg1Panel.getScript(keyboardHandler.KeyboardInputGesture.fromName("shift+f10"))

# 2. Message panel with 2 hidden actions (including '&' to test wx.Menu mnemonic escaping).
act1 = makeNode("/msg2/reply", "push button", "Reply & Edit", (), ("Action",))
act2 = makeNode("/msg2/dismiss", "push button", "Ignore", (), ("Action",))
msg2Node = makeNode(
	"/msg2",
	"panel",
	"",
	("focusable", "focused", "showing"),
	children=[
		makeNode("/msg2/t", "label", "Text Editor"),
		makeNode("/msg2/b", "label", "Test Body"),
		act1,
		act2,
	],
)
msg2Panel = makeObj(
	FakePanel, controlTypes.Role.PANEL, "", states={controlTypes.State.FOCUSABLE}, node=msg2Node
)
app.event_gainFocus(msg2Panel, nextHandler)
twoActionsSpoken = spoken[-1]
twoActionsDesc = msg2Panel.description

# 3. ShellNotification also exposes action count in description and binds Applications / Shift+F10.
notifNode = makeNode(
	"/notif",
	"notification",
	"",
	("focused", "showing"),
	children=[
		makeNode("/notif/t", "label", "Text Editor"),
		makeNode("/notif/b", "label", "Body"),
		act1,
		act2,
	],
)
notif = object.__new__(gnome_shell.ShellNotification)
notif._propertyCache = {}
notif.node = notifNode
ScriptableObject.__init__(notif)
notifDesc = notif.description
# Named by its text; GNOME Shell leaves out "sensitive", which is not taken for unavailable.
notifName = notif.name
notifUnavailable = controlTypes.State.UNAVAILABLE in notif.states
notifAppsScript = notif.getScript(keyboardHandler.KeyboardInputGesture.fromName("applications"))

# 4. Gesture routing and invoking an item through wx.Menu + menuWindow.
gesturesSent = []


class FakeGesture:
	def send(self):
		gesturesSent.append(True)


# Notification panel without actions speaks "No actions".
plainNode = makeNode(
	"/plain", "panel", "", ("focused",), children=[makeNode("/plain/t", "label", "Info")]
)
plainPanel = makeObj(FakePanel, controlTypes.Role.PANEL, "", node=plainNode)
plainPanel.script_activateNotificationAction(FakeGesture())
noActionsSpoken = spoken[-1]

# Non-notification container panel passes gesture through.
calNode = makeNode("/cal", "panel", "", ("focused",), children=[makeNode("/cal/w", "calendar", "")])
calPanel = makeObj(FakePanel, controlTypes.Role.PANEL, "", node=calNode)
calPanel.script_activateNotificationAction(FakeGesture())

# Run the real _showNotificationActionsMenu builder with a stubbed popup choosing item 0 ("Reply & Edit").
wxApp = wx.App(False)
popupEvents = []
gui.mainFrame = types.SimpleNamespace(
	prePopup=lambda: popupEvents.append("pre"),
	postPopup=lambda: popupEvents.append("post"),
)
origPopUp = menuWindow.popUp
seenMenuTitles = []
seenLabels = []


def fakePopUp(owner, menu, title=None):
	seenMenuTitles.append(title)
	seenLabels.extend(item.GetItemLabelText() for item in menu.GetMenuItems())
	firstItem = menu.GetMenuItems()[0]
	menuWindow._deliver(owner, firstItem)
	return True


menuWindow.popUp = fakePopUp
try:
	wx.CallAfter = lambda fn, *args, **kwargs: fn(*args, **kwargs)
	msg2Panel.script_activateNotificationAction(FakeGesture())
finally:
	menuWindow.popUp = origPopUp
	wxApp.Destroy()

result = {
	"oneActionSpoken": oneActionSpoken,
	"oneActionDesc": oneActionDesc,
	"twoActionsSpoken": twoActionsSpoken,
	"twoActionsDesc": twoActionsDesc,
	"notifDesc": notifDesc,
	"notifName": notifName,
	"notifUnavailable": notifUnavailable,
	"noActionsSpoken": noActionsSpoken,
	"gesturesSent": len(gesturesSent),
	"popupEvents": popupEvents,
	"seenMenuTitles": seenMenuTitles,
	"seenLabels": seenLabels,
	"doActions": doActions,
	"bindingsOk": [
		getattr(appsScript, "__name__", None) == "script_activateNotificationAction",
		getattr(shiftF10Script, "__name__", None) == "script_activateNotificationAction",
		getattr(notifAppsScript, "__name__", None) == "script_activateNotificationAction",
	],
}
""",
	)
	assert value == {
		"oneActionSpoken": "Google Chrome Download done, 1 action",
		"oneActionDesc": "1 action",
		"twoActionsSpoken": "Text Editor Test Body, 2 actions",
		"twoActionsDesc": "2 actions",
		"notifDesc": "2 actions",
		"notifName": "Text Editor Body",
		"notifUnavailable": False,
		"noActionsSpoken": "No actions",
		"gesturesSent": 1,
		"popupEvents": ["pre", "post"],
		"seenMenuTitles": ["Notification actions"],
		"seenLabels": ["Reply & Edit", "Ignore"],
		"doActions": [["/msg2/reply", 0]],
		"bindingsOk": [True, True, True],
	}, value
