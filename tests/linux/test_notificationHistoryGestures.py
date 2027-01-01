"""Notification history must preserve existing mouse routing gestures."""

from pathlib import Path

import harness
import pytest

GESTURES = """
from types import SimpleNamespace

import languageHandler

languageHandler.setLanguage("en")

import NVDAHelper  # noqa: F401
import globalCommands
import inputCore

gestures = [
	"NVDA+control+shift+n",
	"NVDA+alt+leftArrow",
	"NVDA+alt+rightArrow",
	"NVDA+alt+upArrow",
	"NVDA+shift+n",
	"NVDA+numpadMultiply",
]

result = {}

for layout in ("desktop", "laptop"):
	bindings = {}
	for chord in gestures:
		gesture = SimpleNamespace(
			normalizedIdentifiers=[
				inputCore.normalizeGestureIdentifier(
					f"kb({layout}):{chord}"
				),
				inputCore.normalizeGestureIdentifier(
					f"kb:{chord}"
				),
			]
		)
		script = globalCommands.commands.getScript(gesture)
		bindings[chord] = script.__name__ if script else None
	result[layout] = bindings
"""


@pytest.mark.rigSession("x11")
def test_notificationHistoryPreservesMouseRouting(tmp_path: Path):
	done = harness.runChild(tmp_path, GESTURES)
	done.assertClean()

	for layout in ("desktop", "laptop"):
		bindings = done.value[layout]
		assert bindings["NVDA+control+shift+n"] == "script_notificationHistory"
		assert bindings["NVDA+alt+leftArrow"] == "script_previousNotification"
		assert bindings["NVDA+alt+rightArrow"] == "script_nextNotification"
		assert bindings["NVDA+alt+upArrow"] == "script_latestNotification"

	assert done.value["laptop"]["NVDA+shift+n"] == "script_moveNavigatorObjectToMouse"
	assert done.value["desktop"]["NVDA+numpadMultiply"] == "script_moveNavigatorObjectToMouse"
