"""Focus and window arbitration between Wine bridge sessions and native Linux AT-SPI."""

from __future__ import annotations

import contextlib
import json
import os
import select
import socket
import struct
import threading
import time
from typing import Any

from logHandler import log

from linuxPlatform import displayServer

from . import manager

_SWAY_IPC_MAGIC = b"i3-ipc"
_SWAY_GET_TREE = 4
_SWAY_CACHE_SECONDS = 0.05

_SWITCHER_OR_SHELL_EXES = frozenset(
	{
		"marco",
		"gnome-shell",
		"kwin_wayland",
		"plasmashell",
		"mate-panel",
		"waybar",
		"mate-screensaver-dialog",
	}
)
_XWAYLAND_FRAME_APP_NAMES = frozenset({"mutter-x11-frames"})
_XWAYLAND_FRAME_PATH_PREFIX = "/org/gtk/application/mutter_x11_frames/"

_lock = threading.RLock()
_initialized = False
_wineForegroundActive = False
_preOwnGuiWineActive = False
_pendingWineRefocus = False
_wineForegroundSessionId: int | None = None
_wineForegroundHwnd: int = 0
_wineFocusHwnd: int = 0
_wineForegroundAt = 0.0
_nativeFocusedAt = 0.0
_ownGuiClosedAt = 0.0
_nativeFocusPid = 0
_stateVersion = 0

_xDisplay: Any = None
_x11Lock = threading.RLock()
_swayTreeCache: tuple[float, dict[str, Any] | None] = (0.0, None)
_gamescopeWatcherStop: threading.Event | None = None
_gamescopeWatcherThread: threading.Thread | None = None
_gamescopeWakeRead: int = -1
_gamescopeWakeWrite: int = -1
_gamescopeWineWindow: tuple[int, int] | None = None


def gamescopeWineFocused() -> bool:
	"""Read the watcher's last decision without calling X11 or AT-SPI on the keyboard thread."""
	return _gamescopeWineWindow is not None


def stateVersion() -> int:
	with _lock:
		return _stateVersion


def _procExeBasename(pid: int) -> str:
	try:
		return os.path.basename(os.readlink(f"/proc/{pid}/exe").removesuffix(" (deleted)"))
	except OSError:
		return ""


def _procArgv0(pid: int) -> str:
	try:
		with open(f"/proc/{pid}/cmdline", "rb") as f:
			raw = f.read()
		if not raw:
			return ""
		first = raw.split(b"\0", 1)[0]
		return os.fsdecode(first)
	except OSError:
		return ""


def isXWaylandFrameHelperPid(pid: int | None) -> bool:
	"""Whether *pid* is a compositor XWayland window-decoration helper such as mutter-x11-frames."""
	if not pid or pid <= 0 or pid == os.getpid():
		return False
	exe = _procExeBasename(pid).lower()
	if exe in _XWAYLAND_FRAME_APP_NAMES or "mutter-x11-frames" in exe:
		return True
	argv0 = os.path.basename(_procArgv0(pid)).lower()
	return argv0 in _XWAYLAND_FRAME_APP_NAMES or "mutter-x11-frames" in argv0


def isXWaylandFrameNode(node: Any, pid: int | None = None) -> bool:
	"""Whether AT-SPI *node* belongs to a compositor XWayland decoration frame helper (issue #108)."""
	if node is not None:
		from linuxPlatform.atspi import handler as atspiHandler

		if node.path.startswith(_XWAYLAND_FRAME_PATH_PREFIX):
			return True
		if atspiHandler._applicationNames.get(node.busName, "").lower() in _XWAYLAND_FRAME_APP_NAMES:
			return True
		if pid is None:
			pid = atspiHandler.processIDOf(node)
	return isXWaylandFrameHelperPid(pid)


def isWineLinuxPid(pid: int | None) -> bool:
	if not pid or pid <= 0 or pid == os.getpid():
		return False
	if manager.isKnownWineLinuxPid(pid):
		return True
	exe = _procExeBasename(pid).lower()
	if exe in _SWITCHER_OR_SHELL_EXES:
		return False
	if exe.startswith("wine") or exe == "wineserver":
		return True
	argv0 = os.path.basename(_procArgv0(pid)).lower()
	return argv0.endswith(".exe") and manager.hasActiveSessions()


def _isExeWmClass(classes: tuple[str, ...]) -> bool:
	for cls in classes:
		low = cls.lower()
		if low.endswith(".exe") or low == "wine":
			return True
	return False


