"""App module for Telegram Desktop.

Telegram gives a message the bounds of its whole row, as wide as the conversation, and everything in it
the same bounds, so nothing says where in the row the message is drawn. Moving the mouse to a message
puts it in the middle of the row, often beside the message, where a right click opens a menu with only
Select in it. The applications key opens the message's own menu wherever it is drawn.

Telegram also does nothing on shift+F10, which opens the same menu elsewhere.
"""

import appModuleHandler
import controlTypes
import mouseHandler
import ui
import winUser
from globalCommands import SCRCAT_MOUSE, commands
from keyboardHandler import KeyboardInputGesture
from NVDAObjects.AtSpi import AtSpi
from scriptHandler import script


class Row(AtSpi):
	"""A message in a conversation, or a chat in the list of them."""

	def _isMouseWhereNVDAMovesIt(self) -> bool:
		"""Whether the mouse is where moving it to this row puts it, and so not aimed at a part of it."""
		location = self.location
		if not location:
			return False
		left, top, width, height = location
		# As globalCommands.script_moveMouseToNavigatorObject has it.
		return tuple(winUser.getCursorPos()) == (left + width // 2, top + height // 2)

	@script(gesture="kb:shift+f10")
	def script_contextMenu(self, gesture):
		KeyboardInputGesture.fromName("applications").send()

	@script(
		# Translators: Input help mode message for right mouse click command.
		description=_("Clicks the right mouse button once at the current mouse position"),
		category=SCRCAT_MOUSE,
		gestures=("kb:numpadMultiply", "kb(laptop):NVDA+]"),
	)
	def script_rightMouseClick(self, gesture):
		if mouseHandler.isRightMouseButtonLocked() or not self._isMouseWhereNVDAMovesIt():
			commands.script_rightMouseClick(gesture)
			return
		# Translators: Reported when right mouse button is clicked.
		ui.message(_("Right click"))
		KeyboardInputGesture.fromName("applications").send()


class AppModule(appModuleHandler.AppModule):
	def chooseNVDAObjectOverlayClasses(self, obj, clsList) -> None:
		if isinstance(obj, AtSpi) and obj.role == controlTypes.Role.LISTITEM:
			clsList.insert(0, Row)
