"""The keyboard layout switched to is said on an X display, as MATE's, whose desktop shows nothing of it.
A Wayland session's is in test_waylandRoute.py. Run under the rig:

	LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest tests/linux/test_layoutSwitch.py
"""

from pathlib import Path

import harness
import pytest

CODE = r"""
import os, select, subprocess, threading, time

import languageHandler
from linuxPlatform.keys import layoutSwitch, route, x11
from Xlib import X, XK, display
from Xlib.ext import xtest

beforeNvdaHasALanguage = layoutSwitch.title("Russian")
languageHandler.getLanguage = lambda: "en_US"
app = display.Display()


def setLayouts(*arguments):
	subprocess.run(["setxkbmap", *arguments], check=True)
	time.sleep(0.4)


def key(name, isDown):
	xtest.fake_input(app, X.KeyPress if isDown else X.KeyRelease, app.keysym_to_keycode(XK.string_to_keysym(name)))
	app.sync()


def superSpace():
	for name, isDown in (("Super_L", True), ("space", True), ("space", False), ("Super_L", False)):
		key(name, isDown)


def lockGroup(group):
	# As MATE's keyboard indicator does, with no key.
	x11._XkbLatchLockState(
		display=app.display, opcode=opcode, deviceSpec=x11.XKB_CORE_KEYBOARD, affectModLocks=0, modLocks=0,
		lockGroup=True, groupLock=group, affectModLatches=0, modLatches=0, latchGroup=False, groupLatch=0,
	)
	app.sync()


def heard(action, seconds=0.4):
	del said[:]
	action()
	time.sleep(seconds)
	return list(said)


said = []
opcode = app.query_extension("XKEYBOARD").major_opcode
x11._XkbUseExtension(display=app.display, opcode=opcode, wantedMajor=1, wantedMinor=0)
setLayouts("-option", "", "-layout", "us,ru", "-option", "grp:win_space_toggle")
lockGroup(0)
source = route.RoutedKeySource("x11", "/nonexistent", said.append)
source.start(lambda event: False, lambda: "off")
time.sleep(0.3)
result = {"start": list(said), "beforeNvdaHasALanguage": beforeNvdaHasALanguage}
result["keys"] = [heard(superSpace), heard(superSpace)]
result["indicator"] = heard(lambda: lockGroup(1))

wakes = []
follow = select.select


def counted(*arguments):
	if threading.current_thread().name == "lindaLayoutSwitch":
		wakes.append(1)
	return follow(*arguments)


layoutSwitch.select = type("select", (), {"select": staticmethod(counted)})
heard(lambda: lockGroup(0))
wakes.clear()
result["typing"] = heard(lambda: [key(name, isDown) for name in ("a", "Shift_L", "b") for isDown in (True, False)])
result["wakesWhileTyping"] = len(wakes)
result["past"] = heard(lambda: (lockGroup(1), lockGroup(0), lockGroup(1)))
# Other layouts are set, not switched to, and the next switch is among them.
result["set"] = heard(lambda: setLayouts("-layout", "de,pl"))
lockGroup(0)
time.sleep(0.2)
result["afterSet"] = heard(lambda: lockGroup(1))
layoutSwitch.isShownByDesktop = lambda: True
result["shownByDesktop"] = heard(lambda: lockGroup(0))
source.stop()
result["threads"] = [t.name for t in threading.enumerate() if t.name == "lindaLayoutSwitch"]
setLayouts("-option", "", "-layout", "us")
"""


@pytest.mark.rigSession("x11")
def test_theLayoutSwitchedToIsSaidOnAnXDisplay(tmp_path: Path):
	result = harness.runChild(tmp_path, CODE, env={"XDG_CURRENT_DESKTOP": "MATE"})
	result.assertClean()
	assert result.value == {
		"start": [],
		"beforeNvdaHasALanguage": "Russian",
		"keys": [["Russian"], ["English (US)"]],
		"indicator": ["Russian"],
		"typing": [],
		"wakesWhileTyping": 0,
		"past": ["Russian"],
		"set": [],
		"afterSet": ["Polish"],
		"shownByDesktop": [],
		"threads": [],
	}


FAILING_CODE = r"""
import languageHandler, time
from linuxPlatform.keys import layoutSwitch

said = []


def say(message):
	said.append(message)
	if len(said) == 1:
		raise RuntimeError("the first cannot be said")


watch = layoutSwitch.XLayoutWatch(say)
watch.start()
setLayouts = __import__("subprocess").run
setLayouts(["setxkbmap", "-layout", "us,ru", "-option", ""], check=True)
time.sleep(0.4)
from linuxPlatform.keys import x11
from Xlib import display

app = display.Display()
opcode = app.query_extension("XKEYBOARD").major_opcode
x11._XkbUseExtension(display=app.display, opcode=opcode, wantedMajor=1, wantedMinor=0)
for group in (1, 0):
	x11._XkbLatchLockState(
		display=app.display, opcode=opcode, deviceSpec=x11.XKB_CORE_KEYBOARD, affectModLocks=0, modLocks=0,
		lockGroup=True, groupLock=group, affectModLatches=0, modLatches=0, latchGroup=False, groupLatch=0,
	)
	app.sync()
	time.sleep(0.4)
# As when the X server goes first.
watch._display.display.socket.shutdown(2)
time.sleep(0.4)
result = {"said": list(said), "ended": not watch._thread.is_alive()}
watch.stop()
watch.stop()
"""


@pytest.mark.rigSession("x11")
def test_oneThatCannotBeSaidOrAClosedDisplayBreaksNothing(tmp_path: Path):
	result = harness.runChild(tmp_path, FAILING_CODE, env={"XDG_CURRENT_DESKTOP": "MATE"})
	result.assertClean(ignoring=("logErrors",))
	assert result.value == {"said": ["Russian", "English (US)"], "ended": True}
	assert len(result.logErrors) == 1 and "Saying the keyboard layout switched to" in result.logErrors[0]


@pytest.mark.rigSession("x11")
def test_layoutCatalogueUsesTheXkbPrefixWhenNeeded(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
from unittest.mock import patch
import languageHandler
from linuxPlatform.keys import layoutSwitch, swayLayout

with (
	patch.object(swayLayout, "_includePaths", return_value=["/data/X11/xkb"]) as paths,
	patch.object(layoutSwitch.gettext, "translation") as translate,
):
	languageHandler.getLanguage = lambda: "ru"
	translate.return_value.gettext.return_value = "Default"
	assert layoutSwitch.title("Russian") == "Default"
	paths.assert_not_called()
	layoutSwitch._translations.cache_clear()
	translate.side_effect = [FileNotFoundError, translate.return_value]
	translate.return_value.gettext.return_value = "Русская"
	assert layoutSwitch.title("Russian") == "Русская"
	translate.assert_called_with("xkeyboard-config", localedir="/data/locale", languages=["ru"])
	languageHandler.getLanguage = lambda: "missing"
	translate.side_effect = FileNotFoundError
	assert layoutSwitch.title("Russian") == "Russian"
""",
	)
	done.assertClean()