def unbridgedSetupDialog(pid: int | None, classes: tuple[str, ...]) -> str | None:
	"""Identify Wine's own setup prompts before the bridge can see their process.

	Wine waits for wineboot to finish before starting a new process from the host, including
	our bridge. Use the installer invocation since the window title is translated.
	"""
	if not pid or not any(c.lower() in ("wineboot.exe", "control.exe") for c in classes):
		return None
	if manager.getWineProcessInfo(pid) or not _procExeBasename(pid).lower().startswith("wine"):
		return None
	try:
		with open(f"/proc/{pid}/cmdline", "rb") as f:
			args = f.read(1024).lower().rstrip(b"\0").split(b"\0")
	except OSError:
		return None
	program = args[0].replace(b"\\", b"/").rsplit(b"/", 1)[-1]
	if program == b"wineboot.exe" and args[1:] in ([b"--init"], [b"--update"]):
		return "wineboot"
	if program == b"control.exe" and len(args) == 3 and args[1] == b"appwiz.cpl":
		return {b"install_mono": "mono", b"install_gecko": "gecko"}.get(args[2])
	return None


def _getXDisplay(*, allowXWayland: bool = False) -> Any | None:
	global _xDisplay
	if displayServer.kind() != "x11" and not (allowXWayland and displayServer.xDisplayName()):
		return None
	with _x11Lock:
		if _xDisplay is not None:
			return _xDisplay
		try:
			from Xlib import display as xdisplay

			_xDisplay = xdisplay.Display()
		except Exception:  # noqa: BLE001
			_xDisplay = None
		return _xDisplay


def _repairSwayXWaylandInputFocus(winId: int) -> None:
	if not winId or not displayServer.xDisplayName() or displayServer.compositor() != "sway":
		return
	with _x11Lock:
		d = _getXDisplay(allowXWayland=True)
		if d is None:
			return
		try:
			from Xlib import X, Xatom

			focus = d.get_input_focus()
			if focus.focus not in (X.PointerRoot, X.NONE):
				return
			root = d.screen().root
			atom = d.intern_atom("_NET_ACTIVE_WINDOW")
			prop = root.get_full_property(atom, Xatom.WINDOW)
			if not prop or not prop.value or int(prop.value[0]) != winId:
				return
			win = d.create_resource_object("window", winId)
			win.set_input_focus(X.RevertToParent, X.CurrentTime)
			d.flush()
		except Exception:  # noqa: BLE001, S110
			pass


def _closeXDisplay() -> None:
	global _xDisplay
	with _x11Lock:
		d = _xDisplay
		_xDisplay = None
		if d is not None:
			try:
				d.close()
			except Exception:  # noqa: BLE001, S110
				pass


def _x11WindowInfo(winId: int) -> tuple[int | None, tuple[str, ...]]:
	if not winId:
		return None, ()
	with _x11Lock:
		d = _getXDisplay()
		if d is None:
			return None, ()
		try:
			from Xlib import X, Xatom

			win = d.create_resource_object("window", winId)
			attrs = win.get_attributes()
			if attrs is None or attrs.map_state != X.IsViewable:
				return 0, ()
			pidAtom = d.intern_atom("_NET_WM_PID")
			prop = win.get_full_property(pidAtom, Xatom.CARDINAL)
			pid = int(prop.value[0]) if prop and prop.value else None
			wmClass = win.get_wm_class() or ()
			return pid, tuple(str(c) for c in wmClass)
		except Exception:  # noqa: BLE001
			return 0, ()


def _x11ActiveWindowInfo() -> tuple[int | None, tuple[str, ...]] | None:
	with _x11Lock:
		d = _getXDisplay()
		if d is None:
			return None
		try:
			from Xlib import Xatom

			root = d.screen().root
			if displayServer.isGamescope():
				gpid = _gamescopeFocusedPid(d, root)
				if gpid is not None:
					return gpid, ()
			atom = d.intern_atom("_NET_ACTIVE_WINDOW")
			prop = root.get_full_property(atom, Xatom.WINDOW)
			if not prop or not prop.value:
				return None
			winId = int(prop.value[0])
			if not winId:
				return 0, ()
			return _x11WindowInfo(winId)
		except Exception:  # noqa: BLE001
			return None


def _xwaylandFocusedWinePid() -> int | None:
	"""Identify Wine through matching XWayland activation and keyboard focus."""
	if not displayServer.isWayland() or not displayServer.xDisplayName():
		return None

	with _x11Lock:
		d = _getXDisplay(allowXWayland=True)
		if d is None:
			return None
		try:
			from Xlib import X, Xatom

			root = d.screen().root
			activeAtom = d.intern_atom("_NET_ACTIVE_WINDOW")
			active = root.get_full_property(activeAtom, Xatom.WINDOW)
			if not active or not active.value:
				return None

			xid = int(active.value[0])
			if xid in (0, root.id):
				return None

			window = d.create_resource_object("window", xid)
			if window.get_attributes().map_state != X.IsViewable:
				return None

			focus = d.get_input_focus().focus
			if isinstance(focus, int):
				return None

			focusId = focus.id

			# The focused X window may be a child of the active window.
			for _ in range(32):
				if focus.id == xid:
					break
				if focus.id == root.id:
					return None
				focus = focus.query_tree().parent
			else:
				return None

			pidAtom = d.intern_atom("_NET_WM_PID")
			prop = window.get_full_property(pidAtom, Xatom.CARDINAL)
			if not prop or not prop.value:
				return None

			pid = int(prop.value[0])
			if not isWineLinuxPid(pid):
				return None

			# Make sure the active window did not change during the lookup.
			active = root.get_full_property(activeAtom, Xatom.WINDOW)
			if not active or not active.value or int(active.value[0]) != xid:
				return None

			currentFocus = d.get_input_focus().focus
			if isinstance(currentFocus, int) or currentFocus.id != focusId:
				return None

			return pid
		except Exception:  # noqa: BLE001
			return None


