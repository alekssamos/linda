"""What NVDA says about the controls of GTK 3, GTK 4, Qt 6 and wx applications, read through AT-SPI.

Keys reach the application through xdotool. NVDA's own commands run through a plugin that takes
gesture names from a FIFO and runs them as if NVDA had captured the keys, so these tests need no
keyboard capture.

nix develop . -c tests/linux/rig python3 -m pytest tests/linux/test_atspiObjects.py
"""

from pathlib import Path

import pytest
from atspiSession import STARTUP_TIMEOUT, Reader, giveKeyboard, startApp
from desktopSession import DesktopSession


def _press(desktop: DesktopSession, *keys: str):
	return lambda: desktop.press(*keys)


def test_gtkControlsAreSpokenAsOnWindows(desktop: DesktopSession, tmp_path: Path):
	startApp(desktop, "gtkFixture", "Fixture window")
	nvda = Reader(desktop, tmp_path)
	desktop.expect(
		"Fixture window", "Press me button Does nothing Alt plus P", since=0, timeout=STARTUP_TIMEOUT
	)
	nvda.settle(0)
	tab = _press(desktop, "Tab")
	nvda.step(tab, "Enable sound check box not checked Alt plus E")
	nvda.step(tab, "Size grouping", "Medium radio button checked 2 of 3")
	nvda.step(tab, "Colour: combo box Green collapsed Alt plus C")
	nvda.step(tab, "Name: edit Alt plus N selected Alice")
	nvda.step(tab, "Volume: slider 40")
	nvda.step(tab, "Count: spin button 3 Alt plus O")
	nvda.step(tab, "Fruit: list", "Apples 1 of 3")
	nvda.step(tab, "Bold toggle button not pressed Alt plus B")
	nvda.step(tab, "Example link link")
	nvda.step(lambda: nvda.gesture("NVDA+k"), "https: slash  slash example dot invalid slash")
	nvda.step(tab, "edit Search... blank")
	nvda.step(tab, "tab control", "General tab selected 1 of 2")
	nvda.step(tab, "Press me button Does nothing Alt plus P")
	nvda.step(tab, "Enable sound check box not checked Alt plus E")
	space = _press(desktop, "space")
	nvda.step(space, "checked")
	nvda.step(space, "not checked")
	nvda.step(tab, "Size grouping", "Medium radio button checked 2 of 3")
	nvda.step(_press(desktop, "Down"), "Large radio button checked 3 of 3")
	nvda.step(lambda: nvda.gesture("NVDA+tab"), "Large radio button focused checked 3 of 3")
	nvda.step(lambda: nvda.gesture("NVDA+t"), "Fixture window")
	nvda.step(lambda: nvda.gesture("NVDA+end"), "Ready")
	nvda.step(lambda: nvda.gesture("NVDA+numpad5"), "Large radio button focused checked 3 of 3")
	parent = lambda: nvda.gesture("NVDA+numpad8")
	nvda.step(parent, "Size grouping")
	nvda.step(parent, "Fixture window")
	nvda.step(parent, "Desktop desktop pane")
	nvda.step(
		lambda: nvda.command("script navigatorObject_toFocus"),
		"Move to focus",
		"Large radio button checked 3 of 3",
	)
	nvda.step(parent, "Size grouping")
	nvda.step(parent, "Fixture window")
	nvda.step(lambda: nvda.gesture("NVDA+numpad2"), "menu bar")
	nvda.step(lambda: nvda.gesture("NVDA+numpad6"), "Press me button Does nothing Alt plus P")
	nvda.step(lambda: nvda.gesture("NVDA+numpad6"), "Enable sound check box not checked Alt plus E")
	nvda.step(lambda: nvda.gesture("NVDA+numpad4"), "Press me button Does nothing Alt plus P")
	nvda.step(tab, "Colour: combo box Green collapsed Alt plus C")
	nvda.step(_press(desktop, "Down"), "Blue")
	nvda.step(tab, "Name: edit Alt plus N selected Alice")
	nvda.step(_press(desktop, "shift+Tab"), "Colour: combo box Blue collapsed Alt plus C")
	nvda.step(_press(desktop, "Tab", "Tab"), "Name: edit Alt plus N selected Alice", "Volume: slider 40")
	nvda.step(_press(desktop, "Right"), "41")
	nvda.step(tab, "Count: spin button 3 Alt plus O")
	nvda.step(_press(desktop, "Up"), "4")
	nvda.step(tab, "Fruit: list", "Apples 1 of 3")
	nvda.step(_press(desktop, "Down"), "Pears 2 of 3")
	nvda.step(tab, "Bold toggle button not pressed Alt plus B")
	nvda.step(space, "pressed")
	nvda.step(_press(desktop, "Tab", "Tab"), "Example link link", "edit Search... blank")
	nvda.step(_press(desktop, "a"), "a", "")
	nvda.step(tab, "tab control", "General tab selected 1 of 2")
	nvda.step(_press(desktop, "shift+Tab"), "edit selected a")
	nvda.step(_press(desktop, "BackSpace"), "a", "", "selection removed")
	nvda.step(tab, "tab control", "General tab selected 1 of 2")
	nvda.step(_press(desktop, "shift+Tab"), "edit Search... blank")
	nvda.step(tab, "tab control", "General tab selected 1 of 2")
	nvda.step(_press(desktop, "Right"), "Advanced tab selected 2 of 2")
	nvda.step(_press(desktop, "F10"), "File sub Menu Alt plus F 1 of 2")
	nvda.step(_press(desktop, "Down"), "Open Ctrl plus O O 1 of 4")
	nvda.step(_press(desktop, "Down"), "Recent sub Menu R 2 of 4")
	nvda.step(_press(desktop, "Right"), "one dot txt 1 of 1")
	nvda.step(_press(desktop, "Left"), "Recent sub Menu R 2 of 4")
	nvda.step(_press(desktop, "Down"), "Wrap lines not checked W 3 of 4")
	nvda.step(_press(desktop, "Escape", "Escape"), "tab control", "Advanced tab selected 2 of 2")
	nvda.exitCleanly()


