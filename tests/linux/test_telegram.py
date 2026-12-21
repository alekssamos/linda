"""The menu of a message in Telegram Desktop, from a right click and from shift+F10, with an application
that opens its menus as Telegram does.

What is said after the menu's first item is not looked at: QMenu, unlike Telegram's own menus, has its window
announced as activated again as it opens, and NVDA then speaks the focus in that window.

LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_telegram.py
"""

import subprocess
from pathlib import Path

from atspiSession import STARTUP_TIMEOUT, Reader, startApp
from desktopSession import DesktopSession


def _spokenInMenu(desktop: DesktopSession, nvda: Reader, openMenu) -> list[str]:
	"""What NVDA says as openMenu opens a menu, which is closed again."""
	mark = desktop.mark()
	openMenu()
	spoken = nvda.settle(mark)
	mark = desktop.mark()
	desktop.press("Escape")
	nvda.settle(mark)
	return spoken


def test_messageMenu(desktop: DesktopSession, tmp_path: Path):
	startApp(desktop, "telegram", "Conversation")
	nvda = Reader(desktop, tmp_path)
	desktop.expect("Conversation", since=0, timeout=STARTUP_TIMEOUT)
	nvda.settle(0)

	# The click is where NVDA moved the mouse, beside the message: its own menu opens all the same.
	nvda.command("script moveMouseToNavigatorObject")
	nvda.settle(desktop.mark())
	spoken = _spokenInMenu(desktop, nvda, lambda: nvda.gesture("numpadMultiply"))
	assert spoken[:2] == ["Right click", "Reply 1 of 3"], spoken

	spoken = _spokenInMenu(desktop, nvda, lambda: nvda.gesture("shift+f10"))
	assert spoken[:1] == ["Reply 1 of 3"], spoken

	# The mouse was aimed at another place in the row, which is then what is clicked.
	subprocess.run(["xdotool", "mousemove_relative", "--", "-40", "0"], check=True)
	nvda.settle(desktop.mark())
	spoken = _spokenInMenu(desktop, nvda, lambda: nvda.gesture("numpadMultiply"))
	assert spoken[:2] == ["Right click", "Select 1 of 1"], spoken
	nvda.exitCleanly()
