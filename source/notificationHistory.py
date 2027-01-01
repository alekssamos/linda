# A part of Linda.
# This file may be used under the terms of the GNU General Public License,
# version 2 or later, as modified by the NVDA license.

"""Desktop notification history."""

import time
from collections import deque
from dataclasses import dataclass
from threading import Event, Lock, RLock, Thread
from typing import TYPE_CHECKING

if TYPE_CHECKING:
	from linuxPlatform.plasmaNotifications import NativeNotification
	from NVDAObjects import NVDAObject


MAX_NOTIFICATIONS = 100


@dataclass(eq=False)
class NotificationEntry:
	text: str
	timestamp: float
	source: "NVDAObject | NativeNotification | None" = None
	sourceKey: tuple[str, str] | None = None


_history: deque[NotificationEntry] = deque(
	maxlen=MAX_NOTIFICATIONS,
)
_current: NotificationEntry | None = None
_historyLock = RLock()
_nativeActionLock = Lock()


def isLocked() -> bool:
	from linuxPlatform import sessionLock
	from winAPI.sessionTracking import isLockScreenModeActive

	return sessionLock.isLocked() or isLockScreenModeActive()


def addNotification(
	text: str,
	source: "NVDAObject | NativeNotification | None" = None,
	*,
	popupKey: tuple[str, str] | None = None,
) -> None:
	"""Retain a desktop notification for later review."""
	if isLocked() or not text.strip():
		return
	# A shell can reuse an accessible and all its buttons for the next notification.
	# Native Plasma records have their own lifetime, independent of the popup.
	sourceKey = getattr(getattr(source, "node", None), "key", None)
	popupKey = popupKey or sourceKey
	with _historyLock:
		if popupKey is not None:
			for previous in _history:
				if previous.sourceKey == popupKey:
					previous.source = None
		_history.append(
			NotificationEntry(
				text=text,
				timestamp=time.time(),
				source=source,
				sourceKey=sourceKey,
			),
		)


def getNotifications() -> list[NotificationEntry]:
	"""Return notifications in newest-first order."""
	with _historyLock:
		return [] if isLocked() else list(reversed(_history))


def clear() -> None:
	"""Clear the notification history."""
	global _current
	with _historyLock:
		_history.clear()
		_current = None


def _containsEntry(entry: NotificationEntry) -> bool:
	with _historyLock:
		return entry in _history


def formatAge(entry: NotificationEntry) -> str:
	"""Return the elapsed time since a notification arrived."""

	seconds = max(0, int(time.time() - entry.timestamp))

	if seconds < 60:
		return (
			ngettext(
				"%d second ago",
				"%d seconds ago",
				seconds,
			)
			% seconds
		)

	minutes = seconds // 60
	if minutes < 60:
		return (
			ngettext(
				"%d minute ago",
				"%d minutes ago",
				minutes,
			)
			% minutes
		)

	hours = minutes // 60
	if hours < 24:
		return (
			ngettext(
				"%d hour ago",
				"%d hours ago",
				hours,
			)
			% hours
		)

	days = hours // 24
	return (
		ngettext(
			"%d day ago",
			"%d days ago",
			days,
		)
		% days
	)


def _present(entry: NotificationEntry) -> None:
	import ui

	ui.message(
		f"{entry.text}, {formatAge(entry)}",
	)


def presentLatest() -> None:
	"""Present the most recent notification."""
	global _current
	import ui

	if isLocked() or not _history:
		ui.message(_("No notifications"))
		return

	_current = _history[-1]
	_present(_current)


def presentPrevious() -> None:
	"""Review an older notification."""
	_move(-1)


def presentNext() -> None:
	"""Review a newer notification."""
	_move(1)


def _move(step: int) -> None:
	global _current
	import ui

	entries = [] if isLocked() else list(_history)

	if not entries:
		ui.message(_("No notifications"))
		return

	if _current not in entries:
		presentLatest()
		return

	index = entries.index(_current) + step

	if index < 0:
		ui.message(_("Oldest notification"))
		return

	if index >= len(entries):
		ui.message(_("Newest notification"))
		return

	_current = entries[index]
	_present(_current)


@dataclass(frozen=True, eq=False)
class NotificationAction:
	"""An action as presented to the user for a particular notification."""

	entry: NotificationEntry
	target: "NVDAObject | NativeNotification"
	index: int | str | None
	label: str
	actionName: str | None = None
	nodeKey: tuple[str, str] | None = None


