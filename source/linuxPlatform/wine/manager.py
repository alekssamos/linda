"""Linux-side Wine accessibility session manager, snapshot cache, and RPC/event dispatcher."""

from __future__ import annotations

import collections
import os
import threading
import time
import weakref
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from logHandler import log

from . import protocol
from . import server as wineServer

if TYPE_CHECKING:
	from .server import WineSession

DEFAULT_RPC_TIMEOUT = 0.4
HUNG_COOLDOWN_SECONDS = 1.0
MAX_SNAPSHOT_CACHE = 2048

_ARCH_MAP = {
	"x86": "x86",
	"x64": "AMD64",
	"arm64": "ARM64",
}

_EVENT_NAME_MAP = {
	"nameChange": "nameChange",
	"stateChange": "stateChange",
	"valueChange": "valueChange",
	"descriptionChange": "descriptionChange",
	"selectionChange": "selection",
	"caretMove": "caret",
	"textInsert": "textInsert",
	"textRemove": "textRemove",
	"liveRegion": "liveRegionChange",
	"alert": "alert",
	"show": "show",
	"documentLoadComplete": "documentLoadComplete",
}

_COALESCIBLE_EVENTS = frozenset(
	{
		"nameChange",
		"stateChange",
		"valueChange",
		"descriptionChange",
		"selectionChange",
		"caretMove",
	}
)
_BATCH_CACHE_SECONDS = 0.02


@dataclass
class WineProcessRecord:
	processID: int
	sessionId: int
	winPid: int
	linuxPid: int | None
	exeName: str
	arch: str
	exePath: str | None = None
	alive: bool = True


@dataclass
class BridgeSessionState:
	sessionId: int
	session: WineSession
	bridgeLinuxPid: int | None = None
	focusedSnapshot: dict[str, Any] | None = None
	foregroundSnapshot: dict[str, Any] | None = None
	foregroundHwnd: int = 0
	foregroundWinPid: int = 0
	foregroundActive: bool = False
	initialFocusDelivered: bool = False
	pendingFocusSnapshot: dict[str, Any] | None = None
	pendingFocusAt: float = 0.0
	lastDeliveredFocusAt: float = 0.0
	lastDeliveredFocusId: str | None = None
	focusProbeActive: bool = False
	probeAnnouncedHwnd: int = 0
	documentHosts: dict[int, tuple[str, int]] = field(default_factory=dict)
	#: Document window hwnd -> the process it belongs to, for pages that already have the keyboard.
	documentFocusTaken: dict[int, int] = field(default_factory=dict)
	#: Host window hwnds that were already used to move the keyboard into a page.
	documentHostTaken: set[int] = field(default_factory=set)
	documentFocusInFlight: bool = False
	lastDocumentFocusAt: float = 0.0
	consecutiveTimeouts: int = 0
	hungUntil: float = 0.0


_lock = threading.RLock()
_initialized = False
_sessions: dict[int, BridgeSessionState] = {}
_snapshots: collections.OrderedDict[tuple[int, str], dict[str, Any]] = collections.OrderedDict()
_liveObjects: weakref.WeakValueDictionary[tuple[int, str], Any] = weakref.WeakValueDictionary()

_procByProcessId: dict[int, WineProcessRecord] = {}
_procByKey: dict[tuple[int, int], WineProcessRecord] = {}
_procByLinuxPid: dict[int, WineProcessRecord] = {}
_knownWineLinuxPids: set[int] = set()
_sessionLinuxPids: dict[int, set[int]] = {}
#: Each Linux process ID taken for a Wine process, with its start time as it was registered: a process
#: of the same ID that started at another time is another program, as a native one the ID was given
#: to again once the Wine process ended while its bridge session went on.
_pidStartTimes: dict[int, bytes | None] = {}


def _startTime(pid: int) -> bytes | None:
	from linuxPlatform import processes

	return processes._readStartTime(pid)


def _isReusedLocked(pid: int) -> bool:
	"""Whether pid, known as a Wine process's, is now another process's, which forgets it if so."""
	if pid not in _pidStartTimes or _startTime(pid) == _pidStartTimes[pid]:
		return False
	_pidStartTimes.pop(pid, None)
	_knownWineLinuxPids.discard(pid)
	rec = _procByLinuxPid.pop(pid, None)
	if rec is not None and _procByProcessId.get(pid) is rec:
		del _procByProcessId[pid]
	for pids in _sessionLinuxPids.values():
		pids.discard(pid)
	return True


_lastActiveSessionId: int | None = None

_batchTs = 0.0
_batchArbVersion = -1
_batchFgAccepted: bool | None = None
_batchCoalescedKeys: set[tuple[int, str, str]] = set()


def _resetBatchCache() -> None:
	global _batchTs, _batchArbVersion, _batchFgAccepted
	_batchTs = 0.0
	_batchArbVersion = -1
	_batchFgAccepted = None
	_batchCoalescedKeys.clear()


def _mapArch(raw: str) -> str:
	return _ARCH_MAP.get(raw, raw or "unknown")


def registerWineLinuxPid(pid: int | None, sessionId: int | None = None) -> None:
	if not pid or pid <= 0 or pid == os.getpid():
		return
	with _lock:
		if pid not in _knownWineLinuxPids:
			_pidStartTimes[pid] = _startTime(pid)
		_knownWineLinuxPids.add(pid)
		if sessionId is not None:
			_sessionLinuxPids.setdefault(sessionId, set()).add(pid)


def isKnownWineLinuxPid(pid: int | None) -> bool:
	if not pid or pid <= 0 or pid == os.getpid():
		return False
	with _lock:
		if _isReusedLocked(pid):
			return False
		return pid in _knownWineLinuxPids or pid in _procByLinuxPid


def registerWineProcess(
	sessionId: int,
	winPid: int,
	linuxPid: int | None,
	exeName: str,
	arch: str,
) -> int:
	if linuxPid is not None and linuxPid <= 0:
		linuxPid = None
	if linuxPid is not None:
		registerWineLinuxPid(linuxPid, sessionId=sessionId)
	normArch = _mapArch(arch)
	normExe = exeName or "wine.exe"
	with _lock:
		key = (sessionId, winPid)
		rec = _procByKey.get(key)
		if rec is not None:
			if linuxPid is not None and rec.linuxPid is None:
				# Re-key from synthetic negative PID to real Linux PID if newly resolved
				_procByProcessId.pop(rec.processID, None)
				rec.linuxPid = linuxPid
				rec.processID = linuxPid
				_procByProcessId[rec.processID] = rec
				_procByLinuxPid[linuxPid] = rec
			if normExe:
				rec.exeName = normExe
			if normArch != "unknown":
				rec.arch = normArch
			rec.alive = True
			return rec.processID
		if linuxPid is not None:
			procId = linuxPid
		else:
			procId = -((sessionId * 1_000_000) + (winPid & 0xFFFFF) + 1)
			while procId in _procByProcessId:
				procId -= 1
		rec = WineProcessRecord(
			processID=procId,
			sessionId=sessionId,
			winPid=winPid,
			linuxPid=linuxPid,
			exeName=normExe,
			arch=normArch,
			alive=True,
		)
		_procByKey[key] = rec
		_procByProcessId[procId] = rec
		if linuxPid is not None:
			_procByLinuxPid[linuxPid] = rec
		return procId


