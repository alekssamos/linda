"""Desktop notification event integration and history privacy."""

from pathlib import Path

import harness
import pytest

CAPTURE = """
from types import SimpleNamespace

import languageHandler

languageHandler.setLanguage("en")

import NVDAHelper  # noqa: F401
import config
import notificationHistory
import ui
from NVDAObjects.AtSpi import DesktopNotification
from appModules.plasmashell import PlasmaNotification
from linuxPlatform import plasmaNotifications, sessionLock

spoken = []
ui.message = spoken.append

locked = False
sessionLock.isLocked = lambda: locked
plasmaNotifications.matchNotification = lambda *args: None

notificationHistory.clear()
DesktopNotification._lastSpoken = None
config.conf["presentation"]["reportHelpBalloons"] = True


def notification(path, text):
	return SimpleNamespace(
		node=SimpleNamespace(key=(":1.10", path)),
		notificationText=text,
		name=text,
		description="",
	)


first = notification("/first", "Backup finished")
DesktopNotification.event_alert(first)
DesktopNotification.event_alert(first)

config.conf["presentation"]["reportHelpBalloons"] = False
silent = notification("/silent", "Silent notification")
DesktopNotification.event_alert(silent)

config.conf["presentation"]["reportHelpBalloons"] = True
plasma = notification("/plasma", "Plasma notification")
PlasmaNotification.event_alert(plasma)
PlasmaNotification.event_alert(plasma)

beforeLock = notificationHistory.getNotifications()

locked = True
duringLock = notificationHistory.getNotifications()

config.conf["presentation"]["reportHelpBalloons"] = False
DesktopNotification.event_alert(
	notification("/locked", "Private locked notification")
)

locked = False

result = {
	"spoken": spoken,
	"beforeLock": [entry.text for entry in beforeLock],
	"duringLock": [entry.text for entry in duringLock],
	"afterLock": [
		entry.text for entry in notificationHistory.getNotifications()
	],
	"plasmaFallback": beforeLock[0].source is plasma,
}
"""


@pytest.mark.rigSession("x11")
def test_notificationCaptureAndLockPrivacy(tmp_path: Path):
	done = harness.runChild(tmp_path, CAPTURE)
	done.assertClean()

	expected = [
		"Plasma notification",
		"Silent notification",
		"Backup finished",
	]

	assert done.value == {
		"spoken": ["Backup finished", "Plasma notification"],
		"beforeLock": expected,
		"duringLock": [],
		"afterLock": expected,
		"plasmaFallback": True,
	}


REUSE = """
notificationHistory.clear()
called = []
button = SimpleNamespace(
	node=SimpleNamespace(key=(":1.10", "/notice/button")),
	atspiRole="button",
	actionCount=1,
	children=[],
	name="Open",
	getActionName=lambda index: "press",
	doAction=lambda index: called.append(current.notificationText),
)


def show(text):
	root = notification("/notice", text)
	root.children = [button]
	root.actionCount = 0
	root.atspiRole = "notification"
	if NOTIFICATION_CLASS is PlasmaNotification:
		root.getNotificationActions = lambda: PlasmaNotification.getNotificationActions(root)
	NOTIFICATION_CLASS.event_alert(root)
	return root


current = show("File A")
first = notificationHistory.getNotifications()[0]
saved = notificationHistory.getActions(first)[0]
# A fresh wrapper can represent the same accessible, with an identical button.
current = show("File B")
second = notificationHistory.getNotifications()[0]
assert [e.text for e in notificationHistory.getNotifications()] == ["File B", "File A"]
assert not notificationHistory.getActions(first)
assert not notificationHistory.activateAction(saved)
action = notificationHistory.getActions(second)[0]
assert notificationHistory.activateAction(action)
# The content can also change before a new alert reaches Linda.
current.notificationText = "File C"
assert not notificationHistory.activateAction(action)
result = called
"""


@pytest.mark.rigSession("x11")
@pytest.mark.parametrize("kind", ["DesktopNotification", "PlasmaNotification"])
def test_actionBelongsToOriginalNotification(tmp_path: Path, kind: str):
	done = harness.runChild(tmp_path, CAPTURE + REUSE.replace("NOTIFICATION_CLASS", kind))
	done.assertClean()
	assert done.value == ["File B"]
