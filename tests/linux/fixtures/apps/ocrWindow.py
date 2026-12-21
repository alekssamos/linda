"""A GTK 3 window with a focused button, whose click is printed, for OCR to read and click.

With "dark", the window has GTK's dark theme. Run inside the rig only. It prints "ready" once shown.
"""

import sys

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk


def clicked(_button: Gtk.Button) -> None:
	print("clicked", flush=True)


if "dark" in sys.argv[1:]:
	Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
window = Gtk.Window(title="Recognition window")
window.move(100, 100)
button = Gtk.Button(label="Download the quarterly report")
button.set_size_request(320, 60)
button.connect("clicked", clicked)
window.add(button)
window.connect("destroy", Gtk.main_quit)
window.show_all()
button.grab_focus()
GLib.idle_add(lambda: print("ready", flush=True))
Gtk.main()