def _isRecordAliveLocked(rec: WineProcessRecord) -> bool:
	if not rec.alive:
		return False
	state = _sessions.get(rec.sessionId)
	return state is None or not state.session.isClosed()


def getWineProcessInfo(processID: int | None) -> WineProcessRecord | None:
	if processID is None:
		return None
	with _lock:
		if _isReusedLocked(processID):
			return None
		rec = _procByProcessId.get(processID)
		if rec is not None and _isRecordAliveLocked(rec):
			return rec
		rec = _procByLinuxPid.get(processID)
		if rec is not None and _isRecordAliveLocked(rec):
			return rec
		return None


def isWineProcessAlive(processID: int | None) -> bool:
	if processID is None:
		return True
	with _lock:
		rec = _procByProcessId.get(processID)
		if rec is None:
			return False
		if not rec.alive:
			return False
		state = _sessions.get(rec.sessionId)
		return state is not None and not state.session.isClosed()


def _registerSnapshot(sessionId: int, snap: dict[str, Any] | None) -> dict[str, Any] | None:
	if not isinstance(snap, dict):
		return None
	objId = snap.get("id")
	if not isinstance(objId, str) or not objId:
		return None
	snap = dict(snap)
	snap["sessionId"] = sessionId
	winPid = snap.get("winPid")
	linuxPid = snap.get("linuxPid")
	exeName = snap.get("exeName")
	arch = snap.get("arch")
	if isinstance(winPid, int) and not isinstance(winPid, bool) and winPid > 0:
		procId = registerWineProcess(
			sessionId,
			winPid,
			linuxPid if isinstance(linuxPid, int) and not isinstance(linuxPid, bool) else None,
			exeName if isinstance(exeName, str) else "",
			arch if isinstance(arch, str) else "",
		)
		snap["processID"] = procId
	key = (sessionId, objId)
	with _lock:
		_snapshots[key] = snap
		_snapshots.move_to_end(key)
		while len(_snapshots) > MAX_SNAPSHOT_CACHE:
			_snapshots.popitem(last=False)
	return snap


def getCachedSnapshot(sessionId: int, objectId: str) -> dict[str, Any] | None:
	with _lock:
		key = (sessionId, objectId)
		snap = _snapshots.get(key)
		if snap is not None:
			_snapshots.move_to_end(key)
		return snap


def registerLiveObject(obj: Any) -> None:
	sessionId = getattr(obj, "sessionId", None)
	objectId = getattr(obj, "objectId", None)
	if isinstance(sessionId, int) and isinstance(objectId, str) and objectId:
		key = (sessionId, objectId)
		with _lock:
			if _liveObjects.get(key) is None:
				_liveObjects[key] = obj


def _findLiveObject(sessionId: int, objectId: str) -> Any | None:
	try:
		import api
		import eventHandler

		candidates = [
			eventHandler.lastQueuedFocusObject,
			api.getFocusObject(),
			api.getForegroundObject(),
			*api.getFocusAncestors(),
		]
		for cand in candidates:
			if (
				cand is not None
				and getattr(cand, "sessionId", None) == sessionId
				and getattr(cand, "objectId", None) == objectId
			):
				return cand
	except Exception:  # noqa: BLE001, S110
		pass
	with _lock:
		obj = _liveObjects.get((sessionId, objectId))
		if obj is not None:
			return obj
	return None


def _makeWineObject(sessionId: int, objectId: str, snap: dict[str, Any] | None = None) -> Any | None:
	from NVDAObjects.Wine import WineObject

	return WineObject(sessionId=sessionId, objectId=objectId, snapshot=snap)


def _getOrUpdateLiveObject(sessionId: int, objectId: str, snap: dict[str, Any]) -> Any | None:
	obj = _findLiveObject(sessionId, objectId)
	if obj is not None:
		obj._applySnapshot(snap)
		return obj
	return _makeWineObject(sessionId, objectId, snap)


def _ensureSession(session: WineSession) -> BridgeSessionState:
	with _lock:
		state = _sessions.get(session.sessionId)
		if state is None:
			state = BridgeSessionState(sessionId=session.sessionId, session=session)
			_sessions[session.sessionId] = state
		if session.winePid > 0:
			registerWineProcess(session.sessionId, session.winePid, None, session.exeName, session.arch)
		return state


def _pruneClosedSessions() -> None:
	activeIds = {s.sessionId for s in wineServer.getSessions() if not s.isClosed()}
	for s in wineServer.getSessions():
		if not s.isClosed():
			_ensureSession(s)
	with _lock:
		deadIds = [sid for sid, st in _sessions.items() if sid not in activeIds or st.session.isClosed()]
		deadIdSet = set(deadIds)
		deadPids: set[int] = set()
		for sid in deadIds:
			_sessions.pop(sid, None)
			deadPids.update(_sessionLinuxPids.pop(sid, set()))
			for key in [k for k in _snapshots if k[0] == sid]:
				_snapshots.pop(key, None)
			for pkey in [k for k in _procByKey if k[0] == sid]:
				rec = _procByKey.pop(pkey)
				rec.alive = False
				if _procByProcessId.get(rec.processID) is rec:
					_procByProcessId.pop(rec.processID, None)
				if rec.linuxPid:
					deadPids.add(rec.linuxPid)
		if deadIdSet:
			for pid, rec in list(_procByProcessId.items()):
				if rec.sessionId in deadIdSet:
					rec.alive = False
					_procByProcessId.pop(pid, None)
		if deadIds:
			if not _sessions:
				_knownWineLinuxPids.clear()
				_procByLinuxPid.clear()
				_sessionLinuxPids.clear()
				_pidStartTimes.clear()
			elif deadPids:
				stillActivePids: set[int] = set()
				for pids in _sessionLinuxPids.values():
					stillActivePids.update(pids)
				for rec in _procByKey.values():
					if rec.alive and rec.linuxPid:
						stillActivePids.add(rec.linuxPid)
				for lpid in deadPids:
					if lpid not in stillActivePids:
						_knownWineLinuxPids.discard(lpid)
						_pidStartTimes.pop(lpid, None)
						_procByLinuxPid.pop(lpid, None)
						_procByProcessId.pop(lpid, None)
					else:
						cur = _procByLinuxPid.get(lpid)
						if cur is not None and (cur.sessionId in deadIdSet or not cur.alive):
							repl = next(
								(r for r in _procByKey.values() if r.alive and r.linuxPid == lpid),
								None,
							)
							if repl is not None:
								_procByLinuxPid[lpid] = repl
								if _procByProcessId.get(lpid) is None and repl.processID == lpid:
									_procByProcessId[lpid] = repl
							else:
								_procByLinuxPid.pop(lpid, None)
	if deadIds:
		from . import arbitrator, vbuf

		for sid in deadIds:
			arbitrator.onSessionClosed(sid)
			vbuf.onSessionClosed(sid)


def hasActiveSessions() -> bool:
	_pruneClosedSessions()
	with _lock:
		return bool(_sessions)


