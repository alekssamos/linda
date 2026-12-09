"""App module for wnck-applet, which hosts MATE panel's Window List and Workspace Switcher applets.

When focused via Ctrl+Alt+Tab on MATE, an empty Window List exposes an unnamed panel and the
Workspace Switcher exposes an unnamed object with AT-SPI role "unknown" (issue #160).
"""

import appModuleHandler
import controlTypes
from NVDAObjects import NVDAObject


class WorkspaceSwitcher(NVDAObject):
	role = controlTypes.Role.PANEL

	def _get_name(self) -> str:
		return super().name or _("Workspace Switcher")


class WindowList(NVDAObject):
	isPresentableFocusAncestor = False

	def _get_name(self) -> str:
		return super().name or _("Window List")


class AppModule(appModuleHandler.AppModule):
	def chooseNVDAObjectOverlayClasses(self, obj, clsList):
		rawRole = getattr(obj, "atspiRole", None)
		if rawRole == "unknown":
			clsList.insert(0, WorkspaceSwitcher)
		elif rawRole == "panel" and not getattr(obj, "atspiName", ""):
			clsList.insert(0, WindowList)
