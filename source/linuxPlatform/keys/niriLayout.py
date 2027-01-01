"""The keyboard layout in use in a niri session, followed over niri's IPC.

niri compiles one keymap for every keyboard, linda-keyd's among them, and its event stream says which
layouts that keymap has and which is in use, however it was switched: by a key bound to switch-layout in
niri's configuration, by "niri msg", by an XKB option, or by the focus moving where niri keeps a layout for
each window. waylandKeymap reads the keymap itself, options included, but no client without the focus is
told the group.

The IPC names layouts by the descriptions their symbols give them, as sway's does, so each is found again
in the rules' registry. The stream also tells of windows, their titles among it: nothing of an event but
the layouts is kept or logged.
"""

import json
import os
import socket
import threading
import time
from collections.abc import Callable

from logHandler import log

from ..niri import socketPath
from .desktopLayout import (
	DEFAULT_MODEL,
	DEFAULT_RULES,
	START_TIMEOUT,
	STOP_TIMEOUT,
	LayoutSnapshot,
	activeLayoutName,
	systemSnapshot,
)
from .swayLayout import registry

SOURCE = "niri"
#: Seconds before the stream is asked for again once it has ended: niri ends that of a client which has
#: fallen 64 events behind.
RETRY_SECONDS = 1.0
#: An event longer than this is not niri's.
MAX_LINE = 16 * 1024 * 1024
_READ_SIZE = 64 * 1024


class EventStream:
	"""niri's event stream: JSON, an event to a line."""

	def __init__(self, path: str, timeout: float) -> None:
		self._buffer = bytearray()
		self._deadline: float | None = time.monotonic() + timeout
		self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
		try:
			self._socket.settimeout(timeout)
			self._socket.connect(path)
			self._socket.sendall(b'"EventStream"\n')
			reply = self.read()
			if not (isinstance(reply, dict) and "Ok" in reply):
				raise ValueError("niri refused its event stream")
		except BaseException:
			self._socket.close()
			raise

	def waitForever(self) -> None:
		"""Let read wait for as long as nothing happens, once the first events have come."""
		self._deadline = None
		self._socket.settimeout(None)

	def read(self) -> object:
		searched = 0
		while (end := self._buffer.find(b"\n", searched)) < 0:
			searched = len(self._buffer)
			if searched > MAX_LINE:
				raise ValueError("not niri's event stream")
			if self._deadline is not None:
				self._socket.settimeout(max(self._deadline - time.monotonic(), 0.001))
			data = self._socket.recv(_READ_SIZE)
			if not data:
				raise EOFError("niri ended its event stream")
			self._buffer += data
		line = bytes(self._buffer[:end])
		del self._buffer[: end + 1]
		return json.loads(line)

	def shutdown(self) -> None:
		try:
			self._socket.shutdown(socket.SHUT_RDWR)
		except OSError:
			pass

	def close(self) -> None:
		self._socket.close()