def _selectSessionId(preferredSessionId: int | None = None) -> int | None:
	_pruneClosedSessions()
	with _lock:
		if preferredSessionId is not None and preferredSessionId in _sessions:
			return preferredSessionId
		if _lastActiveSessionId is not None and _lastActiveSessionId in _sessions:
			return _lastActiveSessionId
		for sid in _sessions:
			return sid
		return None


def _callSession(
	sessionId: int,
	method: str,
	params: dict[str, Any] | None = None,
	timeout: float = DEFAULT_RPC_TIMEOUT,
) -> Any:
	now = time.monotonic()
	with _lock:
		state = _sessions.get(sessionId)
		if state is None or state.session.isClosed():
			return None
		if state.hungUntil > now:
			return None
		session = state.session

	try:
		res = session.call(method, params=params, timeout=timeout)
	except TimeoutError:
		with _lock:
			st = _sessions.get(sessionId)
			if st is not None:
				st.consecutiveTimeouts += 1
				st.hungUntil = time.monotonic() + HUNG_COOLDOWN_SECONDS
		log.debugWarning(f"Wine RPC {method} timed out on session {sessionId}")
		return None
	except (ConnectionError, protocol.WineRpcError, OSError) as e:
		log.debugWarning(f"Wine RPC {method} failed on session {sessionId}: {e}")
		return None

	with _lock:
		st = _sessions.get(sessionId)
		if st is not None:
			st.consecutiveTimeouts = 0
			st.hungUntil = 0.0
	return res


def callSessionVBuf(
	sessionId: int,
	method: str,
	params: dict[str, Any] | None = None,
	timeout: float = 5.0,
) -> Any:
	"""Call a vbuf.* RPC on the dedicated Wine vbuf STA thread without triggering _hungSessions."""
	with _lock:
		state = _sessions.get(sessionId)
		if state is None or state.session.isClosed():
			return None
		session = state.session

	try:
		return session.call(method, params=params, timeout=timeout)
	except (TimeoutError, ConnectionError, protocol.WineRpcError, OSError) as e:
		log.debugWarning(f"Wine VBuf RPC {method} failed on session {sessionId}: {e}")
		return None


def sendEvent(sessionId: int, method: str, params: dict[str, Any] | None = None) -> bool:
	with _lock:
		state = _sessions.get(sessionId)
		if state is None or state.session.isClosed():
			return False
		session = state.session
	try:
		return session.sendEvent(method, params)
	except (ConnectionError, OSError):
		return False


def isSessionClosed(sessionId: int) -> bool:
	with _lock:
		state = _sessions.get(sessionId)
		return state is None or state.session.isClosed()


def hasSnapshotOrRoot(sessionId: int, objectId: str) -> bool:
	if isSessionClosed(sessionId):
		return False
	with _lock:
		if (sessionId, objectId) in _snapshots:
			return True
		st = _sessions.get(sessionId)
		if st is not None:
			if st.focusedSnapshot and st.focusedSnapshot.get("id") == objectId:
				return True
			if st.foregroundSnapshot and st.foregroundSnapshot.get("id") == objectId:
				return True
	return False


def objectFromSnapshot(sessionId: int, snapshot: dict[str, Any]) -> Any | None:
	snap = _registerSnapshot(sessionId, snapshot)
	if snap is None:
		return None
	objId = snap.get("id")
	if not isinstance(objId, str) or not objId:
		return None
	return _getOrUpdateLiveObject(sessionId, objId, snap)


def getFocusedSnapshot(sessionId: int | None = None) -> dict[str, Any] | None:
	sid = _selectSessionId(sessionId)
	if sid is None:
		return None
	res = _callSession(sid, "a11y.getFocused", {})
	if isinstance(res, dict):
		snap = _registerSnapshot(sid, res.get("snapshot"))
		if snap is not None and snap.get("windowClassName") != "#32769":
			with _lock:
				if sid in _sessions:
					_sessions[sid].focusedSnapshot = snap
			return snap
	with _lock:
		st = _sessions.get(sid)
		return st.focusedSnapshot if st is not None else None


def getForegroundHwnd(sessionId: int | None = None) -> int:
	if sessionId is not None:
		_pruneClosedSessions()
		with _lock:
			st = _sessions.get(sessionId)
			return st.foregroundHwnd if st is not None and not st.session.isClosed() else 0
	sid = _selectSessionId(None)
	if sid is None:
		return 0
	with _lock:
		st = _sessions.get(sid)
		return st.foregroundHwnd if st is not None else 0


def getRootSnapshot(sessionId: int | None = None, hwnd: int | None = None) -> dict[str, Any] | None:
	sid = _selectSessionId(sessionId)
	if sid is None:
		return None
	fgMode = hwnd is None
	if fgMode:
		with _lock:
			st = _sessions.get(sid)
			hwnd = st.foregroundHwnd if st is not None else 0
	params: dict[str, Any] = {"hwnd": int(hwnd or 0)}
	if fgMode:
		params["foreground"] = True
	elif not hwnd:
		return getFocusedSnapshot(sid)
	res = _callSession(sid, "a11y.getRoot", params)
	if isinstance(res, dict):
		snap = _registerSnapshot(sid, res.get("snapshot"))
		if snap is not None:
			fgHwnd = snap.get("hwnd")
			if fgMode and isinstance(fgHwnd, int) and fgHwnd > 0:
				with _lock:
					st = _sessions.get(sid)
					if st is not None:
						st.foregroundHwnd = fgHwnd
						st.foregroundSnapshot = snap
			return snap
	if fgMode and not hwnd:
		return getFocusedSnapshot(sid)
	return None


def getObjectProps(sessionId: int, objectId: str) -> dict[str, Any] | None:
	res = _callSession(sessionId, "a11y.getObjectProps", {"id": objectId})
	if isinstance(res, dict):
		return _registerSnapshot(sessionId, res.get("snapshot"))
	return getCachedSnapshot(sessionId, objectId)


def navigate(sessionId: int, objectId: str, direction: str) -> dict[str, Any] | None:
	res = _callSession(sessionId, "a11y.navigate", {"id": objectId, "direction": direction})
	if isinstance(res, dict):
		return _registerSnapshot(sessionId, res.get("snapshot"))
	return None


def doAction(
	sessionId: int,
	objectId: str,
	actionIndex: int = 0,
	actionName: str | None = None,
) -> bool:
	params: dict[str, Any] = {"id": objectId, "actionIndex": actionIndex}
	if actionName:
		params["actionName"] = actionName
	res = _callSession(sessionId, "a11y.doAction", params)
	return bool(isinstance(res, dict) and res.get("ok"))


def setValue(sessionId: int, objectId: str, value: str) -> bool:
	res = _callSession(sessionId, "a11y.setValue", {"id": objectId, "value": value})
	return bool(isinstance(res, dict) and res.get("ok"))


def setFocus(sessionId: int, objectId: str) -> bool:
	res = _callSession(sessionId, "a11y.setFocus", {"id": objectId})
	return bool(isinstance(res, dict) and res.get("ok"))