def _swayQueryTree() -> dict[str, Any] | None:
	global _swayTreeCache
	if not displayServer.isWayland() or displayServer.compositor() != "sway":
		return None
	now = time.monotonic()
	with _lock:
		cachedAt, cachedTree = _swayTreeCache
		if now - cachedAt < _SWAY_CACHE_SECONDS and cachedTree is not None:
			return cachedTree
	sockPath = os.environ.get("SWAYSOCK", "")
	if not sockPath:
		return None
	try:
		with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
			s.settimeout(0.25)
			s.connect(sockPath)
			s.sendall(_SWAY_IPC_MAGIC + struct.pack("<II", 0, _SWAY_GET_TREE))
			hdr = b""
			while len(hdr) < 14:
				chunk = s.recv(14 - len(hdr))
				if not chunk:
					return None
				hdr += chunk
			magic, length, _rtype = struct.unpack("<6sII", hdr)
			if magic != _SWAY_IPC_MAGIC or length > 8 * 1024 * 1024:
				return None
			payload = bytearray()
			while len(payload) < length:
				chunk = s.recv(length - len(payload))
				if not chunk:
					return None
				payload.extend(chunk)
		tree = json.loads(payload.decode("utf-8"))
	except (OSError, ValueError):
		return None
	with _lock:
		_swayTreeCache = (time.monotonic(), tree)
	return tree


def _findSwayFocusedNode(node: dict[str, Any]) -> dict[str, Any] | None:
	if node.get("focused"):
		return node
	for key in ("nodes", "floating_nodes"):
		for child in node.get(key) or ():
			found = _findSwayFocusedNode(child)
			if found is not None:
				return found
	return None


def _findSwayNodeAtPoint(node: dict[str, Any], x: int, y: int) -> dict[str, Any] | None:
	for key in ("floating_nodes", "nodes"):
		for child in reversed(node.get(key) or ()):
			if not child.get("visible", True):
				continue
			found = _findSwayNodeAtPoint(child, x, y)
			if found is not None:
				return found
	if node.get("pid"):
		rect = node.get("rect") or {}
		rx = rect.get("x", 0)
		ry = rect.get("y", 0)
		rw = rect.get("width", 0)
		rh = rect.get("height", 0)
		if rx <= x < rx + rw and ry <= y < ry + rh:
			return node
	return None


def _isSwayWineNode(node: dict[str, Any]) -> bool:
	pid = node.get("pid")
	if isinstance(pid, int) and pid == os.getpid():
		return False
	if isinstance(pid, int) and isWineLinuxPid(pid):
		return True
	winProps = node.get("window_properties") or {}
	cls = str(winProps.get("class") or "")
	if cls.lower().endswith(".exe"):
		if isinstance(pid, int) and pid > 0:
			manager.registerWineLinuxPid(pid)
		return True
	return False


def _atspiActiveOwner() -> tuple[bool, int, Any]:
	try:
		from linuxPlatform.atspi import handler as atspiHandler

		if not atspiHandler.isForegroundActive():
			return False, 0, None
		win = atspiHandler.activeWindow()
		if win is None or not atspiHandler.isForegroundActive():
			return False, 0, None
		pid = atspiHandler.processIDOf(win)
		return True, pid, win
	except Exception:  # noqa: BLE001
		return False, 0, None


def _atspiActiveOwnerPid() -> tuple[bool, int]:
	hasWin, pid, _win = _atspiActiveOwner()
	return hasWin, pid


def _isOwnGuiAtspiObject(obj: Any) -> tuple[bool, bool]:
	"""Return (is_own_gui_atspi, is_live)."""
	from NVDAObjects.AtSpi import AtSpi

	from linuxPlatform.atspi import handler as atspiHandler

	if not isinstance(obj, AtSpi) or obj.processID != os.getpid():
		return False, False
	try:
		states = atspiHandler.client().states(obj.node)
		if "defunct" in states or "showing" not in states:
			return True, False
		return True, bool(states & {"focused", "selected", "active", "showing"})
	except Exception:  # noqa: BLE001
		return True, False


def _isOwnGuiOverrideActive() -> bool:
	global _nativeFocusPid, _stateVersion
	try:
		import api
		import eventHandler

		sawDeadOwnGui = False
		for cand in (eventHandler.lastQueuedFocusObject, api.getFocusObject()):
			isOwn, isLive = _isOwnGuiAtspiObject(cand)
			if isOwn:
				if isLive:
					return True
				sawDeadOwnGui = True
		if sawDeadOwnGui:
			with _lock:
				if _nativeFocusPid == os.getpid():
					_nativeFocusPid = 0
					_stateVersion += 1
			return False
	except Exception:  # noqa: BLE001, S110
		pass
	with _lock:
		return (
			not _wineForegroundActive
			and _nativeFocusPid == os.getpid()
			and _nativeFocusedAt > _wineForegroundAt
		)