def _startQt(desktop: DesktopSession, tmp_path: Path) -> "Reader":
	"""NVDA, listening, and then the Qt fixture: a Qt program started before NVDA registered for
	events sent it none in two runs of four."""
	nvda = Reader(desktop, tmp_path)
	nvda.command("ready")
	startApp(desktop, "qtFixture", "Qt fixture window")
	return nvda


def test_qtControlsAreSpokenAsOnWindows(desktop: DesktopSession, tmp_path: Path):
	nvda = _startQt(desktop, tmp_path)
	desktop.expect(
		"Qt fixture window",
		"Press me button Does nothing Alt plus P",
		since=0,
		timeout=STARTUP_TIMEOUT,
	)
	nvda.settle(0)
	tab = _press(desktop, "Tab")
	nvda.step(tab, "Enable sound check box not checked Alt plus E")
	# Qt puts the focus on a group's first radio button, not on its checked one.
	nvda.step(tab, "Size grouping", "Small radio button not checked 1 of 3")
	# Qt binds Down to a combo box, which opens it and is no way to reach it.
	nvda.step(tab, "Colour: combo box Green collapsed")
	nvda.step(tab, "Name: edit Alt plus N selected Alice")
	nvda.step(tab, "Volume: slider 40 Alt plus V")
	nvda.step(tab, "Count: spin button 3 Alt plus O")
	nvda.step(tab, "Fruit: list Alt plus U", "Apples 1 of 3")
	nvda.step(tab, "tab control", "General tab 1 of 2")
	nvda.step(_press(desktop, "Right"), "Advanced tab 2 of 2")
	nvda.step(_press(desktop, "shift+Tab"), "Fruit: list Alt plus U", "Apples 1 of 3")
	nvda.step(_press(desktop, "Down"), "Pears 2 of 3")
	nvda.step(lambda: nvda.gesture("NVDA+tab"), "Pears list item focused selected 2 of 3")
	nvda.step(lambda: nvda.gesture("NVDA+t"), "Qt fixture window")
	nvda.step(lambda: nvda.gesture("NVDA+end"), "Ready")
	nvda.exitCleanly()


