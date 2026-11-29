#!/usr/bin/env python3
"""Checks a package's BrlAPI client against a BRLTTY that is really running.

Run in a container that has the package installed and the distribution's BRLTTY present, with the
package's own interpreter:

    /usr/lib/linda/venv/bin/python3.13 -I brlapi-check.py

No braille display is needed. BRLTTY is started with its LogText driver, which comes up on a serial
device without a handshake and reports a display of its own, over a pseudo-terminal this script
holds open. What the script proves is the whole path the program takes to a display: the socket
path the carried client library was built with, the handshake with the daemon, the size the daemon
reports, tty mode and a write of cells. The daemon is the distribution's, as it is on the machine
that installs the package; the client is the package's.
"""

import os
import pty
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import tty

import brlapi

#: Where BRLTTY's server keeps its default socket, and what the carried client must look for.
SOCKET = "/var/lib/BrlAPI/0"
#: What the LogText driver reports: 80 cells to a line, 25 lines.
SIZE = (80, 25)
#: Seconds BRLTTY gets to find the display and open its socket.
BOUND = 20.0


def drain(master: int) -> None:
	"""Read what BRLTTY writes to the display, so that a full buffer never holds it up."""
	while True:
		try:
			if not os.read(master, 4096):
				return
		except OSError:
			return


def report(logPath: str) -> int:
	"""Print the end of BRLTTY's log, where it says why it did not come up."""
	with open(logPath, errors="replace") as log:
		sys.stderr.write(log.read()[-4000:])
	return 1


def waitForDisplay(process: subprocess.Popen, logPath: str) -> bool:
	"""Wait until BRLTTY has opened its socket and taken the display."""
	deadline = time.monotonic() + BOUND
	while time.monotonic() < deadline:
		if process.poll() is not None:
			return False
		if os.path.exists(SOCKET):
			with open(logPath, errors="replace") as log:
				if "Braille Device:" in log.read():
					return True
		time.sleep(0.05)
	return False


def main() -> int:
	if shutil.which("brltty") is None:
		print("error: brltty is not installed", file=sys.stderr)
		return 1
	master, slave = pty.openpty()
	# Raw before BRLTTY opens it, so that nothing it sends echoes back and is read as a reply.
	tty.setraw(slave)
	state = tempfile.mkdtemp(prefix="brlapi-check-")
	logPath = os.path.join(state, "brltty.log")
	with open(logPath, "w") as log:
		process = subprocess.Popen(
			[
				"brltty",
				"--no-daemon",
				"--standard-error",
				"--log-level=info,server",
				"--configuration-file=/dev/null",
				f"--preferences-file={state}/brltty.prefs",
				"--braille-driver=lt",
				f"--braille-device=serial:{os.ttyname(slave)}",
				"--screen-driver=no",
				"--speech-driver=no",
				"--api-parameters=auth=none",
				f"--updatable-directory={state}",
				f"--writable-directory={state}",
			],
			cwd=state,
			stdout=log,
			stderr=subprocess.STDOUT,
		)
	threading.Thread(target=drain, args=(master,), daemon=True).start()
	try:
		if not waitForDisplay(process, logPath):
			print(f"error: BRLTTY did not come up with a display at {SOCKET}", file=sys.stderr)
			return report(logPath)
		connection = brlapi.Connection()
		try:
			connection.enterTtyModeWithPath()
			size = tuple(connection.displaySize)
			driver = connection.driverName.decode()
			if size != SIZE:
				print(f"error: BRLTTY reports a display of {size}, not {SIZE}", file=sys.stderr)
				return 1
			connection.writeDots(bytes(SIZE[0] * SIZE[1]))
		finally:
			connection.closeConnection()
		print(f"BrlAPI {brlapi.__file__}: {driver}, {size[0]}x{size[1]}")
		return 0
	except Exception as error:  # noqa: BLE001
		print(f"error: the BrlAPI client failed: {error}", file=sys.stderr)
		return report(logPath)
	finally:
		if process.poll() is None:
			process.send_signal(signal.SIGTERM)
			try:
				process.wait(5)
			except subprocess.TimeoutExpired:
				process.kill()
				process.wait()
		os.close(master)
		os.close(slave)


if __name__ == "__main__":
	sys.exit(main())