def hitTest(x: int, y: int, hwnd: int | None = None, sessionId: int | None = None) -> dict[str, Any] | None:
	sid = _selectSessionId(sessionId)
	if sid is None:
		return None
	params: dict[str, Any] = {"x": int(x), "y": int(y)}
	if hwnd is not None:
		params["hwnd"] = int(hwnd)
	res = _callSession(sid, "a11y.hitTest", params)
	if isinstance(res, dict):
		return _registerSnapshot(sid, res.get("snapshot"))
	return None


def textInfoOp(sessionId: int, objectId: str, op: str, **kwargs: Any) -> dict[str, Any] | None:
	params: dict[str, Any] = {"id": objectId, "op": op}
	params.update(kwargs)
	res = _callSession(sessionId, "a11y.textInfoOp", params)
	return res if isinstance(res, dict) else None


def getRelationKwargs(relation: Any) -> dict[str, Any] | None:
	if relation == "focus":
		snap = getFocusedSnapshot()
	elif relation == "foreground":
		snap = getRootSnapshot()
	elif isinstance(relation, tuple) and len(relation) == 2:
		snap = hitTest(int(relation[0]), int(relation[1]))
	else:
		return None
	if snap is None:
		return None
	return {
		"sessionId": snap["sessionId"],
		"objectId": snap["id"],
		"snapshot": snap,
	}


#: Delays, in milliseconds, at which a focus snapshot the foreground gate dropped is offered again.
#: Wine reports a window's first element focus before, at, or just after the window becomes active,
#: and the window manager's idea of the active window catches up asynchronously, so a single fixed
#: delay is not enough: whichever of the two events arrives first, the other one may still find the
#: gate shut.
_PENDING_FOCUS_REPLAY_DELAYS = (120, 300, 700, 1500, 2500)
#: A dropped focus snapshot older than this is stale: the user has moved on by then.
_PENDING_FOCUS_MAX_AGE = 3.0


def _deliverPendingFocus(session: WineSession, state: BridgeSessionState, pendingAt: float) -> bool:
	"""Announce a dropped focus snapshot if its window has become foreground.

	Returns True when the snapshot is settled — delivered, superseded or stale — and False when the
	window is still not foreground and another attempt may succeed.
	"""
	from . import arbitrator

	with _lock:
		snap = state.pendingFocusSnapshot
		storedAt = state.pendingFocusAt
		deliveredAt = state.lastDeliveredFocusAt
	if not isinstance(snap, dict) or storedAt != pendingAt:
		return True
	objId = snap.get("id")
	if not isinstance(objId, str) or not objId:
		return True
	if time.monotonic() - pendingAt > _PENDING_FOCUS_MAX_AGE or deliveredAt >= pendingAt:
		return True
	if isSessionClosed(session.sessionId):
		return True
	if not isForegroundProcessOrWindow(session.sessionId, snap):
		return False
	if not arbitrator.isWineForeground():
		return False
	with _lock:
		if state.pendingFocusSnapshot is not snap or state.lastDeliveredFocusAt >= pendingAt:
			return True
		state.pendingFocusSnapshot = None
		state.initialFocusDelivered = True
		state.lastDeliveredFocusAt = time.monotonic()
		state.lastDeliveredFocusId = objId
	import eventHandler

	obj = _makeWineObject(session.sessionId, objId, snap)
	if obj is not None:
		log.info(f"WineDebug: replayed dropped focus {objId}")
		eventHandler.queueEvent("gainFocus", obj)
	return True


def _schedulePendingFocusReplay(
	session: WineSession, state: BridgeSessionState, pendingAt: float, attempt: int = 0
) -> None:
	"""Try to deliver a dropped focus snapshot now and, while the gate stays shut, again later."""
	if attempt >= len(_PENDING_FOCUS_REPLAY_DELAYS):
		log.info("WineDebug: gave up replaying a dropped focus")
		return
	import core

	def attemptDelivery() -> None:
		if isSessionClosed(session.sessionId):
			return
		if _deliverPendingFocus(session, state, pendingAt):
			return
		_schedulePendingFocusReplay(session, state, pendingAt, attempt + 1)

	core.callLater(_PENDING_FOCUS_REPLAY_DELAYS[attempt], attemptDelivery)


def _scheduleDroppedFocusReplay(
	session: WineSession, state: BridgeSessionState, params: dict[str, Any], *, afterSync: bool
) -> None:
	"""Announce the element focus the foreground gate dropped while a window was still activating.

	Wine reports a new window's first element focus before the window manager makes that window
	active, so ``_onFocusEvent`` rejects it as background noise. Wine does not send that snapshot
	again once the window is foreground, so without this replay the window title stays the last
	thing spoken until the user clicks into the window.
	"""
	from . import controller

	with _lock:
		snap = state.pendingFocusSnapshot
		pendingAt = state.pendingFocusAt
		deliveredAt = state.lastDeliveredFocusAt
	if not isinstance(snap, dict):
		return
	objId = snap.get("id")
	if not isinstance(objId, str) or not objId:
		return
	if time.monotonic() - pendingAt > _PENDING_FOCUS_MAX_AGE or deliveredAt >= pendingAt:
		return
	fgSnapshot = params.get("snapshot")
	if isinstance(fgSnapshot, dict) and fgSnapshot.get("id") == objId:
		return

	def firstAttempt() -> None:
		if _deliverPendingFocus(session, state, pendingAt):
			return
		_schedulePendingFocusReplay(session, state, pendingAt, 1)

	if afterSync and controller.runAfterSyncSsml(firstAttempt):
		return
	_schedulePendingFocusReplay(session, state, pendingAt, 0)


#: Delays, in milliseconds, at which a freshly connected bridge is asked for its focused object.
#: Wine does not always emit a focus or foreground event for a window that opens without a click
#: into it — the Windows-level foreground it reports can stay unset until the window is activated
#: by the user — so the first snapshot may have to be asked for rather than waited for.
_FOCUS_PROBE_DELAYS = (0, 300, 700, 1200, 2000, 3000)
#: How long one probe RPC waits before the next attempt. A probe that times out must not mark the
#: session hung for the speech path the way a regular RPC call does.
_FOCUS_PROBE_RPC_TIMEOUT = 1.0

#: The window class Wine's HTML host (hh.exe, iexplore) puts a document into.
_DOCUMENT_HOST_CLASS = "Internet Explorer_Server"
#: The container windows Wine's HTML host (hh.exe, iexplore) keeps the keyboard on when a page
#: opens. The keyboard moves into the page only on a click: until then the page neither speaks nor
#: takes typing. Focusing what that click would land on is what happens instead.
_HTML_CONTAINER_CLASSES = frozenset(
	{
		"HH Parent",
		"HH Child",
		"IEFrame",
		"Shell Embedding",
		"Shell DocObject View",
		"Internet Explorer_Server",
	}
)
#: Long enough for the document window and its content to exist after the frame takes focus.
_DOCUMENT_FOCUS_DELAYS = (350, 900, 1800, 3000, 5000)
#: Do not start chasing a page more often than this while the focus still sits on a container.
_DOCUMENT_FOCUS_COOLDOWN = 2.0


#: The process whose session carries the accessibility bridge. The controller-client host shares
#: the transport but has no accessibility state to ask about.
_BRIDGE_EXE_NAMES = frozenset({"linda_wine_bridge64.exe"})


