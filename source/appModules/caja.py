"""App module for Caja, MATE's file manager.

When Caja opens a folder, it replaces the items in the same view and renames the window without
moving the keyboard focus. NVDA follows the focus back to the view, speaks the new folder's name
and follows any item Caja selects there, such as the folder just left.
"""

import api
import appModuleHandler
import controlTypes
import core
import eventHandler
import ui
from controlTypes import State
from linuxPlatform.atspi import client as atspiClient
from linuxPlatform.atspi.client import NodeGone
from NVDAObjects.AtSpi import AtSpi, IconItem
from NVDAObjects.AtSpi.typeAhead import FirstLetterIconView

#: Caja can take a few tens of milliseconds to populate a local folder after renaming its frame.
#: Limit the wait for folders that are empty or slow to load.
_FOLDER_CHECK_MS = 40
_FOLDER_RETRIES = 4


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


class CajaIconView(FirstLetterIconView):
	_openingFolder: str | None = None

	def folderOpened(self, name: str) -> None:
		"""The keyboard stayed on this view, but none of the old icons are in it any more."""
		if name == self._openingFolder:
			return
		self.invalidateFirstLetterSearch()
		self._openingFolder = name
		if eventHandler.isPendingEvents("gainFocus"):
			# Don't move focus back to the view over a new focus that is already on its way.
			self._reportFolder(name, 0)
		elif self is api.getFocusObject():
			self._reportFolder(name)
		else:
			eventHandler.queueEvent("gainFocus", self)

	def reportFocus(self) -> None:
		if self._openingFolder:
			self._reportFolder(self._openingFolder)
		else:
			super().reportFocus()

	def _reportFolder(self, name: str, triesLeft: int = _FOLDER_RETRIES) -> None:
		# Caja renames the frame before filling the view. Give the first files time to arrive so a
		# letter typed on hearing the name can find them. An empty folder still needs its name.
		if self._openingFolder != name:
			return
		if triesLeft and not self.childCount:
			core.callLater(_FOLDER_CHECK_MS, self._reportFolder, name, triesLeft - 1)
			return
		self._openingFolder = None
		foreground = api.getForegroundObject()
		if foreground and foreground.name == name:
			ui.message(name)

	def event_loseFocus(self) -> None:
		# Going up, Caja may select the folder left before the next check. Say the new folder first.
		if self._openingFolder:
			target = eventHandler.lastQueuedFocusObject
			if isinstance(target, CajaIcon) and target.atspiParentNode == self.node:
				self._reportFolder(self._openingFolder, 0)
			self._openingFolder = None
		super().event_loseFocus()


class AppModule(appModuleHandler.AppModule):
	def chooseNVDAObjectOverlayClasses(self, obj, clsList):
		if IconItem in clsList:
			clsList.insert(0, CajaIcon)
		elif FirstLetterIconView in clsList:
			clsList.insert(0, CajaIconView)

	def event_nameChange(self, obj, nextHandler):
		if obj == api.getForegroundObject() and obj.role == controlTypes.Role.FRAME and obj.name:
			# Use the container NVDA kept on the way in, as a defunct icon has lost its parent.
			focus = api.getFocusObject()
			if isinstance(focus, CajaIcon) and "defunct" in focus.atspiStates:
				focus = focus.container
			if isinstance(focus, CajaIconView) and "focused" in focus.atspiStates:
				focus.folderOpened(obj.name)
			else:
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
