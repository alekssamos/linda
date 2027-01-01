"""The item a Qt popup menu opens on, spoken though Qt does not give it the focused state.

	nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_qtPopupMenu.py

What Telegram Desktop 7.2.10, with Qt 6.12.1, was heard to send as the context menu of a message opened is
replayed through handler.pumpAll, with a client that answers as it did. The first item is announced as the
focus, by a state change and by focus:, but carries no focused state then or a second later. The items the
arrows reach carry it. Four fillers lie between the items and their popup menu.
"""

from pathlib import Path

import harness

TELEGRAM = """
	import types

	import core
	import eventHandler
	from linuxPlatform.atspi import client as atspiClient
	from linuxPlatform.atspi import handler
	from linuxPlatform.atspi.client import ROOT_PATH, Node

	core.callLater = lambda *args, **kwargs: None
	core.requestPump = lambda *args, **kwargs: None
	handler.liveRegions.handle = lambda event: False
	BUS = ":1.42"
	atspiClient._toolkits[BUS] = "Qt"
	application = Node(BUS, ROOT_PATH, None)
	parents = {}
	children = {}
	roles = {application.key: "application"}
	states = {}


	class Client:
		def processID(self, n):
			return 0

		def parent(self, n):
			return parents.get(n.key)

		def children(self, n, limit=None):
			return list(children.get(n.key, []))

		def role(self, n):
			return roles[n.key]

		def states(self, n):
			return frozenset(states[n.key])

		def toolkit(self, n):
			return "Qt"

		def interfaces(self, n):
			return frozenset({"Accessible"})

		def isHung(self, busName):
			return False

		def applications(self):
			return [application]

		def name(self, n):
			return "TelegramDesktop"

		def matchesWithState(self, n, state, count, limit=None):
			found = []
			for child in self.children(n):
				if {state, "showing"} <= states[child.key]:
					found.append(child)
				found.extend(self.matchesWithState(child, state, count))
			return found[:count]


	atspiClient._client = Client()


	def node(path, parent, role, *nodeStates):
		made = Node(BUS, path, None)
		parents[made.key] = parent
		children.setdefault(parent.key, []).append(made)
		roles[made.key] = role
		states[made.key] = set(nodeStates)
		return made


	queued = []


	def queueEvent(name, obj):
		queued.append((name, obj.node.path))
		if name == "gainFocus":
			eventHandler.lastQueuedFocusObject = obj


	eventHandler.queueEvent = queueEvent
	handler.eventObject = lambda n: types.SimpleNamespace(
		node=n, role=None, name="", states=set(), value=None, description=None, keyboardShortcut=None,
		positionInfo={}, atspiRole=roles[n.key],
	)


	def focused(n):
		return [("object:state-changed:focused", n, 1, 0, None), ("focus:", n, 0, 0, None)]


	def blurred(n):
		return [("object:state-changed:focused", n, 0, 0, None)]


	def pump(*events):
		queued.clear()
		with handler._queueLock:
			handler._queue.extend(events)
		handler.pumpAll()
		return [path for name, path in queued if name == "gainFocus"]


	window = node("/window", application, "frame", "active", "showing")
	messages = node("/messages", window, "list", "focused", "showing")
	message = node("/message", messages, "list item", "focused", "showing")
	popup = node("/popup", messages, "popup menu", "active", "showing")
	parent = popup
	for level in range(4):
		parent = node(f"/filler{level}", parent, "filler")
	reply, edit, pin = (node(path, parent, "menu item", "focusable") for path in ("/reply", "/edit", "/pin"))
	handler._setForeground(window)
	eventHandler.lastQueuedFocusObject = handler.eventObject(message)
	result = {}
"""

OPENED = (
	TELEGRAM
	+ """
	result["menu opens"] = pump(*blurred(message), *focused(reply))
	for item in (reply, edit, pin):
		states[item.key].add("showing")
	states[edit.key].add("focused")
	result["Down"] = pump(*blurred(reply), *focused(edit), *blurred(edit), *focused(edit))
"""
)


def test_firstItem(tmp_path: Path) -> None:
	"""The first item is the focus as the menu opens, once, and the next one as Down reaches it."""
	done = harness.runChild(tmp_path, OPENED, prepare="config", timeout=120)
	done.assertClean()
	assert done.value == {"menu opens": ["/reply"], "Down": ["/edit"]}, done.value


STALE = (
	TELEGRAM
	+ """
	# Down was pressed before the first item's announcement was read.
	states[edit.key] |= {"focused", "showing"}
	result["another item focused"] = pump(*focused(reply))
	states[edit.key].discard("focused")

	states[popup.key] = {"focusable"}
	result["menu closed"] = pump(*focused(reply))

	menuBar = node("/menuBar", window, "menu bar", "showing")
	quitItem = node("/quit", menuBar, "menu item", "focusable", "showing")
	result["no popup menu"] = pump(*focused(quitItem))
"""
)


def test_staleItem(tmp_path: Path) -> None:
	"""An unfocused item is not the focus once another item is, once its menu has closed, or outside a
	popup menu."""
	done = harness.runChild(tmp_path, STALE, prepare="config", timeout=120)
	done.assertClean()
	assert done.value == {"another item focused": [], "menu closed": [], "no popup menu": []}, done.value