def _onSessionConnected(session: WineSession) -> None:
	"""Start asking a newly connected bridge for its focus, on the main thread."""
	_ensureSession(session)
	if session.exeName.strip().lower() not in _BRIDGE_EXE_NAMES:
		return
	import wx

	wx.CallAfter(_startFocusProbeChain, session)


def _startFocusProbeChain(session: WineSession) -> None:
	"""Begin a bounded series of focus probes for *session*, unless one is already running."""
	state = _ensureSession(session)
	with _lock:
		if state.focusProbeActive:
			return
		state.focusProbeActive = True
	_probeInitialFocus(session, state, 0)


def _probeInitialFocus(session: WineSession, state: BridgeSessionState, attempt: int) -> None:
	if isSessionClosed(session.sessionId) or not state.focusProbeActive:
		return
	if attempt >= len(_FOCUS_PROBE_DELAYS):
		with _lock:
			state.focusProbeActive = False
		log.info(f"WineDebug: focus probe gave up on session {session.sessionId}")
		return
	import core

	core.callLater(
		_FOCUS_PROBE_DELAYS[attempt],
		_startFocusProbe,
		session,
		state,
		attempt,
	)


def _probeSession(sessionId: int, method: str, params: dict[str, Any]) -> Any:
	"""Ask a session for its state as a probe, without marking it hung on a slow answer."""
	with _lock:
		state = _sessions.get(sessionId)
		if state is None or state.session.isClosed():
			return None
		session = state.session
	try:
		return session.call(method, params=params, timeout=_FOCUS_PROBE_RPC_TIMEOUT)
	except (TimeoutError, ConnectionError, protocol.WineRpcError, OSError) as e:
		log.debugWarning(f"Wine probe {method} failed on session {sessionId}: {e}")
		return None


def _startFocusProbe(session: WineSession, state: BridgeSessionState, attempt: int) -> None:
	"""Ask the bridge off the main thread: its answer may take a moment the speech queue must not wait for."""
	if isSessionClosed(session.sessionId) or not state.focusProbeActive:
		return
	sid = session.sessionId

	def worker() -> None:
		focusRes = _probeSession(sid, "a11y.getFocused", {})
		rootRes = _probeSession(sid, "a11y.getRoot", {"hwnd": 0, "foreground": True})
		import wx

		wx.CallAfter(_deliverProbeResult, session, state, attempt, focusRes, rootRes)

	threading.Thread(target=worker, name=f"lindaWineFocusProbe.{sid}", daemon=True).start()


def _deliverProbeResult(
	session: WineSession,
	state: BridgeSessionState,
	attempt: int,
	focusRes: Any,
	rootRes: Any,
) -> None:
	"""Announce what a probe found, or ask again later when it found nothing usable yet."""
	if isSessionClosed(session.sessionId) or not state.focusProbeActive:
		return
	focusSnap = focusRes.get("snapshot") if isinstance(focusRes, dict) else None
	if not isinstance(focusSnap, dict):
		focusSnap = None
	rootSnap = rootRes.get("snapshot") if isinstance(rootRes, dict) else None
	if not isinstance(rootSnap, dict):
		rootSnap = None
	fgHwnd = focusRes.get("foregroundHwnd") if isinstance(focusRes, dict) else None
	from . import arbitrator

	wineForeground = arbitrator.isWineForeground()
	with _lock:
		announcedHwnd = state.probeAnnouncedHwnd
		currentFocusId = state.focusedSnapshot.get("id") if isinstance(state.focusedSnapshot, dict) else None
		focusDelivered = state.lastDeliveredFocusAt > 0
	if focusSnap is not None and focusDelivered and focusSnap.get("id") == currentFocusId:
		# The element is already the announced focus — a window showing in the background must not
		# make the focused field speak again.
		focusSnap = None
	log.info(
		f"WineDebug: focus probe {attempt} session={session.sessionId} foregroundHwnd={fgHwnd} "
		f"focus={focusSnap.get('id') if focusSnap else None} "
		f"root={rootSnap.get('id') if rootSnap else None} "
		f"wineForeground={wineForeground} announcedHwnd={announcedHwnd}"
	)
	if focusSnap is None and rootSnap is None:
		_probeInitialFocus(session, state, attempt + 1)
		return
	if not wineForeground:
		# The bridge answered, but X does not consider a Wine window active: whatever it saw belongs
		# to a window behind another one, and announcing it now would speak for the wrong window.
		_probeInitialFocus(session, state, attempt + 1)
		return
	if rootSnap is not None and rootSnap.get("hwnd") != announcedHwnd:
		_onForegroundWindowEvent(
			session,
			"a11y.foregroundWindow",
			{
				"hwnd": rootSnap.get("hwnd", 0),
				"active": True,
				"winPid": rootSnap.get("winPid", 0),
				"linuxPid": rootSnap.get("linuxPid"),
				"exeName": rootSnap.get("exeName", ""),
				"arch": rootSnap.get("arch", ""),
				"title": rootSnap.get("name") or "",
				"snapshot": rootSnap,
			},
		)
		with _lock:
			state.probeAnnouncedHwnd = rootSnap.get("hwnd") or 0
	# A focus is what the user is waiting for; a window title alone keeps the chain looking for it.
	if focusSnap is not None:
		_onFocusEvent(session, "a11y.focus", {"snapshot": focusSnap})
		with _lock:
			state.focusProbeActive = False
		return
	_probeInitialFocus(session, state, attempt + 1)


_ACTIVATION_ECHO_MAX_AGE = 2.0


def _isActivationEcho(st: BridgeSessionState, snap: dict[str, Any], prevFocus: dict[str, Any] | None) -> bool:
	"""Whether *snap*, a top-level window, only repeats the activation of a child that just took focus.

	Wine reports the child control when a window is activated and, a moment later, the window itself
	as focused. Delivering the window would move NVDA's focus off the control the user types into:
	the next keys would not be echoed, and the title would be spoken twice. The child's own focus has
	already announced the window, so the repeat is dropped.
	"""
	if not isinstance(prevFocus, dict) or prevFocus.get("isTopLevel"):
		return False
	if not snap.get("isTopLevel"):
		return False
	if snap.get("winPid") != prevFocus.get("winPid"):
		return False
	if prevFocus.get("id") != st.lastDeliveredFocusId:
		return False
	return (
		st.lastDeliveredFocusAt > 0 and time.monotonic() - st.lastDeliveredFocusAt <= _ACTIVATION_ECHO_MAX_AGE
	)


def _documentHostForFrame(state: BridgeSessionState, snap: dict[str, Any]) -> tuple[int, str] | None:
	"""The document window seen inside the frame *snap*, if there is one."""
	winPid = snap.get("winPid")
	if not isinstance(winPid, int) or isinstance(winPid, bool) or winPid <= 0:
		return None
	with _lock:
		hosts = [(hwnd, hostId) for hwnd, (hostId, pid) in state.documentHosts.items() if pid == winPid]
	return hosts[-1] if hosts else None


def _isDocumentSnapshot(snap: Any) -> bool:
	role = snap.get("role") if isinstance(snap, dict) else None
	return isinstance(role, str) and role.lower() == "document"


