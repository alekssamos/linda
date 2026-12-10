"""Inside the rig only. A GTK 3 window that a program can hide to the system tray, as Bitwarden hides its
window when it is minimized: the window is withdrawn from the screen and the window manager's list, and
the program goes on running. It is withdrawn from X only, as Chromium withdraws a window it hides,
which keeps its accessible: GTK's own hide would take the window out of the accessibility tree.

Prints "ready" once shown. Reads commands on stdin: "hide" withdraws the window and prints "hidden".
"""

import sys

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

window = None


def onCommand(channel, condition):
	line = channel.readline().strip()
	if not line:
		Gtk.main_quit()
		return False
	if line == "hide":
		window.get_window().withdraw()
		print("hidden", flush=True)
	return True


def main():
	global window
	window = Gtk.Window(title="Tray app")
	window.add(Gtk.Button.new_with_mnemonic("_Unlock"))
	window.set_default_size(300, 200)
	window.connect("destroy", Gtk.main_quit)
	window.show_all()

	def announce():
		print("ready", flush=True)
		return False

	GLib.timeout_add(300, announce)
	channel = GLib.IOChannel.unix_new(sys.stdin.fileno())
	GLib.io_add_watch(channel, GLib.IO_IN | GLib.IO_HUP, onCommand)
	Gtk.main()


sys.exit(main())