@pytest.mark.parametrize(
	("fixture", "title", "tabs"),
	[("gtkFixture", "Fixture window", 7), ("qtFixture", "Qt fixture window", 7)],
)
def test_longListsDoNotFreeze(
	desktop: DesktopSession,
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	fixture: str,
	title: str,
	tabs: int,
):
	monkeypatch.setenv("LINDA_LISTSIZE", "2000")
	if fixture == "qtFixture":
		nvda = _startQt(desktop, tmp_path)
	else:
		startApp(desktop, fixture, title)
		nvda = Reader(desktop, tmp_path)
	desktop.expect(title, since=0, timeout=STARTUP_TIMEOUT)
	nvda.settle(0)
	mark = desktop.mark()
	desktop.press(*["Tab"] * tabs)
	desktop.expect("Apples 1 of 2003", since=mark, timeout=10)
	nvda.settle(mark)
	nvda.step(_press(desktop, "End"), "Item 1999 2003 of 2003")
	nvda.step(_press(desktop, "Home"), "Apples 1 of 2003")
	nvda.exitCleanly()


def test_gtkMessageDialogIsSpokenAsADialog(desktop: DesktopSession, tmp_path: Path):
	app = startApp(desktop, "twoWindows", "First window")
	nvda = Reader(desktop, tmp_path)
	desktop.expect("First window", since=0, timeout=STARTUP_TIMEOUT)
	nvda.settle(0)
	mark = desktop.mark()
	app.stdin.write("dialog\n")
	app.stdin.flush()
	desktop.expect("Question dialog Save changes? Your edits will be lost otherwise.", since=mark)
	spoken = nvda.settle(mark)
	assert spoken.count("Question dialog Save changes? Your edits will be lost otherwise.") == 1, spoken
	nvda.step(
		lambda: nvda.gesture("NVDA+b"),
		"Question dialog Save changes? Your edits will be lost otherwise.",
		"Save changes?",
		"Your edits will be lost otherwise.",
		"Cancel button Alt plus C",
		"OK button Alt plus O",
	)
	app.stdin.write("close\n")
	app.stdin.flush()
	nvda.exitCleanly()


def test_wxDialogListFocusedBeforeItShowsSaysItsSelectedItem(desktop: DesktopSession, tmp_path: Path):
	"""A wx dialog that focuses its list before it shows leaves GTK 3's tree view cursor unset, so no
	row has the focused state; the selected row is the one Windows reports focused, and the one said."""
	app = startApp(desktop, "wxfixture", "wx fixture")
	nvda = Reader(desktop, tmp_path)
	desktop.expect("wx fixture", since=0, timeout=STARTUP_TIMEOUT)
	nvda.settle(0)
	mark = desktop.mark()
	app.stdin.write("listDialog\n")
	app.stdin.flush()
	giveKeyboard("Pick an item")
	desktop.expect("Pick an item dialog", "list", "Item 3 3 of 5", since=mark)
	nvda.settle(mark)
	nvda.step(_press(desktop, "Down"), "Item 4 4 of 5")
	nvda.exitCleanly()


def test_wxFocusedListFilledLaterSaysItsSelectedItem(desktop: DesktopSession, tmp_path: Path):
	"""A focused GTK 3 list that is filled and given a selected row later says only that its selection
	changed; that row is now its focus, as Windows reports a list's new current item."""
	app = startApp(desktop, "wxfixture", "wx fixture")
	nvda = Reader(desktop, tmp_path)
	desktop.expect("wx fixture", since=0, timeout=STARTUP_TIMEOUT)
	nvda.settle(0)
	mark = desktop.mark()
	app.stdin.write("lateListDialog\n")
	app.stdin.flush()
	giveKeyboard("Items read later")
	desktop.expect("Items read later dialog", "list", "Item 2 2 of 5", since=mark)
	nvda.settle(mark)
	nvda.step(_press(desktop, "Down"), "Item 3 3 of 5")
	nvda.exitCleanly()


