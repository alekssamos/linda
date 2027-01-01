"""Regression coverage for Wine focus arbitration and event ordering."""

from pathlib import Path

import harness


def test_xwaylandVerifiedFocus(tmp_path: Path):
	harness.runChild(
		tmp_path,
		"""
import os
from types import SimpleNamespace as NS
from unittest.mock import patch

import eventHandler
from Xlib import X
from linuxPlatform import displayServer
from linuxPlatform.wine import arbitrator, manager

active = [20]
pid = [12345]
mapped = [X.IsViewable]

root = NS(id=1)
root.get_full_property = lambda *_: NS(value=active.copy())

window = NS(
	id=20,
	get_attributes=lambda: NS(map_state=mapped[0]),
	get_full_property=lambda *_: NS(value=pid.copy()),
)
child = NS(id=21, query_tree=lambda: NS(parent=window))
other = NS(id=30, query_tree=lambda: NS(parent=root))
focus = [child]

display = NS(
	screen=lambda: NS(root=root),
	intern_atom=lambda name: name,
	create_resource_object=lambda *_: window,
	get_input_focus=lambda: NS(focus=focus[0]),
)

with (
	patch.dict(os.environ, {"DISPLAY": ":99"}),
	patch.object(displayServer, "kind", return_value="wayland"),
	patch.object(displayServer, "compositor", return_value="kwin"),
	patch.object(arbitrator, "_xDisplay", display),
	patch.object(arbitrator, "isWineLinuxPid", side_effect=lambda p: p == 12345),
):
	assert arbitrator._getXDisplay() is None
	assert arbitrator._getXDisplay(allowXWayland=True) is display
	assert arbitrator._xwaylandFocusedWinePid() == 12345

	# Unrelated XWayland focus must never establish Wine ownership.
	focus[0] = other
	assert arbitrator._xwaylandFocusedWinePid() is None

	focus[0] = X.PointerRoot
	assert arbitrator._xwaylandFocusedWinePid() is None
	focus[0] = child

	pid[0] = 54321
	assert arbitrator._xwaylandFocusedWinePid() is None
	pid[0] = 12345

	mapped[0] = X.IsUnmapped
	assert arbitrator._xwaylandFocusedWinePid() is None
	mapped[0] = X.IsViewable

	# Reject activation or focus changes during the lookup.
	with patch.object(root, "get_full_property", side_effect=[
		NS(value=[20]), NS(value=[30]),
	]):
		assert arbitrator._xwaylandFocusedWinePid() is None

	with patch.object(display, "get_input_focus", side_effect=[
		NS(focus=child), NS(focus=other),
	]):
		assert arbitrator._xwaylandFocusedWinePid() is None

	with (
		patch.object(manager, "hasActiveSessions", return_value=True),
		patch.object(arbitrator, "_isOwnGuiOverrideActive", return_value=False) as own,
		patch.object(arbitrator, "_atspiActiveOwner", return_value=(True, 54321, None)),
		patch.object(arbitrator, "isXWaylandFrameNode", return_value=False),
		patch.object(arbitrator, "_wineForegroundActive", True),
	):
		assert arbitrator.isWineForeground() is True

		focus[0] = other
		assert arbitrator.isWineForeground() is False

		focus[0] = child
		own.return_value = True
		assert arbitrator.isWineForeground() is False
""",
	).assertClean()