def isWineForeground() -> bool:
	if not manager.hasActiveSessions():
		return False
	if _isOwnGuiOverrideActive():
		return False
	kind = displayServer.kind()
	if kind == "x11":
		info = _x11ActiveWindowInfo()
		if info is not None:
			xpid, wmClasses = info
			if xpid == os.getpid():
				with _lock:
					recentPopupClose = _wineForegroundActive and (time.monotonic() - _ownGuiClosedAt) < 0.25
				if not recentPopupClose:
					return False
			elif xpid is not None and isWineLinuxPid(xpid):
				return True
			elif _isExeWmClass(wmClasses):
				if xpid:
					manager.registerWineLinuxPid(xpid)
				return True
			elif xpid:
				# An explicit non-Wine X11 window is active.
				return False
			elif xpid == 0 and not wmClasses:
				# EWMH window manager explicitly reports no active window (_NET_ACTIVE_WINDOW == 0).
				return False
	elif kind == "wayland" and displayServer.compositor() == "sway":
		tree = _swayQueryTree()
		if tree is not None:
			focused = _findSwayFocusedNode(tree)
			if focused is not None:
				if _isSwayWineNode(focused):
					xwin = focused.get("window")
					if isinstance(xwin, int) and xwin > 0:
						_repairSwayXWaylandInputFocus(xwin)
					return True
				if focused.get("pid"):
					return False
	else:
		# Generic Wayland compositor (e.g. Mutter/KWin): active native AT-SPI window wins over Wine,
		# except compositor XWayland decoration frame helpers (mutter-x11-frames) which only wrap
		# XWayland client windows (including Wine) and never own application focus (issue #108).
		# Verified XWayland focus overrides stale native AT-SPI ownership.
		if _xwaylandFocusedWinePid() is not None:
			return True
		hasWin, pid, winNode = _atspiActiveOwner()
		if (
			hasWin
			and not isXWaylandFrameNode(winNode, pid=pid)
			and (pid == os.getpid() or (pid > 0 and not isWineLinuxPid(pid)))
		):
			return False

	with _lock:
		return _wineForegroundActive


def shouldSuppressAtspiNode(node: Any) -> bool:
	if not gamescopeWineFocused() and not manager.hasActiveSessions():
		return False
	try:
		from linuxPlatform.atspi import handler as atspiHandler

		pid = atspiHandler.processIDOf(node)
	except Exception:  # noqa: BLE001
		pid = 0
	if isXWaylandFrameNode(node, pid=pid):
		return True
	if not pid or pid == os.getpid():
		return False
	exe = _procExeBasename(pid).lower()
	if exe in _SWITCHER_OR_SHELL_EXES:
		return False
	return gamescopeWineFocused() or isWineLinuxPid(pid)


def shouldSuppressFocusDesktop() -> bool:
	return isWineForeground()


def _scheduleRefocusWine() -> None:
	try:
		import core

		for delayMs in (10, 40, 100, 200):
			core.callLater(delayMs, refocusWineIfActive)
	except Exception:  # noqa: BLE001, S110
		pass


def onOwnGuiPopupClosed() -> None:
	global _wineForegroundActive, _preOwnGuiWineActive, _nativeFocusPid, _ownGuiClosedAt, _stateVersion
	shouldRefocus = False
	with _lock:
		if _nativeFocusPid == os.getpid():
			_nativeFocusPid = 0
		_ownGuiClosedAt = time.monotonic()
		if _preOwnGuiWineActive and manager.hasActiveSessions():
			_wineForegroundActive = True
			_preOwnGuiWineActive = False
			shouldRefocus = True
		_stateVersion += 1
	_notifyInputHookCapture()
	if shouldRefocus or isWineForeground():
		refocusWineIfActive()
		_scheduleRefocusWine()


def refocusWineIfActive() -> None:
	game = _gamescopeWineWindow
	if not isWineForeground() and (not game or _isOwnGuiOverrideActive()):
		return
	_notifyInputHookCapture()
	try:
		import api
		import eventHandler
		from NVDAObjects.Wine import WineObject

		focus = api.getFocusObject()
		if isinstance(focus, WineObject) and (not game or focus.processID == game[1]):
			return
		snap = manager.getFocusedSnapshot()
		if (
			snap is None
			or snap.get("windowClassName") == "#32769"
			or (game and game[1] and snap.get("linuxPid") and snap["linuxPid"] != game[1])
		):
			# Controller-only games can speak without ever sending a Wine focus event.
			if game:
				from ..atspi import handler

				handler._focusInaccessibleWindow(game[0])
			return
		obj = manager._getOrUpdateLiveObject(snap["sessionId"], snap["id"], snap)
		if obj is not None:
			eventHandler.queueEvent("gainFocus", obj)
	except Exception:  # noqa: BLE001
		log.debugWarning("Failed refocusing active Wine object", exc_info=True)


