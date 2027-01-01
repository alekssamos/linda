"""A conversation that opens its menus as Telegram Desktop does, and is named as it, so that NVDA loads its
app module. The applications key opens the menu of the current message, on its first item. A right click
opens it only at the right of the row, where the message is drawn; elsewhere the menu has only Select.
shift+F10 does nothing. Rig only."""

import os
import sys

os.environ.setdefault("QT_LINUX_ACCESSIBILITY_ALWAYS_ON", "1")
os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PyQt6.QtCore import QPoint, Qt, QTimer
from PyQt6.QtWidgets import QApplication, QListWidget, QMainWindow, QMenu

#: The width of what is drawn of a message, at the right of its row.
BUBBLE_WIDTH = 60


class Messages(QListWidget):
	def keyPressEvent(self, event):
		if event.key() != Qt.Key.Key_F10:
			super().keyPressEvent(event)

	def contextMenuEvent(self, event):
		row = self.visualItemRect(self.currentItem())
		if event.reason() == event.Reason.Mouse:
			self.openMenu(event.globalPos(), event.pos().x() > row.right() - BUBBLE_WIDTH)
		else:
			self.openMenu(self.mapToGlobal(row.center()), True)

	def openMenu(self, position, onMessage: bool) -> None:
		menu = QMenu(self)
		for name in ("Reply", "Copy Text", "Select") if onMessage else ("Select",):
			menu.addAction(name)
		menu.setActiveAction(menu.actions()[0])
		# Clear of the mouse, whose button going up would otherwise choose the first item.
		menu.popup(position + QPoint(5, 5))


app = QApplication(sys.argv)
win = QMainWindow()
win.setWindowTitle("Conversation")
messages = Messages()
messages.setAccessibleName("Messages")
messages.addItems(["Hello", "How are you"])
messages.setCurrentRow(0)
win.setCentralWidget(messages)
win.resize(500, 300)
win.show()
messages.setFocus()


def announce():
	win.activateWindow()
	print("ready", flush=True)


QTimer.singleShot(300, announce)
sys.exit(app.exec())
