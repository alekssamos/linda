"""NVDA's own windows in a niri session get the keyboard, which niri leaves with a full screen window.

Runs niri itself:

	LINDA_RIG_COMPOSITOR=mutter LINDA_TEST_NIRI=/usr/bin/niri tests/linux/rig python3 -m pytest tests/linux/test_niriWindows.py
"""

from pathlib import Path

import harness
import pytest
from niriSession import niriSession

CONFIG = """
hotkey-overlay { skip-at-startup; }
window-rule { match title="^Full screen$"; open-fullscreen true; }
"""

CODE = r"""
import subprocess, sys, time

import gi
gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk
import gui  # noqa: F401 - ownGui is imported by it
from linuxPlatform import niri, ownGui

said = []
ownGui._sayNotActivated = lambda: said.append(True)

OTHER = '''
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
window = Gtk.Window(title="Full screen")
window.show()
Gtk.main()
'''


def pump(condition, seconds):
	deadline = time.monotonic() + seconds
	while not condition() and time.monotonic() < deadline:
		while Gtk.events_pending():
			Gtk.main_iteration()
		time.sleep(0.01)
	return bool(condition())


def windows():
	return niri.request(niri.socketPath(), "Windows")["Windows"]


def opened(title):
	window = Gtk.Window(title=title)
	window.set_type_hint(Gdk.WindowTypeHint.DIALOG)
	window.connect("map", ownGui._awaitActivation)
	window.show()
	active = pump(window.is_active, 1.5)
	pump(lambda: False, 0.3)
	window.destroy()
	pump(lambda: all(w["title"] != title for w in windows()), 2)
	return active, len(said)


other = subprocess.Popen([sys.executable, "-c", OTHER])
try:
	inFront = lambda: any(w["title"] == "Full screen" and w["is_focused"] for w in windows())
	result = {"fullScreen": pump(inFront, 10)}
	result["asked"] = opened("Settings")
	result["backInFront"] = pump(inFront, 2)
	give, niri.giveKeyboardTo = niri.giveKeyboardTo, lambda *arguments: None
	result["notAsked"] = opened("Settings again")
	niri.giveKeyboardTo = give
	window = Gtk.Window(title="NVDA")
	window.connect("map", ownGui._awaitActivation)
	window.show()
	result["normal"] = pump(window.is_active, 1.5)
	# Another program's window is left alone, whatever its title.
	give("Full screen", lambda: False, 0.3)
	result["othersLeftAlone"] = not pump(lambda: not window.is_active(), 0.6)
finally:
	other.kill()
	other.wait()
"""


@pytest.mark.needsVariable("LINDA_TEST_NIRI")
@pytest.mark.rigSession("wayland")
def test_aWindowOfNvdasGetsTheKeyboardFromAFullScreenOne(tmp_path: Path):
	with niriSession(tmp_path, CONFIG) as (_config, environment):
		result = harness.runChild(tmp_path, CODE, env={**environment, "GDK_BACKEND": "wayland"})
	result.assertClean()
	assert result.value == {
		"fullScreen": True,
		"asked": [True, 0],
		"backInFront": True,
		# As it was: niri leaves the keyboard with the full screen window, and NVDA says so.
		"notAsked": [False, 1],
		"normal": True,
		"othersLeftAlone": True,
	}


@pytest.mark.rigSession("x11")
def test_focusRequestIsStillWantedAfterListingWindows(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
import os
from unittest.mock import patch
from linuxPlatform import niri

def check(case):
	over = False
	actions = []

	def reply(path, what):
		nonlocal over
		if what == "Windows":
			over = case == "cancelled"
			if case == "late":
				clock.monotonic.return_value = 1.1
			return {"Windows": [{"title": "Dialog", "pid": os.getpid(), "id": 7}]}
		actions.append(what)
		return {}

	with (
		patch.object(niri, "socketPath", return_value="/standin"),
		patch.object(niri, "request", reply),
		patch.object(niri, "time") as clock,
		patch.object(niri, "threading") as worker,
	):
		clock.monotonic.return_value = 0.0
		niri.giveKeyboardTo("Dialog", lambda: over, 1)
		worker.Thread.call_args.kwargs["target"]()
	return actions

result = {case: check(case) for case in ("active", "cancelled", "late")}
""",
	)
	done.assertClean()
	assert done.value == {
		"active": [{"Action": {"FocusWindow": {"id": 7}}}],
		"cancelled": [],
		"late": [],
	}