def recentlyClosedOwnGui(windowSec: float = 0.5) -> bool:
	with _lock:
		return _ownGuiClosedAt > 0.0 and (time.monotonic() - _ownGuiClosedAt) <= windowSec


def shouldAcceptWineFocus(sessionId: int, snapshot: dict[str, Any] | None) -> bool:
	global _pendingWineRefocus
	del sessionId, snapshot
	if isWineForeground():
		with _lock:
			_pendingWineRefocus = False
		return True
	with _lock:
		if _wineForegroundActive and not _isOwnGuiOverrideActive():
			_pendingWineRefocus = True
	return False


def shouldAcceptWineEvent(sessionId: int, kind: str, snapshot: dict[str, Any] | None) -> bool:
	if kind == "alert":
		return manager.hasActiveSessions()
	if not isWineForeground():
		return False
	if kind in ("liveRegion", "notification"):
		return manager.isForegroundProcessOrWindow(sessionId, snapshot)
	return True


def _notifyInputHookCapture() -> None:
	try:
		from linuxPlatform import inputHook

		inputHook.notifyCaptureChanged()
	except Exception:  # noqa: BLE001, S110
		pass


def _notifyAtspiForegroundReleased() -> None:
	try:
		from linuxPlatform.atspi import handler as atspiHandler

		atspiHandler._onX11Change("active")
	except Exception:  # noqa: BLE001, S110
		pass


def onWineForegroundWindow(sessionId: int, params: dict[str, Any]) -> None:
	global _wineForegroundActive, _preOwnGuiWineActive, _pendingWineRefocus
	global _wineForegroundSessionId, _wineForegroundHwnd, _wineFocusHwnd
	global _wineForegroundAt, _nativeFocusPid, _stateVersion
	active = bool(params.get("active", False))
	snap = params.get("snapshot")
	if active and isinstance(snap, dict) and snap.get("windowClassName") == "#32769":
		return
	hwnd = params.get("hwnd", 0)
	linuxPid = params.get("linuxPid")
	if isinstance(linuxPid, int) and not isinstance(linuxPid, bool) and linuxPid > 0:
		manager.registerWineLinuxPid(linuxPid, sessionId=sessionId)
	releasedForeground = False
	with _lock:
		if active:
			_wineForegroundActive = True
			_preOwnGuiWineActive = False
			_wineForegroundSessionId = sessionId
			_wineForegroundHwnd = int(hwnd) if isinstance(hwnd, int) else 0
			_wineFocusHwnd = 0
			_wineForegroundAt = time.monotonic()
			_nativeFocusPid = 0
		elif _wineForegroundSessionId == sessionId and (
			not hwnd or hwnd in (_wineForegroundHwnd, _wineFocusHwnd)
		):
			releasedForeground = _wineForegroundActive
			_wineForegroundActive = False
			_preOwnGuiWineActive = False
			_pendingWineRefocus = False
			_wineForegroundHwnd = 0
			_wineFocusHwnd = 0
		_stateVersion += 1
	if active and not isWineForeground() and not _isOwnGuiOverrideActive():
		with _lock:
			_pendingWineRefocus = True
	_notifyInputHookCapture()
	if releasedForeground:
		_notifyAtspiForegroundReleased()
	if active and displayServer.isWayland() and displayServer.compositor() == "sway":
		tree = _swayQueryTree()
		if tree is not None:
			focused = _findSwayFocusedNode(tree)
			if focused is not None and _isSwayWineNode(focused):
				xwin = focused.get("window")
				if isinstance(xwin, int) and xwin > 0:
					_repairSwayXWaylandInputFocus(xwin)


def onWineFocus(sessionId: int, snapshot: dict[str, Any]) -> None:
	global _wineForegroundActive, _preOwnGuiWineActive, _wineForegroundSessionId
	global _wineForegroundHwnd, _wineFocusHwnd
	global _wineForegroundAt, _nativeFocusPid, _stateVersion
	linuxPid = snapshot.get("linuxPid")
	if isinstance(linuxPid, int) and not isinstance(linuxPid, bool) and linuxPid > 0:
		manager.registerWineLinuxPid(linuxPid, sessionId=sessionId)
	# Do not steal foreground while NVDA's own native menu/dialog owns focus.
	if _isOwnGuiOverrideActive():
		return
	with _lock:
		if _nativeFocusPid == os.getpid() and _nativeFocusedAt > _wineForegroundAt:
			return
		if _nativeFocusedAt <= _wineForegroundAt or not _wineForegroundActive:
			sameSession = _wineForegroundSessionId == sessionId
			_wineForegroundActive = True
			_preOwnGuiWineActive = False
			_wineForegroundSessionId = sessionId
			hwnd = snapshot.get("hwnd", 0)
			if isinstance(hwnd, int) and hwnd:
				_wineFocusHwnd = hwnd
				if snapshot.get("isTopLevel") or not sameSession or not _wineForegroundHwnd:
					_wineForegroundHwnd = hwnd
			elif not sameSession:
				_wineForegroundHwnd = 0
				_wineFocusHwnd = 0
			_wineForegroundAt = time.monotonic()
			_nativeFocusPid = 0
			_stateVersion += 1
	_notifyInputHookCapture()