class NiriLayoutFeed:
	"""niri's layouts and the one in use, followed on a thread of the feed's own."""

	def __init__(self, path: str) -> None:
		self._path = path
		self._lock = threading.Lock()
		self._stream: EventStream | None = None
		self._thread: threading.Thread | None = None
		self._onChange: Callable[[LayoutSnapshot], None] | None = None
		self._stopping = threading.Event()
		self._last: LayoutSnapshot | None = None
		self._descriptions: tuple[str, ...] = ()
		self._group = 0
		#: The names last found, by the descriptions they were found for.
		self._named: tuple[tuple[str, ...], LayoutSnapshot] | None = None

	def start(self, onChange: Callable[[LayoutSnapshot], None]) -> LayoutSnapshot:
		if self._thread is not None:
			raise RuntimeError("the layout feed has started already")
		self._onChange = onChange
		self._stream = self._open()
		self._last = snapshot = self._snapshot()
		self._thread = threading.Thread(target=self._run, name="lindaKeyboardLayout", daemon=True)
		self._thread.start()
		log.info(f"Keyboard layout from {snapshot.source}: {activeLayoutName(snapshot)}")
		return snapshot

	def stop(self) -> None:
		self._stopping.set()
		with self._lock:
			stream = self._stream
		if stream is not None:
			stream.shutdown()
		thread = self._thread
		if thread is not None and thread is not threading.current_thread():
			thread.join(STOP_TIMEOUT)
			if thread.is_alive():
				log.debugWarning("Keyboard layout: the feed's thread did not end in time")

	def _open(self) -> EventStream:
		"""A new stream, read as far as the layouts, which niri gives every new one."""
		stream = EventStream(self._path, START_TIMEOUT)
		try:
			while not self._take(stream.read()):
				pass
			stream.waitForever()
		except BaseException:
			stream.close()
			raise
		return stream

	def _take(self, event: object) -> bool:
		"""Whether event told of the layouts, which are then kept."""
		if not isinstance(event, dict):
			return False
		if (changed := event.get("KeyboardLayoutsChanged")) is not None:
			layouts = changed["keyboard_layouts"]
			self._descriptions = tuple(str(name) for name in layouts["names"])
			self._group = int(layouts["current_idx"])
			return True
		if (switched := event.get("KeyboardLayoutSwitched")) is not None:
			self._group = int(switched["idx"])
			return True
		return False

	def _run(self) -> None:
		stream = self._stream
		while stream is not None:
			try:
				while True:
					if self._take(stream.read()):
						self._publish(self._snapshot())
			except (OSError, EOFError, ValueError, KeyError, TypeError) as e:
				# By its kind alone: what it was read from may hold a window's title.
				kind = type(e).__name__
			except Exception:
				log.exception("Keyboard layout: following niri's layout failed")
				kind = None
			stream.close()
			if self._stopping.is_set() or kind is None:
				return
			log.debugWarning(f"Keyboard layout: niri's event stream ended ({kind}), and is asked for again")
			stream = self._reopen()

	def _reopen(self) -> EventStream | None:
		"""The stream again, with the layouts as they are by then; None once niri or the feed has ended."""
		while not self._stopping.wait(RETRY_SECONDS):
			try:
				stream = self._open()
			except (FileNotFoundError, ConnectionRefusedError):
				log.debug("Keyboard layout: niri has ended")
				return None
			except (OSError, EOFError, ValueError, KeyError, TypeError):
				continue
			with self._lock:
				self._stream = stream
			if self._stopping.is_set():
				stream.close()
				return None
			self._publish(self._snapshot())
			return stream
		return None

	def _snapshot(self) -> LayoutSnapshot:
		descriptions = self._descriptions
		if self._named is None or self._named[0] != descriptions:
			self._named = (descriptions, self._name(descriptions))
		named = self._named[1]
		count = len(named.names[2].split(","))
		return named._replace(group=self._group if self._group < count else 0)

	def _name(self, descriptions: tuple[str, ...]) -> LayoutSnapshot:
		known = registry()
		found = [known.get(description) for description in descriptions]
		if not found or None in found:
			# As with an xkb file of the user's own. waylandKeymap says whether the names fit the keymap.
			unknown = sum(pair is None for pair in found)
			log.info(
				f"Keyboard layout: xkbcommon's registry does not have {unknown} of niri's {len(found)} layouts, "
				"so localed's are taken"
			)
			return systemSnapshot()
		env = os.environ
		return LayoutSnapshot(
			(
				env.get("XKB_DEFAULT_RULES") or DEFAULT_RULES,
				env.get("XKB_DEFAULT_MODEL") or DEFAULT_MODEL,
				",".join(layout for layout, _variant in found),
				",".join(variant for _layout, variant in found),
				env.get("XKB_DEFAULT_OPTIONS", ""),
			),
			source=SOURCE,
		)

	def _publish(self, snapshot: LayoutSnapshot) -> None:
		if snapshot == self._last or self._stopping.is_set():
			return
		self._last = snapshot
		log.debug(f"Keyboard layout from {snapshot.source}: {activeLayoutName(snapshot)}")
		try:
			self._onChange(snapshot)
		except Exception:
			log.exception("Keyboard layout: passing a change on failed")


def create(_currentDesktop: str | None) -> NiriLayoutFeed | None:
	"""A feed in a niri session, for desktopLayout.create; None otherwise."""
	path = socketPath()
	return None if path is None else NiriLayoutFeed(path)