def _documentFocusTakenForPid(state: BridgeSessionState, winPid: int) -> bool:
	"""Whether a page of *winPid* has already been given the keyboard."""
	with _lock:
		return any(pid == winPid for pid in state.documentFocusTaken.values())


def _takeDocumentFocusLater(
	session: WineSession,
	state: BridgeSessionState,
	snap: dict[str, Any],
	respectCooldown: bool = True,
) -> None:
	"""Move the keyboard into a page whose host window holds it instead.

	Wine's HTML host (hh.exe, iexplore) reports one of its container windows as focused when a page
	opens and puts the keyboard into the page only on a click, so the page neither speaks nor takes
	typing. Focusing what that click would land on is what happens instead. A page that already had
	the keyboard keeps it: tabbing out of its last link reports a container again, and moving the
	keyboard back would interrupt speech.
	"""
	if not isinstance(snap, dict):
		return
	winPid = snap.get("winPid")
	if not isinstance(winPid, int) or isinstance(winPid, bool) or winPid <= 0:
		return
	if _isDocumentSnapshot(snap):
		hwnd = snap.get("hwnd")
		if isinstance(hwnd, int) and not isinstance(hwnd, bool) and hwnd:
			with _lock:
				state.documentFocusTaken[hwnd] = winPid
		return
	if snap.get("windowClassName") not in _HTML_CONTAINER_CLASSES:
		return
	location = snap.get("location")
	if not (
		isinstance(location, list)
		and len(location) == 4
		and all(isinstance(v, int) and not isinstance(v, bool) for v in location)
	):
		location = None
	with _lock:
		if respectCooldown and time.monotonic() - state.lastDocumentFocusAt < _DOCUMENT_FOCUS_COOLDOWN:
			return
		state.lastDocumentFocusAt = time.monotonic()
	frameId = snap.get("id")
	import core

	# The page may still be on its way when the container takes focus, so each attempt looks for it
	# again; an attempt after the page has focus finds it already taken and stops.
	for attempt, delay in enumerate(_DOCUMENT_FOCUS_DELAYS):
		core.callLater(
			delay,
			_takeDocumentFocusAttempt,
			session,
			state,
			frameId,
			winPid,
			attempt,
			location,
		)


def _takeDocumentFocusAttempt(
	session: WineSession,
	state: BridgeSessionState,
	frameId: str | None,
	winPid: int,
	attempt: int,
	location: list[int] | None,
) -> None:
	if isSessionClosed(session.sessionId):
		return
	if _documentFocusTakenForPid(state, winPid):
		# A page of this process already has the keyboard. Wine keeps reporting its container as
		# focused while it does, and moving the keyboard again would start a focus ping-pong.
		return
	with _lock:
		current = state.focusedSnapshot
	if isinstance(current, dict):
		if _isDocumentSnapshot(current):
			# The page already has the keyboard; there is nothing to hand over.
			return
		if current.get("winPid") != winPid or current.get("windowClassName") not in _HTML_CONTAINER_CLASSES:
			# Something the user works with has taken focus on its own; leave it where it is.
			return

	threading.Thread(
		target=_runDocumentFocus,
		args=(session, state, frameId, winPid, attempt, location),
		name=f"lindaWineDocumentFocus.{session.sessionId}",
		daemon=True,
	).start()


def _documentUnderPoint(
	session: WineSession,
	winPid: int,
	location: list[int] | None,
) -> dict[str, Any] | None:
	"""The page object at the centre of *location*, as a click there would find it."""
	if location is None:
		return None
	x = location[0] + location[2] // 2
	y = location[1] + location[3] // 2
	res = _probeSession(session.sessionId, "a11y.hitTest", {"x": x, "y": y})
	snap = res.get("snapshot") if isinstance(res, dict) else None
	if not isinstance(snap, dict) or snap.get("winPid") != winPid:
		return None
	return snap if _isDocumentSnapshot(snap) else None


def _runDocumentFocus(
	session: WineSession,
	state: BridgeSessionState,
	frameId: str | None,
	winPid: int,
	attempt: int,
	location: list[int] | None,
) -> None:
	with _lock:
		if state.documentFocusInFlight:
			return
		state.documentFocusInFlight = True
	try:
		_runDocumentFocusOnce(session, state, frameId, winPid, attempt, location)
	finally:
		with _lock:
			state.documentFocusInFlight = False


def _runDocumentFocusOnce(
	session: WineSession,
	state: BridgeSessionState,
	frameId: str | None,
	winPid: int,
	attempt: int,
	location: list[int] | None,
) -> None:
	docSnap = _documentUnderPoint(session, winPid, location)
	target: str | None
	fallbackHostHwnd: int | None = None
	if docSnap is not None:
		docHwnd = docSnap.get("hwnd")
		if not isinstance(docHwnd, int) or isinstance(docHwnd, bool) or not docHwnd:
			return
		with _lock:
			if docHwnd in state.documentFocusTaken:
				return
		target = f"w:{docHwnd:x}:0:0"
	else:
		if _documentFocusTakenForPid(state, winPid):
			# The page is not found by hit-testing, but this process already has a page with the
			# keyboard; focusing its host would move the keyboard and Wine would report the host as
			# focused again, ad infinitum.
			return
		# The page is not rendered yet; the window it is put into still takes the keyboard, and what
		# that moves focus to is asked for below. A host is used for this once: calling it again
		# moves the keyboard again, Wine reports the host as focused again, and the two chase each
		# other forever.
		host = _documentHostForFrame(state, {"winPid": winPid})
		if host is None:
			return
		fallbackHostHwnd, target = host
		with _lock:
			if fallbackHostHwnd in state.documentHostTaken:
				return
			state.documentHostTaken.add(fallbackHostHwnd)
	try:
		session.call("a11y.setFocus", params={"id": target}, timeout=_FOCUS_PROBE_RPC_TIMEOUT)
	except (TimeoutError, ConnectionError, protocol.WineRpcError, OSError) as e:
		log.debugWarning(f"Wine document focus {target} failed on session {session.sessionId}: {e}")
		if fallbackHostHwnd is not None and not isinstance(e, TimeoutError):
			# A timeout may have moved the keyboard even though the answer was lost, so the host
			# stays used. A hard failure did not move anything: let a later attempt try it again.
			with _lock:
				state.documentHostTaken.discard(fallbackHostHwnd)
		return
	# Wine usually sends a focus event for this move, but not always; what the move made focus is
	# asked for and announced from here either way.
	focusRes = _probeSession(session.sessionId, "a11y.getFocused", {})
	moved = focusRes.get("snapshot") if isinstance(focusRes, dict) else None
	if not isinstance(moved, dict) or not moved.get("id") or not _isDocumentSnapshot(moved):
		return
	movedHwnd = moved.get("hwnd")
	with _lock:
		if isinstance(movedHwnd, int) and not isinstance(movedHwnd, bool) and movedHwnd:
			state.documentFocusTaken[movedHwnd] = winPid
		current = state.focusedSnapshot
	if isinstance(current, dict) and current.get("id") == moved.get("id"):
		return
	log.info(f"WineDebug: took document focus {target} for frame {frameId} (attempt {attempt})")
	import wx

	wx.CallAfter(_onFocusEvent, session, "a11y.focus", {"snapshot": moved})