def onWineWindowDestroyed(sessionId: int, hwnd: int) -> None:
	global _wineForegroundActive, _preOwnGuiWineActive, _pendingWineRefocus
	global _wineForegroundHwnd, _wineFocusHwnd, _stateVersion
	releasedForeground = False
	with _lock:
		if _wineForegroundSessionId == sessionId:
			matchedFocus = hwnd == _wineFocusHwnd
			if matchedFocus:
				_wineFocusHwnd = 0
			if hwnd == _wineForegroundHwnd or (_wineForegroundHwnd == 0 and matchedFocus):
				releasedForeground = _wineForegroundActive
				_wineForegroundActive = False
				_preOwnGuiWineActive = False
				_pendingWineRefocus = False
				_wineForegroundHwnd = 0
				_wineFocusHwnd = 0
		_stateVersion += 1
	_notifyInputHookCapture()
	if releasedForeground:
		_notifyAtspiForegroundReleased()


def onSessionClosed(sessionId: int) -> None:
	global _wineForegroundActive, _preOwnGuiWineActive, _pendingWineRefocus
	global _wineForegroundSessionId, _wineForegroundHwnd, _wineFocusHwnd
	global _stateVersion
	releasedForeground = False
	with _lock:
		if _wineForegroundSessionId == sessionId:
			releasedForeground = _wineForegroundActive
			_wineForegroundActive = False
			_preOwnGuiWineActive = False
			_pendingWineRefocus = False
			_wineForegroundSessionId = None
			_wineForegroundHwnd = 0
			_wineFocusHwnd = 0
		_stateVersion += 1
	_notifyInputHookCapture()
	if releasedForeground:
		_notifyAtspiForegroundReleased()


def onAtspiNativeWindowActivated(pid: int | None) -> None:
	global _wineForegroundActive, _preOwnGuiWineActive, _pendingWineRefocus
	global _nativeFocusedAt, _nativeFocusPid, _stateVersion
	if pid and (isWineLinuxPid(pid) or isXWaylandFrameHelperPid(pid)):
		return
	with _lock:
		if pid and pid == os.getpid():
			_preOwnGuiWineActive = _preOwnGuiWineActive or _wineForegroundActive
		else:
			_preOwnGuiWineActive = False
		_pendingWineRefocus = False
		_nativeFocusedAt = time.monotonic()
		_nativeFocusPid = pid or 0
		_wineForegroundActive = False
		_stateVersion += 1


def onAtspiNativeWindowDeactivated(pid: int | None) -> None:
	global _wineForegroundActive, _preOwnGuiWineActive, _pendingWineRefocus
	global _nativeFocusPid, _stateVersion
	shouldRefocus = False
	with _lock:
		if pid == os.getpid() or (not pid and _nativeFocusPid == os.getpid()):
			_nativeFocusPid = 0
			if _preOwnGuiWineActive and manager.hasActiveSessions():
				_wineForegroundActive = True
				_preOwnGuiWineActive = False
				_pendingWineRefocus = False
				shouldRefocus = True
		else:
			if not pid or pid == _nativeFocusPid:
				_nativeFocusPid = 0
			if _pendingWineRefocus and _wineForegroundActive and manager.hasActiveSessions():
				_pendingWineRefocus = False
				shouldRefocus = True
		_stateVersion += 1
	_notifyInputHookCapture()
	if shouldRefocus:
		refocusWineIfActive()
		_scheduleRefocusWine()


def onAtspiNativeFocus(pid: int | None) -> None:
	global _wineForegroundActive, _preOwnGuiWineActive, _pendingWineRefocus
	global _nativeFocusedAt, _nativeFocusPid, _stateVersion
	if pid and (isWineLinuxPid(pid) or isXWaylandFrameHelperPid(pid)):
		return
	with _lock:
		if pid and pid == os.getpid():
			_preOwnGuiWineActive = _preOwnGuiWineActive or _wineForegroundActive
		else:
			_preOwnGuiWineActive = False
		_pendingWineRefocus = False
		_nativeFocusedAt = time.monotonic()
		_nativeFocusPid = pid or 0
		_wineForegroundActive = False
		_stateVersion += 1


