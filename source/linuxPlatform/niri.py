"""niri's IPC: a request and its reply, each JSON on a line of its own, over the socket niri names to its
session; and, through it, the keyboard for NVDA's own windows."""

import json
import os
import socket
import stat
import threading
import time
from collections.abc import Callable

from logHandler import log

#: Seconds a request may take.
TIMEOUT = 1.0
#: Seconds between looks for a window niri has not listed yet.
_LOOK_SECONDS = 0.05


def socketPath() -> str | None:
	"""niri's IPC socket, which it names to its session in NIRI_SOCKET."""
	path = os.environ.get("NIRI_SOCKET")
	try:
		return path if path and stat.S_ISSOCK(os.stat(path).st_mode) else None
	except OSError:
		# niri leaves the variable in the user's service manager, where it outlives the session.
		return None


def request(path: str, message: object) -> object:
	"""niri's answer to message.

	:raise OSError, ValueError: when niri gives none, or refuses."""
	with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC) as connection:
		connection.settimeout(TIMEOUT)
		connection.connect(path)
		connection.sendall(json.dumps(message).encode() + b"\n")
		with connection.makefile("rb") as replies:
			reply = json.loads(replies.readline())
	if not isinstance(reply, dict) or "Ok" not in reply:
		raise ValueError("niri refused a request")
	return reply["Ok"]


def giveKeyboardTo(title: str, isOver: Callable[[], bool], seconds: float) -> None:
	"""Have niri focus this process's newest window of that title, on a thread of its own.

	niri leaves a new window without the keyboard while a full screen window has it, or when the window
	belongs beside another that has not. NVDA's windows open because the user asked for them, and its keys
	never reach niri as the ones that opened a window, so no activation token niri would take can be had.

	:param isOver: Whether the window has the keyboard by now, or is gone.
	:param seconds: How long niri may take to list the window.
	"""
	path = socketPath()
	if path is None:
		return

	def ask() -> None:
		deadline = time.monotonic() + seconds
		try:
			while not isOver() and time.monotonic() < deadline:
				ids = [
					window["id"]
					for window in request(path, "Windows")["Windows"]
					if window["pid"] == os.getpid() and (window["title"] or "") == title
				]
				if ids:
					# Listing the windows can outlast the dialog or its activation deadline.
					if isOver() or time.monotonic() >= deadline:
						return
					request(path, {"Action": {"FocusWindow": {"id": max(ids)}}})
					return
				time.sleep(_LOOK_SECONDS)
		except (OSError, ValueError, KeyError, TypeError) as e:
			# By its kind alone: a listing holds other windows' titles.
			log.debugWarning(f"niri was not asked to focus a window of NVDA's: {type(e).__name__}")

	threading.Thread(target=ask, name="lindaNiriFocus", daemon=True).start()
