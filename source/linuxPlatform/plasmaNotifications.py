# A part of Linda.
# This file may be used under the terms of the GNU General Public License,
# version 2 or later, as modified by the NVDA license.

"""Native KDE Plasma notification history and actions."""

import os
import re
import shlex
import subprocess
import threading
import time
from html.parser import HTMLParser

from logHandler import log

SERVICE = "org.freedesktop.Notifications"
PATH = "/org/freedesktop/Notifications"
MANAGER = "org.kde.NotificationManager"
DBUS = "org.freedesktop.DBus"
DBUS_PATH = "/org/freedesktop/DBus"

XML = """
<node>
  <interface name="org.kde.NotificationWatcher">
    <method name="Notify">
      <arg type="u" direction="in"/>
      <arg type="s" direction="in"/>
      <arg type="u" direction="in"/>
      <arg type="s" direction="in"/>
      <arg type="s" direction="in"/>
      <arg type="s" direction="in"/>
      <arg type="as" direction="in"/>
      <arg type="a{sv}" direction="in"/>
      <arg type="i" direction="in"/>
    </method>
    <method name="CloseNotification">
      <arg type="u" direction="in"/>
    </method>
  </interface>
</node>
"""

_service = None


def _locked():
	from winAPI.sessionTracking import isLockScreenModeActive

	from linuxPlatform import sessionLock

	return sessionLock.isLocked() or isLockScreenModeActive()


class _PlainText(HTMLParser):
	def __init__(self):
		super().__init__(convert_charrefs=True)
		self.parts = []

	def handle_data(self, data):
		self.parts.append(data)

	def handle_starttag(self, tag, attrs):
		if tag in ("br", "p", "li"):
			self.parts.append(" ")


def plainText(text):
	parser = _PlainText()
	parser.feed(text)
	parser.close()
	return " ".join("".join(parser.parts).split())


def _metadata(value):
	if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@+-]{0,254}", value):
		return value
	return ""


class NativeNotification:
	def __init__(self, service, owner, nid, actions, hints):
		self.service = service
		self.owner = owner
		self.nid = nid
		self.actions = dict(zip(actions[::2], actions[1::2]))
		self.desktopEntry = _metadata(hints.get("desktop-entry"))
		self.notifyRc = _metadata(hints.get("x-kde-appname"))
		self.eventId = _metadata(hints.get("x-kde-eventId"))
		self.closed = False
		self.matched = False
		self.received = time.monotonic()
		self.title = ""
		self.description = ""

	def isAvailable(self):
		with self.service.recordsLock:
			return (
				not self.closed
				and self.service is _service
				and self.service.active
				and self.owner == self.service.owner
				and self.service.records.get(self.nid) is self
				and not _locked()
			)

	def getNotificationActions(self):
		if _locked():
			return []

		result = []

		if self.isAvailable():
			for key, label in self.actions.items():
				if key == "settings":
					label = _("Configure")
				elif key == "default" and not label:
					label = _("Open")
				if label:
					result.append((self, key, label))

		if (self.desktopEntry or self.notifyRc) and not (self.isAvailable() and "settings" in self.actions):
			result.append((self, None, _("Configure")))

		return result

	def doAction(self, key, *, validate=None):
		if _locked():
			raise RuntimeError("Session is locked")

		if validate is not None and not validate():
			raise RuntimeError("Notification action unavailable")

		if key is None:
			args = []
			for option, value in (
				("--desktop-entry", self.desktopEntry),
				("--notifyrc", self.notifyRc),
				("--event-id", self.eventId),
			):
				if value:
					args.extend((option, value))

			if not (self.desktopEntry or self.notifyRc):
				raise RuntimeError("No configuration metadata")

			subprocess.Popen(
				["systemsettings", "kcm_notifications", "--args", shlex.join(args)],
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
			)
			return

		if not self.isAvailable() or key not in self.actions:
			raise RuntimeError("Notification action unavailable")

		self.service.invoke(self, key, validate=validate)


def _normalize(text):
	return " ".join(text.split())


def matchNotification(title, description):
	"""Match a visible accessible notification to native metadata."""
	service = _service
	if service is None or not service.active or _locked():
		return None

	title = _normalize(title or "")
	description = _normalize(description or "")
	now = time.monotonic()

	with service.recordsLock:
		matches = [
			record
			for record in service.records.values()
			if not record.closed
			and now - record.received <= 10
			and record.title == title
			and record.description == description
		]

		if len(matches) != 1 or matches[0].matched:
			return None

		record = matches[0]
		record.matched = True
		return record