def _onFocusEvent(session: WineSession, method: str, params: dict[str, Any]) -> None:
	global _lastActiveSessionId
	_resetBatchCache()
	state = _ensureSession(session)
	snap = _registerSnapshot(session.sessionId, params.get("snapshot"))
	if snap is None:
		return
	with _lock:
		st = _sessions.get(session.sessionId)
		prevFocus = st.focusedSnapshot if st is not None else None
		activationEcho = st is not None and _isActivationEcho(st, snap, prevFocus)
		if st is not None and not activationEcho:
			st.focusedSnapshot = snap
		_lastActiveSessionId = session.sessionId
		isInitialAttach = not state.initialFocusDelivered
	from . import arbitrator, controller

	if snap.get("windowClassName") == "#32769":
		return
	if activationEcho:
		log.info(
			f"WineDebug: focus id={snap.get('id')} class={snap.get('windowClassName')} "
			f"activationEcho=True ignored",
		)
		return
	arbitrator.onWineFocus(session.sessionId, snap)
	accepted = arbitrator.shouldAcceptWineFocus(session.sessionId, snap)
	log.info(
		f"WineDebug: focus id={snap.get('id')} class={snap.get('windowClassName')} "
		f"wineForeground={arbitrator.isWineForeground()} accepted={accepted}"
	)
	if not accepted:
		# Keep the snapshot: it may have reached us before the window manager activated the window,
		# and Wine does not repeat it once the window is foreground. Retry until the gate opens.
		with _lock:
			state.pendingFocusSnapshot = snap
			state.pendingFocusAt = time.monotonic()
			pendingAt = state.pendingFocusAt
		_schedulePendingFocusReplay(session, state, pendingAt)
		return
	_takeDocumentFocusLater(session, state, snap)
	# A real event has just announced the focus the probe was looking for: stop asking.
	with _lock:
		state.focusProbeActive = False

	def queueFocus() -> None:
		if isSessionClosed(session.sessionId):
			return
		with _lock:
			state.initialFocusDelivered = True
			if state.pendingFocusSnapshot is snap:
				state.pendingFocusSnapshot = None
			state.lastDeliveredFocusAt = time.monotonic()
			state.lastDeliveredFocusId = snap.get("id")
		import api
		import eventHandler
		from NVDAObjects.Wine import WineObject

		if arbitrator.recentlyClosedOwnGui():
			focus = api.getFocusObject()
			ti = getattr(focus, "treeInterceptor", None)
			if (
				isinstance(focus, WineObject)
				and focus.sessionId == session.sessionId
				and focus.objectId == snap["id"]
				and ti is not None
				and not getattr(ti, "passThrough", True)
			):
				return

		obj = _makeWineObject(session.sessionId, snap["id"], snap)
		if obj is not None:
			eventHandler.queueEvent("gainFocus", obj)

	if isInitialAttach and controller.runAfterSyncSsml(queueFocus):
		return
	queueFocus()


def _onForegroundWindowEvent(session: WineSession, method: str, params: dict[str, Any]) -> None:
	global _lastActiveSessionId
	_resetBatchCache()
	state = _ensureSession(session)
	hwnd = params.get("hwnd", 0)
	active = bool(params.get("active", False))
	winPid = params.get("winPid", 0)
	linuxPid = params.get("linuxPid")
	exeName = params.get("exeName", "")
	arch = params.get("arch", "")
	if isinstance(winPid, int) and winPid > 0:
		registerWineProcess(
			session.sessionId,
			winPid,
			linuxPid if isinstance(linuxPid, int) else None,
			exeName if isinstance(exeName, str) else "",
			arch if isinstance(arch, str) else "",
		)
	snap = _registerSnapshot(session.sessionId, params.get("snapshot"))
	with _lock:
		wasActive = state.foregroundActive
		prevHwnd = state.foregroundHwnd
		state.foregroundActive = active
		if isinstance(hwnd, int):
			state.foregroundHwnd = hwnd
		if isinstance(winPid, int):
			state.foregroundWinPid = winPid
		state.foregroundSnapshot = snap if active else None
		if active:
			_lastActiveSessionId = session.sessionId

	from . import arbitrator, controller

	arbitrator.onWineForegroundWindow(session.sessionId, params)
	log.info(
		f"WineDebug: foreground hwnd={hwnd} active={active} "
		f"snapshot={snap.get('id') if isinstance(snap, dict) else None} "
		f"wineForeground={arbitrator.isWineForeground()}"
	)
	if active and snap is not None and arbitrator.isWineForeground():
		if wasActive and isinstance(hwnd, int) and prevHwnd == hwnd:
			try:
				import api
				from NVDAObjects.Wine import WineObject

				curFg = api.getForegroundObject()
				if (
					isinstance(curFg, WineObject)
					and curFg.sessionId == session.sessionId
					and curFg.windowHandle == hwnd
				):
					return
			except Exception:  # noqa: BLE001, S110
				pass

		def queueForeground() -> None:
			if isSessionClosed(session.sessionId):
				return
			import eventHandler

			obj = _makeWineObject(session.sessionId, snap["id"], snap)
			if obj is not None:
				eventHandler.queueEvent("foreground", obj)

		with _lock:
			isInitialAttach = not state.initialFocusDelivered
		if isInitialAttach and controller.runAfterSyncSsml(queueForeground):
			_scheduleDroppedFocusReplay(session, state, params, afterSync=True)
			return
		queueForeground()
		_scheduleDroppedFocusReplay(session, state, params, afterSync=False)


def isForegroundProcessOrWindow(sessionId: int, snap: dict[str, Any] | None) -> bool:
	"""Return whether *snap* belongs to the currently active Wine foreground window/process."""
	with _lock:
		if _lastActiveSessionId is not None and sessionId != _lastActiveSessionId:
			return False
		state = _sessions.get(sessionId)
		if state is None:
			return True
		fgWinPid = state.foregroundWinPid
		fgHwnd = state.foregroundHwnd
	if not isinstance(snap, dict):
		return True
	snapWinPid = snap.get("winPid")
	if isinstance(snapWinPid, int) and not isinstance(snapWinPid, bool) and snapWinPid > 0 and fgWinPid > 0:
		return snapWinPid == fgWinPid
	snapHwnd = snap.get("hwnd")
	if isinstance(snapHwnd, int) and not isinstance(snapHwnd, bool) and snapHwnd > 0 and fgHwnd > 0:
		return snapHwnd == fgHwnd
	return True


