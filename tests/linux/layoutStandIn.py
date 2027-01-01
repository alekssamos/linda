"""Stand-ins on the rig's private session bus for KWin's org.kde.keyboard and for localed, and the
environment that leaves the layout to the desktop's settings, for the tests of the keyboard layout feeds.
"""

import select
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager

#: A stand-in, on the session bus, for KWin's org.kde.keyboard or for localed, by its first argument.
STAND_IN = r"""
import sys
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

kind = sys.argv[1]
if kind == "kde":
	NAME, PATH, INTERFACE = "org.kde.keyboard", "/Layouts", "org.kde.KeyboardLayouts"
	XML = '''<node><interface name="org.kde.KeyboardLayouts">
		<method name="getLayout"><arg direction="out" type="u"/></method>
		<method name="setLayout"><arg direction="in" type="u"/><arg direction="out" type="b"/></method>
		<method name="reconfigureForTest"/>
		<signal name="layoutChanged"><arg type="u"/></signal>
		<signal name="layoutListChanged"/>
	</interface></node>'''
	state = {"layout": int(sys.argv[2])}
else:
	NAME, PATH, INTERFACE = "org.freedesktop.locale1", "/org/freedesktop/locale1", "org.freedesktop.DBus.Properties"
	XML = '''<node><interface name="org.freedesktop.DBus.Properties">
		<method name="GetAll"><arg direction="in" type="s"/><arg direction="out" type="a{sv}"/></method>
	</interface></node>'''
	properties = dict(zip(("X11Layout", "X11Model", "X11Variant", "X11Options"), sys.argv[2:6]))


def onCall(connection, sender, path, interface, method, parameters, invocation):
	if method == "getLayout":
		invocation.return_value(GLib.Variant("(u)", (state["layout"],)))
	elif method == "setLayout":
		(state["layout"],) = parameters.unpack()
		connection.emit_signal(None, PATH, INTERFACE, "layoutChanged", GLib.Variant("(u)", (state["layout"],)))
		invocation.return_value(GLib.Variant("(b)", (True,)))
	elif method == "reconfigureForTest":
		connection.emit_signal(None, PATH, INTERFACE, "layoutListChanged", None)
		invocation.return_value(None)
	else:
		values = {name: GLib.Variant("s", value) for name, value in properties.items()}
		invocation.return_value(GLib.Variant("(a{sv})", (values,)))


connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
connection.register_object(PATH, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], onCall, None, None)
(reply,) = connection.call_sync(
	"org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
	GLib.Variant("(su)", (NAME, 4)), GLib.VariantType.new("(u)"), 0, 2000, None,
).unpack()
assert reply == 1, reply
print("ready", flush=True)
GLib.MainLoop().run()
"""


@contextmanager
def standIn(*arguments: str) -> Iterator[None]:
	process = subprocess.Popen(
		[sys.executable, "-I", "-c", STAND_IN, *arguments],
		stdout=subprocess.PIPE,
		text=True,
	)
	try:
		readable, _w, _x = select.select([process.stdout], [], [], 10)
		assert readable and process.stdout.readline().strip() == "ready", "the stand-in did not start"
		yield
	finally:
		process.terminate()
		process.wait(10)


def noSystemBus() -> dict[str, str | None]:
	"""An environment without the XKB_DEFAULT variables and sway's and niri's sockets."""
	return {
		"XKB_DEFAULT_LAYOUT": None,
		"XKB_DEFAULT_VARIANT": None,
		"XKB_DEFAULT_OPTIONS": None,
		"SWAYSOCK": None,
		"NIRI_SOCKET": None,
	}
