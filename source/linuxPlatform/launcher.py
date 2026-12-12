"""The command that starts this copy of Linda, and will still start it after an update.

The Meson build supplies the installed command's directory. A desktop entry or a desktop setting that starts Linda must name a command
that outlives this copy: a Nix store path goes away when the store is collected after an update, while
the profile's bin directory or /usr/bin keeps naming whichever copy is installed.
"""

import os
import shutil

from linuxPlatform import installSettings

#: The launcher's name in PREFIX/bin.
LAUNCHER_NAME = "linda"
_NIX_STORE = "/nix/store/"


class NoLastingCommand(Exception):
	"""This copy has no command that would still start it after an update.

	The message is a clause saying why, fit to follow "because" in a sentence for the user.
	"""


def ownLauncher() -> str | None:
	"""The public launcher for this installation."""
	if directory := installSettings.getInstalled("LINDA_BINDIR"):
		return os.path.join(directory, LAUNCHER_NAME)
	return None


def lastingCommand() -> str:
	"""The absolute path of a launcher that starts this copy and still will after an update.

	That is the linda on PATH when it is this copy's launcher, as from a Nix profile,
	/run/current-system/sw/bin or /usr/bin; otherwise this copy's launcher itself, unless that is in
	the Nix store, where nothing keeps it once another copy is installed.

	:raise NoLastingCommand: When there is no such command.
	"""
	launcher = ownLauncher()
	if not launcher or not (os.path.isfile(launcher) and os.access(launcher, os.X_OK)):
		raise NoLastingCommand(
			"this copy runs from a source tree rather than from an installed launcher,"
			" so there is no command that would start it again",
		)
	onPath = shutil.which(LAUNCHER_NAME)
	if onPath is not None and os.path.realpath(onPath) == os.path.realpath(launcher):
		return os.path.abspath(onPath)
	if not launcher.startswith(_NIX_STORE):
		return launcher
	raise NoLastingCommand(
		"this copy was started straight from the Nix store, as nix run starts it,"
		" and its path there stops working once it is updated;"
		" install it with nix profile install first",
	)
