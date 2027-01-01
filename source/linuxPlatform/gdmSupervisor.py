"""Keep a secure reader running while this GDM session is active."""

import fcntl
import os
import signal
import stat
import sys
from pathlib import Path
from time import monotonic

from gi.repository import Gio, GLib

from . import gdmAutostart
from .quitSignals import _signalAdd

_LOGIN = "org.freedesktop.login1"
_MANAGER = "/org/freedesktop/login1"
_SESSION = f"{_LOGIN}.Session"
_RETRY_MS = 2000
_MAX_RETRY_MS = 30000
_STABLE_SECONDS = 60


def runtimeDirectory() -> Path:
	value = os.environ.get("XDG_RUNTIME_DIR")
	if not value or not os.path.isabs(value):
		raise OSError("the greeter has no absolute XDG_RUNTIME_DIR")
	path = Path(value)
	info = path.stat()
	if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
		raise OSError("the greeter has no private runtime directory")
	return path


def _findSession() -> Gio.DBusProxy | None:
	bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)
	(sessions,) = bus.call_sync(
		_LOGIN,
		_MANAGER,
		f"{_LOGIN}.Manager",
		"ListSessions",
		None,
		None,
		Gio.DBusCallFlags.NONE,
		3000,
		None,
	).unpack()
	sessionId = os.environ.get("XDG_SESSION_ID")
	seat = os.environ.get("XDG_SEAT")
	matches = []
	for sid, uid, _name, sessionSeat, path in sessions:
		if uid != os.getuid() or not sessionSeat or (sessionId and sid != sessionId):
			continue
		if seat and sessionSeat != seat:
			continue
		proxy = Gio.DBusProxy.new_sync(
			bus,
			Gio.DBusProxyFlags.DO_NOT_AUTO_START | Gio.DBusProxyFlags.GET_INVALIDATED_PROPERTIES,
			None,
			_LOGIN,
			path,
			_SESSION,
		)
		if _property(proxy, "Class") == "greeter" and _property(proxy, "Type") == "wayland":
			matches.append(proxy)
	if len(matches) > 1:
		matches = [proxy for proxy in matches if _property(proxy, "Active") is True]
	return matches[0] if len(matches) == 1 else None


def _property(proxy, name):
	value = proxy.get_cached_property(name)
	return value.unpack() if value is not None else None


class Supervisor:
	def __init__(self, session, command):
		self.session = session
		self.command = command
		self.loop = GLib.MainLoop()
		self.reader = None
		self.retry = 0
		self.retryDelay = _RETRY_MS
		self.startedAt: float | None = None
		self.stopping = False

	def update(self, *_args):
		active = self.session.get_name_owner() and _property(self.session, "Active") is True
		if not self.stopping and active and gdmAutostart.isEnabled():
			if self.reader is None and not self.retry:
				self.startedAt = monotonic()
				try:
					self.reader = Gio.Subprocess.new(self.command, Gio.SubprocessFlags.NONE)
				except GLib.Error as error:
					print(f"Linda GDM: could not start the reader: {error.message}", file=sys.stderr)
					self._scheduleRetry()
				else:
					self.reader.wait_async(None, self._readerExited)
			return
		# Switching back to the greeter must not have to wait out a previous crash's delay.
		if self.retry:
			GLib.source_remove(self.retry)
			self.retry = 0
		self.retryDelay = _RETRY_MS
		if self.reader is not None and self.startedAt is not None:
			self.startedAt = None
			self.reader.send_signal(signal.SIGTERM)
			GLib.timeout_add_seconds(3, self._kill, self.reader)

	def _kill(self, reader):
		if self.reader is reader:
			reader.force_exit()
		return GLib.SOURCE_REMOVE

	def _readerExited(self, reader, result):
		reader.wait_finish(result)
		self.reader = None
		if self.stopping:
			self.loop.quit()
		elif self.startedAt is None:
			# We stopped it deliberately. The greeter might have regained the seat while it exited.
			self.update()
		else:
			self._scheduleRetry()

	def _scheduleRetry(self):
		"""Retry a single crash promptly, but slow down if the reader repeatedly fails at startup."""
		if self.startedAt is not None and monotonic() - self.startedAt >= _STABLE_SECONDS:
			self.retryDelay = _RETRY_MS
		self.retry = GLib.timeout_add(self.retryDelay, self._retry)
		self.retryDelay = min(self.retryDelay * 2, _MAX_RETRY_MS)

	def _retry(self):
		self.retry = 0
		self.update()
		return GLib.SOURCE_REMOVE

	def stop(self, *_args):
		self.stopping = True
		if self.reader is None:
			self.loop.quit()
		else:
			self.update()
		return GLib.SOURCE_REMOVE

	def run(self):
		self.session.connect("g-properties-changed", self.update)
		self.session.connect("notify::g-name-owner", self.stop)
		for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
			_signalAdd(GLib.PRIORITY_HIGH, number, self.stop, number)
		startupId = os.environ.pop("DESKTOP_AUTOSTART_ID", "")
		if startupId:
			self._register(startupId)
		self.update()
		if not self.stopping:
			self.loop.run()

	def _register(self, startupId):
		# Register the supervisor so a legacy GNOME session can restart it if it crashes.
		bus = Gio.bus_get_sync(Gio.BusType.SESSION)
		bus.connect("closed", self.stop)
		name = "org.gnome.SessionManager"
		iface = f"{name}.ClientPrivate"
		try:
			(path,) = bus.call_sync(
				name,
				"/org/gnome/SessionManager",
				name,
				"RegisterClient",
				GLib.Variant("(ss)", ("linda-gdm.desktop", startupId)),
				None,
				Gio.DBusCallFlags.NO_AUTO_START,
				3000,
				None,
			).unpack()
		except GLib.Error as error:
			print(f"Linda GDM: GNOME session registration failed: {error.message}", file=sys.stderr)
			return

		def onSignal(connection, sender, objectPath, interface, member, parameters):
			if member in ("QueryEndSession", "EndSession"):
				bus.call(
					name,
					path,
					iface,
					"EndSessionResponse",
					GLib.Variant("(bs)", (True, "")),
					None,
					Gio.DBusCallFlags.NO_AUTO_START,
					2000,
					None,
					None,
				)
			elif member == "Stop":
				self.stop()

		bus.signal_subscribe(name, iface, None, path, None, Gio.DBusSignalFlags.NONE, onSignal)


def main():
	try:
		runtime = runtimeDirectory()
		session = _findSession()
		if session is None:
			return
		name = session.get_object_path().rsplit("/", 1)[-1]
		with (runtime / f"linda-gdm-{name}.lock").open("a") as lock:
			try:
				fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
			except BlockingIOError:
				return
			os.environ["XDG_SESSION_CLASS"] = "greeter"
			command = [
				"/usr/bin/python3",
				"-ISB",
				"/usr/lib/linda-gdm/launch.py",
				"--reader",
				str(os.getpid()),
			]
			Supervisor(session, command).run()
	except (OSError, GLib.Error) as error:
		sys.exit(f"Linda GDM: {error}")