def test_gtkTreeItemsAreCountedAmongTheirSiblings(desktop: DesktopSession, tmp_path: Path):
	"""GTK 3's tree view numbers its rows through every open branch; an item is counted among its
	siblings, with its level, as on Windows (issue 188); NVDA says the level first where it changes."""
	startApp(desktop, "gtkFixture", "Tree window", "tree")
	nvda = Reader(desktop, tmp_path)
	desktop.expect("Tree window", "tree view", since=0, timeout=STARTUP_TIMEOUT)
	nvda.settle(0)
	nvda.step(_press(desktop, "Down"), "level 1 Vegetables 2 of 4")
	nvda.step(_press(desktop, "End"), "Nuts collapsed 4 of 4 level 1")
	nvda.step(_press(desktop, "shift+Right"), "expanded")
	down = _press(desktop, "Down")
	nvda.step(down, "level 2 Almonds 1 of 3")
	nvda.step(down, "Cashews 2 of 3 level 2")
	nvda.step(down, "Pecans 3 of 3 level 2")
	nvda.step(_press(desktop, "Home"), "level 1 Fruit 1 of 4")
	nvda.step(_press(desktop, "End"), "level 2 Pecans 3 of 3")
	nvda.step(lambda: nvda.gesture("NVDA+tab"), "Pecans tree view item focused selected 3 of 3 level 2")
	nvda.exitCleanly()


def test_gtk4SwitchIsOnOrOff(desktop: DesktopSession, tmp_path: Path):
	"""GTK 4 gives a switch that is on the AT-SPI state checked. NVDA says a switch is on or off; Linda
	said "switch checked off" for one that was on, and "not checked off" for one that was off."""
	app = startApp(desktop, "gtk4", "GTK4 fixture")
	nvda = Reader(desktop, tmp_path)
	nvda.command("ready")
	app.stdin.write("focus switch\n")
	app.stdin.flush()
	desktop.expect("GTK 4 fixture", "Wi-Fi: switch off Alt plus W", since=0, timeout=STARTUP_TIMEOUT)
	nvda.settle(0)
	space = _press(desktop, "space")
	nvda.step(space, "on")
	nvda.step(lambda: nvda.gesture("NVDA+tab"), "Wi-Fi: switch focused on Alt plus W")
	nvda.step(space, "off")
	nvda.step(lambda: nvda.gesture("NVDA+tab"), "Wi-Fi: switch focused off Alt plus W")
	nvda.exitCleanly()


def test_gtk4ListItemsStatusBarAndContextMenu(desktop: DesktopSession, tmp_path: Path):
	"""GTK 4 leaves its list items unnamed, with the text in a label inside, and its GtkPopoverMenu items
	leave their accessible names empty and keep their text in labelled-by labels; Linda reads the item
	names rather than bare menu items (issue 36)."""
	app = startApp(desktop, "gtk4", "GTK4 fixture")
	nvda = Reader(desktop, tmp_path)
	# Once NVDA reads its commands it is listening; GTK 4 has no Collection interface, through which
	# NVDA finds the focus it starts with, so the test moves the focus to be heard.
	nvda.command("ready")
	app.stdin.write("focus list\n")
	app.stdin.flush()
	desktop.expect("GTK 4 fixture", "Items: list Alt plus I", since=0, timeout=STARTUP_TIMEOUT)
	nvda.settle(0)
	nvda.step(_press(desktop, "Down"), "Item 1 1 of 5")
	nvda.step(_press(desktop, "Down"), "Item 2 2 of 5")
	nvda.step(lambda: nvda.gesture("NVDA+end"), "Ready")
	nvda.step(_press(desktop, "shift+F10"), "Cut 1 of 3")
	nvda.step(_press(desktop, "Down"), "Copy 2 of 3")
	nvda.step(_press(desktop, "Down"), "Paste 3 of 3")
	nvda.step(_press(desktop, "Escape"), "Item 2 2 of 5")
	nvda.exitCleanly()
