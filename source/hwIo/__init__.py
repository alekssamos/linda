# A part of NonVisual Desktop Access (NVDA)
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.
# Copyright (C) 2015-2026 NV Access Limited, Babbage B.V., Linda contributors


"""Raw input/output for braille displays via serial, HID, and BLE.
See the L{Serial} and L{Hid} classes.
Braille display drivers must be thread-safe to use this, as it utilises a background thread.
See L{braille.BrailleDisplayDriver.isThreadSafe}.
"""

from .base import (  # noqa: F401
	Bulk,
	IoBase,
	Serial,
	boolToByte,
	getByte,
	intToByte,
)
from .hid import Hid  # noqa: F401
from .ioThread import IoThread

try:
	from . import ble
except ImportError:
	# Linda: a distribution may not package bleak, or one older than 1.0, whose API this uses. Bluetooth
	# LE displays are then not available.
	ble = None

bgThread: IoThread | None


def initialize():
	global bgThread
	bgThread = IoThread()
	bgThread.start()
	if ble is not None:
		ble.initialize()


def terminate():
	if ble is not None:
		ble.terminate()
	global bgThread
	bgThread.stop()
	bgThread = None
