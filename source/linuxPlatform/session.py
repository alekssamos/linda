"""Facts about the login session NVDA runs in, and what NVDA asks of it."""

import functools
import os

from logHandler import log


@functools.cache
def isGreeter() -> bool:
	"""Whether this is a display manager's login screen, where nobody has signed in yet.

	pam_systemd sets XDG_SESSION_CLASS for each session it registers; logind's Session.Class property
	would be the authoritative answer, at the cost of a D-Bus call. A session's class never changes.
	"""
	return os.environ.get("XDG_SESSION_CLASS") == "greeter"


@functools.cache
def isGdmGreeter() -> bool:
	"""The dedicated Linda instance started by the GNOME login session target."""
	return isGreeter() and os.environ.get("LINDA_GDM_GREETER") == "1"


def isRestrictedGreeter() -> bool:
	"""Dedicated readers use a private profile and leave input to the login screen."""
	return isGdmGreeter() or (isGreeter() and os.environ.get("LINDA_SESSION_GREETER") == "1")


def _systemdKeyValues(path: str) -> dict[str, str]:
	with open(path, encoding="utf-8") as handle:
		values: dict[str, str] = {}
		for rawLine in handle:
			line = rawLine.strip()
			if not line or line.startswith("#"):
				continue
			key, sep, value = line.partition("=")
			if sep:
				values[key.strip()] = value.strip()
		return values


def greeterActiveForOtherUser(
	uid: int | None = None,
	seatsDir: str = "/run/systemd/seats",
	sessionsDir: str = "/run/systemd/sessions",
) -> bool:
	"""Whether another user's display manager greeter session is currently active on seat0.

	Used when Linda is started outside a greeter session (for example by a systemd unit pointed at
	the display before login): connecting to the greeter's AT-SPI bus is refused for another user, so
	detecting this lets Linda exit cleanly instead of entering a restart loop.
	"""
	if isGreeter() or os.environ.get("AT_SPI_BUS_ADDRESS"):
		return False
	try:
		sessionId = _systemdKeyValues(os.path.join(seatsDir, "seat0")).get("ACTIVE", "")
		if not sessionId or "/" in sessionId:
			return False
		ownSession = os.environ.get("XDG_SESSION_ID")
		if ownSession and ownSession != sessionId and os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
			return False
		props = _systemdKeyValues(os.path.join(sessionsDir, sessionId))
		if props.get("CLASS") != "greeter":
			return False
		greeterUid = int(props["UID"])
	except (OSError, KeyError, ValueError):
		return False
	currentUid = os.getuid() if uid is None else uid
	return greeterUid != currentUid


def isBelowLockScreen(obj: object) -> bool:
	"""Whether obj lies below the screen locker, so that NVDA must not present it while the session is
	locked. utils.security asks this only while winAPI.sessionTracking reports the session locked.

	The desktop and the screen locker's own processes, as linuxPlatform.sessionLock knows them, are
	above it. Everything else is below, including any object whose process cannot be told.
	"""
	import api

	desktop = api.getDesktopObject()
	if obj is desktop:
		return False
	# While the session is locked every new object gets an overlay class, so a desktop object made
	# since is of another class than the one NVDA holds and never compares equal to it.
	if desktop is not None and obj.APIClass is desktop.APIClass and obj._isEqual(desktop):
		return False
	from linuxPlatform import sessionLock

	try:
		processID = obj.processID
	except Exception:  # noqa: BLE001
		# Whatever the failure, the object is withheld rather than read out over the lock.
		log.debugWarning("Cannot tell the process of an object while the session is locked", exc_info=True)
		return True
	return not (isinstance(processID, int) and sessionLock.isLockerProcess(processID))


def isProcessWithheld(processID: int) -> bool:
	"""Whether what a process says of itself, such as an announcement or a live region's change, must
	not be spoken now: the session is locked and the process is not the screen locker's."""
	from winAPI.sessionTracking import isLockScreenModeActive

	if not isLockScreenModeActive():
		return False
	from linuxPlatform import sessionLock

	return not (processID and sessionLock.isLockerProcess(processID))


@functools.cache
def _warnIdleNotPrevented() -> None:
	log.warning(
		"NVDA cannot keep this Linux session from going idle,"
		" so the screen may blank or lock during say all.",
	)


@functools.cache
def _warnBrailleKeysNotActivity() -> None:
	log.warning(
		"NVDA cannot count a braille display's keys as activity, so this Linux session may go idle"
		" and the screen blank or lock while only a braille display is used.",
	)


def preventIdle(persistent: bool) -> None:
	"""Keep the session from going idle, as NVDA does on Windows for say all and braille keys.

	A persistent request, say all's, holds an idle inhibitor through linuxPlatform.idleInhibitor until
	allowIdle ends it. One that is not, a braille key's, would count as the user's activity on Windows;
	nothing on the session bus does that for every desktop, so it is warned of once and never stops
	the key that asked.
	"""
	if persistent:
		from linuxPlatform import idleInhibitor

		idleInhibitor.hold()
	else:
		_warnBrailleKeysNotActivity()


def allowIdle() -> None:
	"""End a persistent request preventIdle counted."""
	from linuxPlatform import idleInhibitor

	idleInhibitor.release()
