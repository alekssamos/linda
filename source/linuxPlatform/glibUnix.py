"""The Unix part of GLib, which the GLib releases a distribution may carry name differently.

The functions are the same in every release and take the same arguments; only the names they reach
Python under differ:

- before the GLibUnix namespace, g_unix_signal_add and g_unix_fd_add_full are GLib.unix_signal_add
  and GLib.unix_fd_add_full;
- with it, they are GLibUnix.signal_add_full and GLibUnix.fd_add_full;
- newer releases name the signal one GLibUnix.signal_add, the full function's arguments going with
  the shorter name.

So a program that names one of them ends on the systems that have another: Ubuntu 24.04 and Linux
Mint 22, whose GLib 2.80 has no GLibUnix.signal_add, a name that exists from the newer releases, and
Ubuntu 26.04, whose GLib 2.88 has no GLib.unix_signal_add. Each caller asks here for whichever its
system has.
"""

from collections.abc import Callable

from gi.repository import GLib

try:
	from gi.repository import GLibUnix
except ImportError:
	# GLib before 2.80 has no such namespace; what it holds is in GLib's.
	GLibUnix = None


def addSignal(priority: int, signalNumber: int, handler: Callable[..., bool], userData) -> int:
	"""Have handler called on the main loop when the process gets signalNumber."""
	if GLibUnix is not None:
		for name in ("signal_add", "signal_add_full"):
			add = getattr(GLibUnix, name, None)
			if add is not None:
				return add(priority, signalNumber, handler, userData)
	return GLib.unix_signal_add(priority, signalNumber, handler, userData)


def addFileDescriptor(priority: int, fileDescriptor: int, condition, handler: Callable[..., bool]) -> int:
	"""Have handler called on the main loop when condition holds for fileDescriptor."""
	if GLibUnix is not None:
		add = getattr(GLibUnix, "fd_add_full", None)
		if add is not None:
			return add(priority, fileDescriptor, condition, handler)
	return GLib.unix_fd_add_full(priority, fileDescriptor, condition, handler)
