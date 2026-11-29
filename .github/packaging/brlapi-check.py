#!/usr/bin/env python3
"""Checks a package's BrlAPI client against a BRLTTY that is really running.

Run in a container that has the package installed and the distribution's BRLTTY present, with the
package's own interpreter:

    /usr/lib/linda/venv/bin/python3.13 -I brlapi-check.py

No braille display is needed: one is stood in for on a pseudo-terminal, as tests/linux' BRLTTY rig
does, and BRLTTY is started on it with its screen and speech drivers off. What the script proves is
the whole path the program takes to a display: the socket path the carried client library was built
with, the handshake with the daemon, the size the daemon reports, tty mode and a write of cells. The
daemon is the distribution's, as on the machine that installs the package; the client is the
package's.
"""

import os
import pty
import select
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
#: The text cells of the CombiBraille the stand-in is: the model tests/linux' rig uses.
COLUMNS = 40
#: A CombiBraille has five status cells before its text cells.
STATUS_CELLS = 5
#: The model whose identity is 1 has 40 text cells.
MODEL = 1
#: Seconds BRLTTY gets to find the display and open its socket.
BOUND = 20.0

ESC = 0x1B
IDENTITY = ord("?")
WRITE = ord("B")


class StandInDisplay:
	"""A CombiBraille on a pseudo-terminal: it answers BRLTTY's identity request and takes the
	display writes, as tests/linux' rig's own does."""

	def __init__(self) -> None:
		self.master, self.slave = pty.openpty()
		# Raw before BRLTTY opens it, so that nothing written to it echoes back.
		tty.setraw(self.slave)
		self._thread = threading.Thread(target=self._run, daemon=True)
		self._thread.start()

	@property
	def device(self) -> str:
		return os.ttyname(self.slave)

	def close(self) -> None:
		self._thread.join(1)
		os.close(self.master)
		os.close(self.slave)

	def _run(self) -> None:
		buffer = b""
		while True:
			ready, _, _ = select.select([self.master], [], [], 0.05)
			if ready:
				try:
					buffer += os.read(self.master, 4096)
				except OSError:
					return
			while len(buffer) >= 2:
				if buffer[0] != ESC:
					buffer = buffer[1:]
				elif buffer[1] == IDENTITY:
					buffer = buffer[2:]
					os.write(self.master, bytes([ESC, IDENTITY, MODEL]))
				elif buffer[1] == WRITE:
					index = 2
					count = 0
					# A byte that is ESC comes twice.
					while count < STATUS_CELLS + COLUMNS and index < len(buffer):
						if buffer[index] == ESC:
							if index + 1 >= len(buffer):
								break
							index += 1
						index += 1
						count += 1
					if count < STATUS_CELLS + COLUMNS:
						break
					buffer = buffer[index:]
				else:
					buffer = buffer[2:]


def waitForDisplay(process: subprocess.Popen, logPath: str) -> bool:
	"""Wait until BRLTTY has taken the display and opened its socket."""
	deadline = time.monotonic() + BOUND
	while time.monotonic() < deadline:
		if process.poll() is not None:
			return False
		if os.path.exists(SOCKET):
			with open(logPath, errors="replace") as log:
				text = log.read()
			if "Braille Device:" in text and f"{COLUMNS} columns" in text:
				return True
		time.sleep(0.05)
	return False


def report(logPath: str) -> int:
	"""Print the end of BRLTTY's log, where it says why it did not come up."""
	with open(logPath, errors="replace") as log:
		sys.stderr.write(log.read()[-4000:])
	return 1


def main() -> int:
	if shutil.which("brltty") is None:
		print("error: brltty is not installed", file=sys.stderr)
		return 1
	display = StandInDisplay()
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
				"--braille-driver=cb",
				f"--braille-device=serial:{display.device}",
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
	try:
		if not waitForDisplay(process, logPath):
			print(f"error: BRLTTY did not come up with a display at {SOCKET}", file=sys.stderr)
			return report(logPath)
		connection = brlapi.Connection()
		try:
			connection.enterTtyModeWithPath()
			size = tuple(connection.displaySize)
			driver = connection.driverName.decode()
			if size != (COLUMNS, 1):
				print(f"error: BRLTTY reports a display of {size}, not ({COLUMNS}, 1)", file=sys.stderr)
				return 1
			connection.writeDots(bytes([0x01] * COLUMNS))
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
		display.close()


if __name__ == "__main__":
	sys.exit(main())