def wineWindowAtPoint(x: int, y: int) -> bool:
	if not manager.hasActiveSessions():
		return False
	kind = displayServer.kind()
	if kind == "x11":
		try:
			from linuxPlatform import pointer

			if pointer.isAvailable():
				pid = pointer.processAt(x, y)
				if pid == os.getpid():
					return False
				if pid:
					return isWineLinuxPid(pid)
		except Exception:  # noqa: BLE001
			log.debugWarning(f"Wine arbitrator X11 point lookup failed at ({x}, {y})", exc_info=True)
		return isWineForeground()
	if kind == "wayland" and displayServer.compositor() == "sway":
		tree = _swayQueryTree()
		if tree is not None:
			node = _findSwayNodeAtPoint(tree, x, y)
			if node is not None:
				return _isSwayWineNode(node)
			return False
	return isWineForeground()


def resolveRelation(relation: Any) -> dict[str, Any] | None:
	if relation in ("focus", "foreground"):
		if not isWineForeground():
			return None
		return manager.getRelationKwargs(relation)
	if isinstance(relation, tuple) and len(relation) == 2:
		x, y = int(relation[0]), int(relation[1])
		if not wineWindowAtPoint(x, y):
			return None
		return manager.getRelationKwargs((x, y))
	return None


def _readGamescopeFocus(root: Any, focusedAtom: Any, focusableAtom: Any) -> tuple[int | None, int | None]:
	"""Return ``(windowId, pid)`` from Gamescope's X11 root focus properties."""
	from Xlib import X

	focused = root.get_full_property(focusedAtom, X.AnyPropertyType)
	if not focused or not focused.value:
		return None, None
	winId = int(focused.value[0])
	if not winId:
		return 0, None
	focusable = root.get_full_property(focusableAtom, X.AnyPropertyType)
	values = list(focusable.value) if focusable and focusable.value else []
	for i in range(0, len(values) - 2, 3):
		if int(values[i]) == winId:
			pid = int(values[i + 2])
			return winId, (pid if pid > 0 else None)
	return winId, None


def _gamescopeFocusedPid(d: Any, root: Any) -> int | None:
	"""Return the PID of Gamescope's currently focused window, or ``None``."""
	focusedAtom = d.intern_atom("GAMESCOPE_FOCUSED_WINDOW", True)
	focusableAtom = d.intern_atom("GAMESCOPE_FOCUSABLE_WINDOWS", True)
	if not focusedAtom or not focusableAtom:
		return None
	_, pid = _readGamescopeFocus(root, focusedAtom, focusableAtom)
	return pid


def _enqueueGamescopeFocusPid(pid: int, winId: int) -> None:
	import queueHandler

	queueHandler.queueFunction(queueHandler.eventQueue, _onGamescopeFocusPid, pid, winId)


def _onGamescopeFocusPid(pid: int, winId: int) -> None:
	"""Update Wine arbitration or native AT-SPI focus after a Gamescope switch."""
	global _gamescopeWineWindow
	with _lock:
		if not _initialized:
			return
	isWine = isWineLinuxPid(pid)
	if winId and not isWine:
		windowPid, classes = _x11WindowInfo(winId)
		pid = pid or windowPid or 0
		isWine = isWineLinuxPid(pid) or _isExeWmClass(classes)
	_gamescopeWineWindow = (winId, pid) if isWine and winId else None
	_notifyInputHookCapture()
	if isWine:
		refocusWineIfActive()
		_scheduleRefocusWine()
		return
	if pid <= 0:
		return
	onAtspiNativeWindowActivated(pid)
	try:
		import eventHandler

		from ..atspi import handler as atspiHandler

		client = atspiHandler.client()
		for app in atspiHandler.applications():
			try:
				if atspiHandler.processIDOf(app) != pid:
					continue
				windows = list(client.children(app))
			except Exception:
				log.debug("Gamescope AT-SPI app lookup failed for pid %d", pid, exc_info=True)
				continue
			if not windows:
				return

			def _isActiveWindow(win: Any, _client: Any = client) -> bool:
				try:
					return "active" in _client.states(win)
				except Exception:  # noqa: BLE001
					return False

			for win in sorted(windows, key=lambda w: not _isActiveWindow(w)):
				try:
					node = atspiHandler._focusIn(win)
				except Exception:  # noqa: BLE001
					node = None
				if node is not None:
					eventHandler.queueEvent("gainFocus", atspiHandler.getObject(node))
					return
			eventHandler.queueEvent("gainFocus", atspiHandler.getObject(windows[0]))
			return
	except Exception:
		log.debug("Gamescope native focus follow failed for pid %d", pid, exc_info=True)


def _drainGamescopePropertyEvents(
	d: Any,
	stopEvent: threading.Event,
	focusedAtom: Any,
	focusableAtom: Any,
) -> bool:
	"""Drain queued X11 events, pulling one first when the queue appears empty."""
	from Xlib import X

	changed = False
	if not d.pending_events() and not stopEvent.is_set():
		event = d.next_event()
		if event.type == X.PropertyNotify and event.atom in (focusedAtom, focusableAtom):
			changed = True
	while not stopEvent.is_set() and d.pending_events():
		event = d.next_event()
		if event.type == X.PropertyNotify and event.atom in (focusedAtom, focusableAtom):
			changed = True
	return changed


