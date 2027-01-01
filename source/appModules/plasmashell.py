"""App module for plasmashell, Plasma's desktop shell: its panel, the application launcher, its popups
and notifications.

Each launcher or popup is an unnamed top-level frame that takes the keyboard, and names nothing the
user chose; as for KWin's switcher, it is neither said as it takes the focus nor as an ancestor of
what has it, and the launcher is heard from its search field and the item that has the focus.
"""

import appModuleHandler
from NVDAObjects.AtSpi import DesktopNotification

from .kwin_wayland import UnnamedTopLevel, isUnnamedTopLevel


class PlasmaNotification(DesktopNotification):
	"""A Plasma notification with its content exposed as name and description."""

	def _get_notificationText(self) -> str:
		return " ".join(part.strip() for part in (self.name, self.description) if part and part.strip())

	def event_alert(self):
		import config
		import notificationHistory
		import ui
		from linuxPlatform import plasmaNotifications

		text = self.notificationText
		spoken = (self.node.key, text)
		if not text or DesktopNotification._lastSpoken == spoken:
			return

		DesktopNotification._lastSpoken = spoken

		source = plasmaNotifications.matchNotification(self.name, self.description)

		notificationHistory.addNotification(
			text, source if source is not None else self, popupKey=self.node.key
		)

		if config.conf["presentation"]["reportHelpBalloons"]:
			ui.message(text)

	event_show = event_alert

	def getNotificationActions(self) -> list:
		"""Return one activation action per notification button."""
		from logHandler import log

		actions = []
		stack = [self]
		visited = set()

		while stack and len(visited) < 64:
			obj = stack.pop()
			if obj is None:
				continue

			try:
				key = obj.node.key
				if key in visited:
					continue
				visited.add(key)

				if getattr(obj, "atspiRole", None) == "button":
					for index in range(obj.actionCount):
						name = obj.getActionName(index)
						if name and name.casefold() == "press":
							actions.append((obj, index, obj.name or name))
							break

				stack.extend(reversed(obj.children))
			except Exception:  # noqa: BLE001
				log.debugWarning(
					"Unable to inspect Plasma notification action",
					exc_info=True,
				)

		return actions


class AppModule(appModuleHandler.AppModule):
	def chooseNVDAObjectOverlayClasses(self, obj, clsList):
		if getattr(obj, "atspiRole", None) == "notification":
			clsList.insert(0, PlasmaNotification)
		elif isUnnamedTopLevel(obj):
			clsList.insert(0, UnnamedTopLevel)

	def event_gainFocus(self, obj, nextHandler):
		if isinstance(obj, UnnamedTopLevel):
			return
		nextHandler()
