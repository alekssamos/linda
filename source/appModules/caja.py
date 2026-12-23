"""App module for Caja, MATE's file manager.

Caja shows a folder it opens in the view that showed the folder before, and moves no focus: the view's
items are replaced, the window is renamed after the folder, and an item may be selected. Windows
Explorer moves the focus into the new folder's list, which NVDA speaks; here the new folder's name is
spoken, and an item Caja selects in it, such as the folder just left, becomes the focus.
"""

import api
import appModuleHandler
import controlTypes
import eventHandler
import ui
from controlTypes import State
from linuxPlatform.atspi import client as atspiClient
from linuxPlatform.atspi.client import NodeGone
from NVDAObjects.AtSpi import AtSpi, IconItem


def _isIconOfFocusedView(obj) -> bool:
	"""Whether obj is a file in an icon view that has, or last had, the focus."""
	if not isinstance(obj, IconItem):
		return False
	focus = api.getFocusObject()
	if not isinstance(focus, AtSpi):
		return False
	if focus.node == obj.atspiParentNode:
		return True
	if not isinstance(focus, IconItem):
		return False
	# The file that had the focus went with the folder it was in.
	if "defunct" in focus.atspiStates:
		return True
	# First-letter navigation (NVDAObjects.AtSpi.typeAhead) moves Caja's cursor from one file to another
	# through AT-SPI, which Caja tells of by the new file's focused state alone.
	return focus.atspiParentNode == obj.atspiParentNode and focus != obj


class CajaIcon(IconItem):
	def _get_states(self) -> set[State]:
		states = super().states
		# Caja sends selection changes on the icon but only the view knows which icons are selected.
		parent = self.atspiParentNode
		index = self.indexInParent
		if parent is None or index is None:
			return states
		client = atspiClient.client
		try:
			if "Selection" not in client.interfaces(parent):
				return states
			selected = client.isChildSelected(parent, index)
		except NodeGone:
			return states
		states.add(State.SELECTABLE)
		if selected:
			states.add(State.SELECTED)
		return states


class AppModule(appModuleHandler.AppModule):
	def chooseNVDAObjectOverlayClasses(self, obj, clsList):
		if IconItem in clsList:
			clsList.insert(0, CajaIcon)

	def event_nameChange(self, obj, nextHandler):
		if obj == api.getForegroundObject() and obj.role == controlTypes.Role.FRAME and obj.name:
			ui.message(obj.name)
			return
		nextHandler()

	def event_stateChange(self, obj, nextHandler):
		# When the cursor moves, the newly focused icon may send only a selection change.
		if (
			_isIconOfFocusedView(obj)
			and "focused" in obj.atspiStates
			and obj != eventHandler.lastQueuedFocusObject
		):
			eventHandler.queueEvent("gainFocus", obj)
			return
		nextHandler()