def _onA11yEvent(session: WineSession, method: str, params: dict[str, Any]) -> None:
	global _batchTs, _batchArbVersion, _batchFgAccepted
	state = _ensureSession(session)
	kind = params.get("kind")
	if not isinstance(kind, str):
		return
	if kind == "bridgeReady":
		linuxPid = params.get("linuxPid")
		winPid = params.get("bridgeWinPid", session.winePid)
		if isinstance(linuxPid, int) and not isinstance(linuxPid, bool) and linuxPid > 0:
			registerWineLinuxPid(linuxPid, sessionId=session.sessionId)
			with _lock:
				if session.sessionId in _sessions:
					_sessions[session.sessionId].bridgeLinuxPid = linuxPid
			if isinstance(winPid, int) and not isinstance(winPid, bool) and winPid > 0:
				registerWineProcess(session.sessionId, winPid, linuxPid, session.exeName, session.arch)
		return

	if kind == "windowDestroy":
		_resetBatchCache()
		hwnd = params.get("hwnd")
		if isinstance(hwnd, int) and hwnd:
			with _lock:
				for k, v in list(_snapshots.items()):
					if k[0] == session.sessionId and v.get("hwnd") == hwnd:
						_snapshots.pop(k, None)
				st = _sessions.get(session.sessionId)
				if st is not None:
					st.documentHosts.pop(hwnd, None)
					st.documentFocusTaken.pop(hwnd, None)
					st.documentHostTaken.discard(hwnd)
					if st.focusedSnapshot and st.focusedSnapshot.get("hwnd") == hwnd:
						st.focusedSnapshot = None
					if st.foregroundSnapshot and st.foregroundSnapshot.get("hwnd") == hwnd:
						st.foregroundSnapshot = None
			from . import arbitrator

			arbitrator.onWineWindowDestroyed(session.sessionId, hwnd)
		return

	snap = _registerSnapshot(session.sessionId, params.get("snapshot"))
	objId = params.get("id") or (snap.get("id") if snap else None)
	if not isinstance(objId, str) or not objId:
		return
	if kind == "show" and isinstance(snap, dict):
		if snap.get("windowClassName") == _DOCUMENT_HOST_CLASS:
			hostHwnd = snap.get("hwnd")
			winPid = snap.get("winPid")
			if isinstance(hostHwnd, int) and hostHwnd and isinstance(winPid, int) and winPid > 0:
				with _lock:
					state.documentHosts[hostHwnd] = (objId, winPid)
					focused = state.focusedSnapshot
				# The frame may already hold focus while the document window only appears now; take it
				# without waiting for another focus event, which Wine never sends for this window.
				from . import arbitrator

				if (
					isinstance(focused, dict)
					and focused.get("winPid") == winPid
					and (
						_isDocumentSnapshot(focused)
						or focused.get("windowClassName") in _HTML_CONTAINER_CLASSES
					)
					and arbitrator.isWineForeground()
				):
					_takeDocumentFocusLater(session, state, focused, respectCooldown=False)
		if snap.get("isTopLevel"):
			# A window opened without an event that says it is foreground: ask the bridge what it sees
			# rather than wait for a click to make Wine report the window it already has.
			_startFocusProbeChain(session)

	if snap is not None:
		live = _findLiveObject(session.sessionId, objId)
		if live is not None:
			live._applySnapshot(snap)
	else:
		snap = getCachedSnapshot(session.sessionId, objId)

	from . import arbitrator

	if kind in ("alert", "liveRegion"):
		if not arbitrator.shouldAcceptWineEvent(session.sessionId, kind, snap):
			return
	else:
		now = time.monotonic()
		arbVer = arbitrator.stateVersion()
		if now - _batchTs > _BATCH_CACHE_SECONDS or arbVer != _batchArbVersion:
			_batchCoalescedKeys.clear()
			_batchFgAccepted = None
			_batchTs = now
			_batchArbVersion = arbVer
		if _batchFgAccepted is None:
			_batchFgAccepted = arbitrator.shouldAcceptWineEvent(session.sessionId, kind, snap)
		if not _batchFgAccepted:
			return

	nvdaEvent = _EVENT_NAME_MAP.get(kind)
	if nvdaEvent is None:
		return

	if kind in _COALESCIBLE_EVENTS:
		ckey = (session.sessionId, objId, kind)
		if ckey in _batchCoalescedKeys:
			return

	import eventHandler

	obj = _getOrUpdateLiveObject(session.sessionId, objId, snap) if snap is not None else None
	if obj is not None:
		if kind in _COALESCIBLE_EVENTS:
			_batchCoalescedKeys.add((session.sessionId, objId, kind))
			if eventHandler.isPendingEvents(nvdaEvent, obj):
				return
		eventHandler.queueEvent(nvdaEvent, obj)


def _onVbufAllocShmRequest(
	session: WineSession,
	method: str,
	params: dict[str, Any],
	respond: wineServer.RespondCallback,
) -> None:
	del method
	minBytes = int(params.get("minBytes") or 0)
	if minBytes <= 0:
		respond(False, None, 400, "minBytes must be > 0")
		return
	docHandle = int(params.get("docHandle") or 0)
	shmPath = wineServer.getServer().createShmFile(minBytes, tag=f"vbuf-{session.sessionId}-{docHandle}")
	if not shmPath:
		respond(False, None, 500, "Failed to create SHM file")
		return
	respond(True, {"shmPath": shmPath, "shmBytes": minBytes}, 0, "")


def _onVbufUpdateEvent(session: WineSession, method: str, params: dict[str, Any]) -> None:
	del method
	from . import vbuf

	vbuf.handleVbufUpdate(session.sessionId, params)


def _onVbufDestroyEvent(session: WineSession, method: str, params: dict[str, Any]) -> None:
	del method
	from . import vbuf

	vbuf.handleVbufDestroy(session.sessionId, params)


def initialize() -> None:
	global _initialized
	with _lock:
		if _initialized:
			return
		_initialized = True
	wineServer.registerRequestHandler("vbuf.allocShm", _onVbufAllocShmRequest)
	wineServer.registerSessionListener(_onSessionConnected)
	wineServer.registerEventListener("a11y.focus", _onFocusEvent)
	wineServer.registerEventListener("a11y.foregroundWindow", _onForegroundWindowEvent)
	wineServer.registerEventListener("a11y.event", _onA11yEvent)
	wineServer.registerEventListener("vbuf.update", _onVbufUpdateEvent)
	wineServer.registerEventListener("vbuf.destroy", _onVbufDestroyEvent)


def terminate() -> None:
	global _initialized, _lastActiveSessionId
	wineServer.unregisterRequestHandler("vbuf.allocShm")
	wineServer.unregisterSessionListener(_onSessionConnected)
	wineServer.unregisterEventListener("a11y.focus", _onFocusEvent)
	wineServer.unregisterEventListener("a11y.foregroundWindow", _onForegroundWindowEvent)
	wineServer.unregisterEventListener("a11y.event", _onA11yEvent)
	wineServer.unregisterEventListener("vbuf.update", _onVbufUpdateEvent)
	wineServer.unregisterEventListener("vbuf.destroy", _onVbufDestroyEvent)
	from . import vbuf

	vbuf.terminateAll()
	with _lock:
		_initialized = False
		_sessions.clear()
		_snapshots.clear()
		_liveObjects.clear()
		_procByProcessId.clear()
		_procByKey.clear()
		_procByLinuxPid.clear()
		_knownWineLinuxPids.clear()
		_sessionLinuxPids.clear()
		_pidStartTimes.clear()
		_lastActiveSessionId = None
	_resetBatchCache()


def pumpAll() -> None:
	if not _initialized:
		return
	_resetBatchCache()
	_pruneClosedSessions()
