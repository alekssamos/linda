"""First-letter navigation in GTK 3's lists, as a Windows list view has it (issue 130): a character typed
on an item moves to the next item it begins, typed again goes on to the next, and characters typed
quickly make a prefix; GTK's own search box never opens. Keys are typed on the rig's display through
xdotool, so they go through NVDA's key capture as a person's do.

LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_firstLetterNavigation.py
"""

import subprocess
import time
from pathlib import Path

from atspiSession import CONFIG, STARTUP_TIMEOUT, Reader
from atspiSession import startApp as _startApp
from desktopSession import PREFIX_MARK, DesktopSession
from firstLetterApp import NEW_SEARCH, TITLE, appState


def _press(desktop: DesktopSession, *keys: str):
	return lambda: desktop.press(*keys)


def _typeQuickly(text: str):
	"""Type text with 50 ms between the characters, well within the time that makes them one prefix."""
	return lambda: subprocess.run(["xdotool", "type", "--delay", "50", text], check=True)


def test_gtkListsSearchByFirstLetter(desktop: DesktopSession, tmp_path: Path):
	app = _startApp(desktop, "firstLetter", TITLE)
	nvda = Reader(desktop, tmp_path)
	desktop.expect("Start button", since=0, timeout=STARTUP_TIMEOUT)
	nvda.settle(0)
	nvda.step(_press(desktop, "Tab"), "list", "Apples 1 of 7")

	# The tree view: a letter goes to the next item it begins, again to the one after, round to the
	# first; letters typed quickly narrow the search; case does not matter.
	nvda.step(_press(desktop, "p"), "Pears 6 of 7")
	nvda.step(_press(desktop, "p"), "Plums 7 of 7")
	nvda.step(_press(desktop, "p"), "Pears 6 of 7")
	time.sleep(NEW_SEARCH)
	nvda.step(_press(desktop, "shift+a"), "Apples 1 of 7")
	nvda.step(_press(desktop, "a"), "Avocados 2 of 7")
	time.sleep(NEW_SEARCH)
	nvda.step(_typeQuickly("bl"), "Bananas 3 of 7", "Blueberries 4 of 7")
	time.sleep(NEW_SEARCH)
	# Nothing begins with z: the focus stays, and the search starts afresh at once.
	nvda.step(_press(desktop, "z"))
	nvda.step(_press(desktop, "c"), "Cherries 5 of 7")
	state = appState(app)
	assert state["tree"] == 4, state
	# The search moves the selection with the cursor, as the arrow keys do, in a list that can hold more.
	assert state["treeSelected"] == [4], state
	assert not state["searchShowing"], state

	# GTK's icon view, which searches by nothing itself.
	nvda.step(_press(desktop, "Tab"), "list", "Ant 1 of 4")
	nvda.step(_press(desktop, "b"), "Bee 2 of 4")
	nvda.step(_press(desktop, "b"), "Bear 3 of 4")
	time.sleep(NEW_SEARCH)
	nvda.step(_press(desktop, "c"), "Cat 4 of 4")
	state = appState(app)
	assert (state["icons"], state["iconsSelected"]) == (3, [3]), state

	# GTK's list box, which searches by nothing either; its filter hides "Gold", which "g" passes over.
	nvda.step(_press(desktop, "Tab"), "list", "Alpha")
	nvda.step(_press(desktop, "g"), "Gamma")
	assert appState(app)["rows"] == 3, appState(app)
	time.sleep(NEW_SEARCH)
	nvda.step(_press(desktop, "d"), "Delta")
	state = appState(app)
	assert (state["rows"], state["rowsSelected"]) == (4, [4]), state

	# A text field after the lists gets every letter typed in it.
	nvda.step(_press(desktop, "Tab"), "edit blank")
	nvda.step(_typeQuickly("pc"), "p", "", "c", "")
	assert appState(app)["entry"] == "pc"
	nvda.exitCleanly()


def test_firstLetterNavigationOffLeavesTheKeysToTheList(desktop: DesktopSession, tmp_path: Path):
	app = _startApp(desktop, "firstLetter", TITLE)
	config = CONFIG + "[keyboard]\n\tfirstLetterNavigation = False\n"
	nvda = Reader(desktop, tmp_path, config=config)
	desktop.expect("Start button", since=0, timeout=STARTUP_TIMEOUT)
	nvda.settle(0)
	nvda.step(_press(desktop, "Tab"), "list", "Apples 1 of 7")
	mark = desktop.mark()
	desktop.press("p")
	# GTK's own search box takes the letter, and finds the item it begins itself.
	desktop.expect(f"edit{PREFIX_MARK}", f"Pears{PREFIX_MARK}", since=mark)
	nvda.settle(mark)
	assert appState(app)["tree"] == 5
	nvda.exitCleanly()
