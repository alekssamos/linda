"""A global plugin for test_inaccessibleWindows.py: with LINDA_STALE_ACTIVE set to a window's title, that
top-level window says it is active and showing whatever it is, as Chromium and Electron say of a window
hidden to the system tray, Bitwarden's among them: they never take the active state away from it. Unset,
the plugin does nothing.
"""

import os

import globalPluginHandler
from linuxPlatform.atspi import client as clientModule
from linuxPlatform.atspi.client import NodeGone

ENVIRONMENT_VARIABLE = "LINDA_STALE_ACTIVE"


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def __init__(self) -> None:
		super().__init__()
		self._original = None
		title = os.environ.get(ENVIRONMENT_VARIABLE)
		if not title:
			return
		original = self._original = clientModule.Client.states
		#: Whether each node asked about is the window, by its key.
		isStale: dict[tuple[str, str], bool] = {}

		def states(client, node):
			found = original(client, node)
			stale = isStale.get(node.key)
			if stale is None:
				try:
					stale = client.role(node) == "frame" and client.name(node) == title
				except NodeGone:
					return found
				isStale[node.key] = stale
			return found | {"active", "showing", "visible"} if stale else found

		clientModule.Client.states = states

	def terminate(self) -> None:
		if self._original is not None:
			clientModule.Client.states = self._original
		super().terminate()