class _Watcher:
	def __init__(self):
		from gi.repository import GLib

		self.context = GLib.MainContext.new()
		self.loop = GLib.MainLoop.new(self.context, False)
		self.connection = None
		self.owner = None
		self.active = False
		self.records = {}
		self.recordsLock = threading.RLock()
		self.thread = threading.Thread(
			target=self.run,
			name="lindaPlasmaNotifications",
			daemon=True,
		)

	def call(self, destination, path, interface, method, args=None):
		from gi.repository import Gio

		return self.connection.call_sync(
			destination,
			path,
			interface,
			method,
			args,
			None,
			Gio.DBusCallFlags.NONE,
			2000,
			None,
		)

	def getOwner(self):
		from gi.repository import GLib

		return self.call(
			DBUS,
			DBUS_PATH,
			DBUS,
			"GetNameOwner",
			GLib.Variant("(s)", (SERVICE,)),
		).unpack()[0]

	def invalidate(self):
		self.active = False
		with self.recordsLock:
			for record in self.records.values():
				record.closed = True
			self.records.clear()

	def run(self):
		from gi.repository import Gio

		self.context.push_thread_default()
		try:
			address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
			self.connection = Gio.DBusConnection.new_for_address_sync(
				address,
				Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
				| Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
				None,
				None,
			)
			self.connection.set_exit_on_close(False)
			self.connection.connect("closed", lambda *args: self.loop.quit())

			node = Gio.DBusNodeInfo.new_for_xml(XML)
			self.connection.register_object(
				"/NotificationWatcher",
				node.interfaces[0],
				self.receive,
				None,
				None,
			)

			self.connection.signal_subscribe(
				None,
				SERVICE,
				"NotificationClosed",
				PATH,
				None,
				Gio.DBusSignalFlags.NONE,
				self.notificationClosed,
			)

			self.connection.signal_subscribe(
				DBUS,
				DBUS,
				"NameOwnerChanged",
				DBUS_PATH,
				SERVICE,
				Gio.DBusSignalFlags.NONE,
				self.ownerChanged,
			)

			self.register()
			self.loop.run()

		except Exception:  # noqa: BLE001
			log.debugWarning(
				"Plasma notification watcher failed",
				exc_info=True,
			)
		finally:
			self.invalidate()
			if self.connection is not None:
				try:
					self.connection.close_sync(None)
				except Exception:  # noqa: BLE001
					log.debugWarning(
						"Unable to close notification connection",
						exc_info=True,
					)
			self.context.pop_thread_default()

	def register(self):
		self.invalidate()
		try:
			self.owner = self.getOwner()
			self.call(self.owner, PATH, MANAGER, "RegisterWatcher")
			self.active = True
			log.info("Plasma notification watcher registered")
		except Exception:  # noqa: BLE001
			self.owner = None
			log.debugWarning(
				"Plasma notification watcher unavailable",
				exc_info=True,
			)

	def ownerChanged(self, connection, sender, path, interface, signal, parameters):
		self.invalidate()
		self.owner = None
		if parameters.unpack()[2]:
			self.register()

	def closeNotification(self, nid):
		with self.recordsLock:
			record = self.records.pop(nid, None)
			if record is not None:
				record.closed = True

	def notificationClosed(self, connection, sender, path, interface, signal, parameters):
		if sender == self.owner:
			self.closeNotification(parameters.unpack()[0])

	def receive(self, connection, sender, path, interface, method, parameters, invocation):
		if sender != self.owner:
			invocation.return_dbus_error(
				"org.freedesktop.DBus.Error.AccessDenied",
				"Unexpected notification sender",
			)
			return

		try:
			if method == "CloseNotification":
				self.closeNotification(parameters.unpack()[0])

			elif method == "Notify":
				(nid, app, replaces, _icon, title, body, actions, hints, _timeout) = parameters.unpack()

				self.closeNotification(nid)
				if replaces:
					self.closeNotification(replaces)

				if not _locked():
					source = NativeNotification(self, sender, nid, actions, hints)

					source.title = _normalize(title)
					displayApp = hints.get("x-kde-display-appname", app)
					if not isinstance(displayApp, str):
						displayApp = app

					source.description = _normalize(plainText(body) + " from " + displayApp)

					with self.recordsLock:
						self.records[nid] = source

						while len(self.records) > 100:
							self.closeNotification(next(iter(self.records)))

			invocation.return_value(None)

		except Exception:  # noqa: BLE001
			log.debugWarning("Plasma notification callback failed")
			invocation.return_dbus_error(
				"org.freedesktop.DBus.Error.Failed",
				"Notification callback failed",
			)

	def invoke(self, source, key, *, validate=None):
		if not source.isAvailable():
			raise RuntimeError("Notification unavailable")

		if self.getOwner() != source.owner:
			raise RuntimeError("Notification server changed")

		# The owner lookup may have taken long enough for the
		# notification to be replaced, removed or invalidated.
		if validate is not None and not validate():
			raise RuntimeError("Notification action unavailable")

		if not source.isAvailable() or key not in source.actions:
			raise RuntimeError("Notification action unavailable")

		from gi.repository import GLib

		self.call(
			source.owner,
			PATH,
			MANAGER,
			"InvokeAction",
			GLib.Variant("(us)", (source.nid, key)),
		)

	def stop(self):
		from gi.repository import GLib

		self.invalidate()
		idle = GLib.idle_source_new()
		idle.set_callback(lambda *args: self.loop.quit() or GLib.SOURCE_REMOVE)
		idle.attach(self.context)


def start():
	global _service

	if os.environ.get("LINDA_PLASMA_NOTIFICATIONS") == "0":
		return

	desktop = os.environ.get("XDG_CURRENT_DESKTOP", "")
	if "KDE" not in desktop.upper().split(":"):
		return

	if _service is not None:
		return

	try:
		_service = _Watcher()
		_service.thread.start()
	except Exception:  # noqa: BLE001
		_service = None
		log.debugWarning(
			"Cannot start Plasma notification watcher",
			exc_info=True,
		)


def stop():
	global _service

	service, _service = _service, None
	if service is not None:
		service.stop()
		service.thread.join(3)


def isActive():
	return _service is not None and _service.active
