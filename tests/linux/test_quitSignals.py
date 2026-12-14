"""quitSignals on a GLib whose GLibUnix has only signal_add_full, as Debian 13's GLib 2.84 with
PyGObject 3.50 has, where Linda once failed at startup for want of signal_add: the function it
installs its handlers with is found, and a quit signal reaches a handler installed with it from the
main loop. Run under the rig:

	nix develop . -c tests/linux/rig python3 -m pytest tests/linux/test_quitSignals.py
"""

from pathlib import Path

import harness
import pytest

CHILD = """
import os
import signal

from gi.repository import GLib, GLibUnix

from linuxPlatform import quitSignals

real = getattr(GLibUnix, "signal_add", None) or GLibUnix.signal_add_full


class OnlyFull:
	signal_add_full = staticmethod(real)


class Both:
	signal_add = staticmethod(real)

	@staticmethod
	def signal_add_full(*args):
		raise AssertionError("signal_add_full taken where signal_add is there")


signalAdd = quitSignals._signalAddOf(OnlyFull if ONLY_FULL else Both)
loop = GLib.MainLoop()
received = []


def handler(signalNumber):
	received.append(int(signalNumber))
	loop.quit()
	return False


signalAdd(GLib.PRIORITY_HIGH, signal.SIGHUP, handler, signal.SIGHUP)
GLib.timeout_add(100, lambda: os.kill(os.getpid(), signal.SIGHUP) and False)
GLib.timeout_add(10000, loop.quit)
loop.run()
result = received
"""


@pytest.mark.parametrize("onlyFull", [True, False])
def test_quitSignalReachesTheHandlerWhicheverNameGlibUnixHas(tmp_path: Path, onlyFull: bool):
	done = harness.runChild(tmp_path, f"ONLY_FULL = {onlyFull}\n" + CHILD, prepare="appDir")
	done.assertClean()
	assert done.value == [1]
