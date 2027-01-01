"""The machine-wide preference for starting Linda in the GNOME greeter."""

import os
import shutil
import subprocess

try:
	from linuxPlatform.installPaths import gdmHelper
except ImportError:
	gdmHelper = None

_FLAG = "/etc/linda-gdm-enabled"


def isAvailable() -> bool:
	# Polkit has no public query for a session's registered authentication agents.
	# Show this only in GNOME Shell, which provides the agent for its desktop.
	desktops = os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")
	if "GNOME" not in desktops or not gdmHelper or not os.access(gdmHelper, os.X_OK):
		return False
	if not shutil.which("pkexec") or not shutil.which("pkaction"):
		return False
	from gi.repository import Gio, GLib

	try:
		bus = Gio.bus_get_sync(Gio.BusType.SESSION)
		(shellRunning,) = bus.call_sync(
			"org.freedesktop.DBus",
			"/org/freedesktop/DBus",
			"org.freedesktop.DBus",
			"NameHasOwner",
			GLib.Variant("(s)", ("org.gnome.Shell",)),
			None,
			Gio.DBusCallFlags.NONE,
			500,
			None,
		).unpack()
		if not shellRunning:
			return False
		policy = subprocess.run(
			["pkaction", "--action-id", "io.github.mudb0y.linda.gdm.configure"],
			capture_output=True,
			check=False,
			timeout=1,
		)
		if policy.returncode:
			return False
		guard = os.path.join(os.path.dirname(gdmHelper), "launch.py")
		return (
			subprocess.run(
				["/usr/bin/python3", "-ISB", guard, "--verify-layout"],
				capture_output=True,
				check=False,
				timeout=2,
			).returncode
			== 0
		)
	except (GLib.Error, OSError, subprocess.SubprocessError):
		return False


def isEnabled() -> bool:
	return os.path.isfile(_FLAG)


def setEnabled(enable: bool) -> None:
	if enable == isEnabled():
		return
	if not gdmHelper:
		raise OSError("the Linda GDM settings helper is missing")
	subprocess.run(
		["pkexec", "--disable-internal-agent", gdmHelper, "enable" if enable else "disable"], check=True
	)
	if enable != isEnabled():
		raise OSError("the Linda GDM settings helper did not update the preference")
