"""MATE/Kali wnck-applet Window List and Workspace Switcher app module tests (issue #160).

Run under the rig:
	TMPDIR=/tmp nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_wnckApplet.py
"""

from pathlib import Path

import harness

CODE = r"""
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
	done = harness.runChild(tmp_path, CODE, timeout=60)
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