def _gamescopeWatchLoop(stopEvent: threading.Event, wakeRead: int) -> None:
	d: Any = None
	try:
		from Xlib import X, display

		d = display.Display(displayServer.xDisplayName())
		root = d.screen().root
		focusedAtom = d.intern_atom("GAMESCOPE_FOCUSED_WINDOW")
		focusableAtom = d.intern_atom("GAMESCOPE_FOCUSABLE_WINDOWS")
		root.change_attributes(event_mask=X.PropertyChangeMask)
		d.sync()

		lastWin, lastPid = _readGamescopeFocus(root, focusedAtom, focusableAtom)
		if lastWin:
			_enqueueGamescopeFocusPid(lastPid or 0, lastWin)

		while not stopEvent.is_set():
			if not d.pending_events():
				rlist = [d.fileno()]
				if wakeRead >= 0:
					rlist.append(wakeRead)
				readable, _, _ = select.select(rlist, [], [], 0.5)
				if stopEvent.is_set() or (wakeRead >= 0 and wakeRead in readable):
					break
				if d.fileno() not in readable:
					continue

			if not _drainGamescopePropertyEvents(d, stopEvent, focusedAtom, focusableAtom):
				continue
			if stopEvent.is_set():
				break
			winId, pid = _readGamescopeFocus(root, focusedAtom, focusableAtom)
			if (winId, pid) != (lastWin, lastPid):
				lastWin, lastPid = winId, pid
				_enqueueGamescopeFocusPid(pid or 0, winId or 0)
	except Exception:
		log.debug("Gamescope focus watcher stopped", exc_info=True)
		if not stopEvent.is_set():
			_enqueueGamescopeFocusPid(0, 0)
	finally:
		if d is not None:
			with contextlib.suppress(Exception):
				d.close()
		if wakeRead >= 0:
			with contextlib.suppress(OSError):
				os.close(wakeRead)


def _startGamescopeWatcher() -> None:
	global _gamescopeWatcherStop, _gamescopeWatcherThread, _gamescopeWakeRead, _gamescopeWakeWrite
	if _gamescopeWatcherThread is not None and _gamescopeWatcherThread.is_alive():
		return
	stopEvent = threading.Event()
	try:
		wakeRead, wakeWrite = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
	except OSError:
		wakeRead, wakeWrite = -1, -1
	_gamescopeWatcherStop = stopEvent
	_gamescopeWakeRead = wakeRead
	_gamescopeWakeWrite = wakeWrite
	thread = threading.Thread(
		target=_gamescopeWatchLoop,
		args=(stopEvent, wakeRead),
		name="GamescopeFocusWatcher",
		daemon=True,
	)
	try:
		thread.start()
	except Exception:
		log.debug("Could not start Gamescope focus watcher", exc_info=True)
		_gamescopeWatcherStop = None
		_gamescopeWatcherThread = None
		_gamescopeWakeRead = -1
		_gamescopeWakeWrite = -1
		for fd in (wakeRead, wakeWrite):
			if fd >= 0:
				with contextlib.suppress(OSError):
					os.close(fd)
		return
	_gamescopeWatcherThread = thread


def _stopGamescopeWatcher() -> None:
	global _gamescopeWatcherStop, _gamescopeWatcherThread, _gamescopeWakeRead, _gamescopeWakeWrite
	stopEvent = _gamescopeWatcherStop
	thread = _gamescopeWatcherThread
	wakeWrite = _gamescopeWakeWrite
	_gamescopeWatcherStop = None
	_gamescopeWatcherThread = None
	_gamescopeWakeRead = -1
	_gamescopeWakeWrite = -1
	if stopEvent is not None:
		stopEvent.set()
	if wakeWrite >= 0:
		with contextlib.suppress(OSError):
			os.write(wakeWrite, b"x")
		with contextlib.suppress(OSError):
			os.close(wakeWrite)
	if thread is not None:
		thread.join(timeout=1.0)


def initialize() -> None:
	global _initialized
	with _lock:
		_initialized = True
	if displayServer.isGamescope() and displayServer.xDisplayName():
		_startGamescopeWatcher()


def terminate() -> None:
	global _gamescopeWineWindow
	global _initialized, _wineForegroundActive, _preOwnGuiWineActive, _pendingWineRefocus
	global _wineForegroundSessionId, _wineForegroundHwnd, _wineFocusHwnd
	global _nativeFocusedAt, _nativeFocusPid, _stateVersion, _swayTreeCache
	_stopGamescopeWatcher()
	_gamescopeWineWindow = None
	_closeXDisplay()
	with _lock:
		_initialized = False
		_wineForegroundActive = False
		_preOwnGuiWineActive = False
		_pendingWineRefocus = False
		_wineForegroundSessionId = None
		_wineForegroundHwnd = 0
		_wineFocusHwnd = 0
		_nativeFocusedAt = 0.0
		_nativeFocusPid = 0
		_stateVersion += 1
		_swayTreeCache = (0.0, None)