def getActions(entry: NotificationEntry) -> list[NotificationAction]:
	"""Discover actions still available on a notification."""
	from logHandler import log

	if isLocked() or not _containsEntry(entry):
		return []

	customActions = getattr(entry.source, "getNotificationActions", None)
	if callable(customActions):
		actions = []
		try:
			for obj, index, label in customActions():
				if isinstance(index, int):
					# Plasma can return fresh AT-SPI object wrappers.
					name = obj.getActionName(index)
					if not name or (obj.name or name) != label:
						continue

					actions.append(NotificationAction(entry, obj, index, label, name, obj.node.key))
				else:
					actions.append(NotificationAction(entry, obj, index, label))
		except Exception:  # noqa: BLE001
			log.debugWarning(
				"Unable to inspect custom notification actions",
				exc_info=True,
			)
			return []

		return actions

	actions = []
	stack = [entry.source] if entry.source is not None else []
	visited = set()

	while stack and len(visited) < 64:
		obj = stack.pop()
		if obj is None:
			continue
		try:
			key = obj.node.key
			if key in visited:
				continue
			visited.add(key)

			for index in range(obj.actionCount):
				name = obj.getActionName(index)
				label = obj.name or name
				if not name:
					continue
				if any(word in (name + " " + label).lower() for word in ("dismiss", "close", "cancel")):
					continue
				actions.append(NotificationAction(entry, obj, index, label, name, key))

			stack.extend(reversed(obj.children))
		except Exception:  # noqa: BLE001
			log.debugWarning(
				"Unable to inspect notification action",
				exc_info=True,
			)

	return actions


def _matchingAction(action: NotificationAction) -> NotificationAction | None:
	matches = [
		current
		for current in getActions(action.entry)
		if current.index == action.index
		and current.label == action.label
		and current.actionName == action.actionName
		and current.nodeKey == action.nodeKey
		and (action.nodeKey is not None or current.target is action.target)
	]
	return matches[0] if len(matches) == 1 else None


def activateAction(
	action: NotificationAction,
	*,
	cancelled: Event | None = None,
) -> bool:
	"""Invoke only the action that the user originally selected."""
	from linuxPlatform.plasmaNotifications import NativeNotification
	from logHandler import log

	def isCancelled():
		return cancelled is not None and cancelled.is_set()

	def stillAvailable():
		return (
			not isCancelled()
			and not isLocked()
			and _containsEntry(action.entry)
			and _matchingAction(action) is not None
		)

	if isCancelled() or isLocked() or not _containsEntry(action.entry):
		return False

	try:
		current = _matchingAction(action)
		if current is None:
			return False

		if current.nodeKey is not None:
			if current.target.node.key != current.nodeKey:
				return False

			name = current.target.getActionName(current.index)
			label = current.target.name or name

			if name != current.actionName or label != current.label:
				return False

			# The popup can change before we receive its next alert. Read the
			# contents again after checking the button, even within one event cycle.
			source = action.entry.source
			if source is None or source.node.key != action.entry.sourceKey:
				return False
			if invalidate := getattr(source, "invalidateCache", None):
				invalidate()
			if source.notificationText != action.entry.text or source is not action.entry.source:
				return False

		if isCancelled() or isLocked() or not _containsEntry(action.entry):
			return False

		if isinstance(current.target, NativeNotification):
			current.target.doAction(current.index, validate=stillAvailable)
		else:
			current.target.doAction(current.index)

		return True

	except Exception:  # noqa: BLE001
		log.debugWarning(
			"Notification action failed",
			exc_info=True,
		)
		return False


def activateActionAsync(action, complete, schedule, *, cancelled=None):
	"""Dispatch native actions without blocking Linda's main thread.

	AT-SPI actions remain on the calling thread. Native action
	completion is posted through the supplied main-thread scheduler.
	"""
	from linuxPlatform.plasmaNotifications import NativeNotification
	from logHandler import log

	if not isinstance(action.target, NativeNotification):
		complete(activateAction(action, cancelled=cancelled))
		return None

	if not _nativeActionLock.acquire(blocking=False):
		complete(False)
		return None

	def run():
		result = False

		try:
			result = activateAction(action, cancelled=cancelled)
		except Exception:  # noqa: BLE001
			log.debugWarning(
				"Native notification action failed",
				exc_info=True,
			)
		finally:
			_nativeActionLock.release()

		schedule(complete, result)

	worker = Thread(
		target=run,
		name="lindaNotificationAction",
		daemon=True,
	)

	try:
		worker.start()
	except RuntimeError:
		_nativeActionLock.release()
		complete(False)
		return None

	return worker