def test_winePaneFocusOrdering(tmp_path: Path):
	harness.runChild(
		tmp_path,
		"""
from types import SimpleNamespace as NS
from unittest.mock import patch

import eventHandler
from linuxPlatform.wine import arbitrator, manager

edit = {
	"id": "edit",
	"role": "EDITABLETEXT",
	"hwnd": 101,
	"winPid": 123,
	"hasText": True,
	"isPassword": False,
}

pane = {
	"id": "pane",
	"role": "PANE",
	"hwnd": 202,
	"winPid": 123,
	"hasText": False,
}

# The correct edit focus arrived before the foreground notification.
state = NS(
	focusedSnapshot=edit,
	foregroundActive=False,
	foregroundHwnd=0,
)

verified = {"snapshot": dict(edit), "foregroundHwnd": 202}

with (
	patch.object(arbitrator, "isWineForeground", return_value=True) as foreground,
	patch.object(manager, "_callSession", return_value=verified) as rpc,
):
	assert manager._isSpuriousPaneFocus(1, state, pane)
	rpc.assert_called_with(1, "a11y.getFocused", {})

	assert manager._isSpuriousPaneFocus(
		1, state, dict(pane, isTopLevel=True),
	)

	# Ensure the event handler leaves the verified edit focus intact.
	with (
		patch.object(manager, "_ensureSession", return_value=state),
		patch.object(manager, "_registerSnapshot", return_value=pane),
		patch.object(manager, "_resetBatchCache"),
		patch.object(arbitrator, "onWineFocus") as wineFocus,
	):
		manager._onFocusEvent(NS(sessionId=1), "a11y.focus", {"snapshot": pane})
		assert state.focusedSnapshot is edit
		wineFocus.assert_not_called()

	# A genuine pane, different process, or uncertain focus is accepted normally.
	rpc.return_value = {"snapshot": pane, "foregroundHwnd": 202}
	assert not manager._isSpuriousPaneFocus(1, state, pane)

	rpc.return_value = verified
	assert not manager._isSpuriousPaneFocus(1, state, dict(pane, winPid=999))

	rpc.return_value = None
	assert not manager._isSpuriousPaneFocus(1, state, pane)

	rpc.return_value = dict(verified, foregroundHwnd=0)
	assert not manager._isSpuriousPaneFocus(1, state, pane)

	# Never trust stale password-field information.
	rpc.return_value = dict(verified, snapshot=dict(edit, isPassword=True))
	assert not manager._isSpuriousPaneFocus(1, state, pane)

	foreground.return_value = False
	rpc.reset_mock()
	assert not manager._isSpuriousPaneFocus(1, state, pane)
	rpc.assert_not_called()
""",
	).assertClean()


def test_delayedNativeFocus(tmp_path: Path):
	harness.runChild(
		tmp_path,
		"""
import os
from contextlib import ExitStack
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import eventHandler
from linuxPlatform import sessionLock
from linuxPlatform.atspi import handler
from linuxPlatform.wine import arbitrator

wineFocus = type("WineFocus", (), {"__module__": "NVDAObjects.Wine"})()
node = NS(busName=":1.100", key=(":1.100", "/window"))
obj = Mock(atspiRole="text")
event = ("object:state-changed:focused", node, 1, 0, None)

with ExitStack() as stack:
	def mock(target, name, **kwargs):
		return stack.enter_context(patch.object(target, name, **kwargs))

	mock(handler, "_ownsActiveWindow", return_value=True)
	mock(handler, "_focusCandidate", return_value=node)
	mock(handler, "_inShadowTree", return_value=False)
	mock(handler, "_switchedBackTo", new=None)
	mock(handler, "eventObject", return_value=obj)
	mock(handler, "_FOCUS_PROPERTIES", new=())
	mock(handler, "client", return_value=NS(isHung=lambda _: False))
	mock(handler, "_isSwitcher", return_value=False)
	mock(handler, "_noteSelectionFocus")
	mock(handler, "_rememberWindowFocus")
	nativePid = mock(handler, "processIDOf", return_value=98765)

	mock(arbitrator, "shouldSuppressAtspiNode", return_value=False)
	verified = mock(arbitrator, "_xwaylandFocusedWinePid", return_value=12345)
	mock(arbitrator, "isWineForeground", return_value=True)
	mock(arbitrator, "onAtspiNativeFocus")

	locked = mock(sessionLock, "isLocked", return_value=False)
	mock(eventHandler, "lastQueuedFocusObject", new=wineFocus)
	queued = mock(eventHandler, "queueEvent")

	assert handler._processFocus(event) is False
	queued.assert_not_called()

	# Once Wine loses real keyboard focus, native focus must work.
	verified.return_value = None
	assert handler._processFocus(event) is True
	queued.assert_called_with("gainFocus", obj)

	# Linda's own interface must remain accessible.
	verified.return_value = 12345
	nativePid.return_value = os.getpid()
	assert handler._processFocus(event) is True

	# Do not interfere with lock-screen accessibility.
	nativePid.return_value = 98765
	locked.return_value = True
	assert handler._processFocus(event) is True
""",
	).assertClean()
