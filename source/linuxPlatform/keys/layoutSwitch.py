"""Saying the keyboard layout switched to, as NVDA does on Windows, on the desktops that show nothing of
it themselves: MATE, niri and sway among them.

In a Wayland session the route's environment hears of the switch. On an X display XLayoutWatch does, on a
connection and a thread of its own, whichever source NVDA has its keys from. It asks the X server for a
change of the locked group alone, so that no key typed wakes it.
"""

import gettext
import os
import select
import struct
import threading
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from logHandler import log

#: displayServer.compositor() names whose session shows the layout switched to by itself.
DESKTOPS_SHOWING_LAYOUT = ("gnome", "kde")
#: Seconds the group must stay as it is before it is said. Setting other layouts resets the group a moment
#: before the root window names them, and one switched past need not be said.
SETTLE = 0.05
#: Seconds stop waits for the thread.
STOP_TIMEOUT = 2.0
#: XkbStateNotify, and the bit of its details for the locked group (XkbGroupLockMask).
_STATE_NOTIFY = 2
_GROUP_LOCK = 1 << 7
#: The locked group in a StateNotify, after the first four bytes, which python-xlib takes off.
_LOCKED_GROUP = struct.Struct("=IBBBBBBhhB")


def isShownByDesktop() -> bool:
	from .. import displayServer

	return displayServer.compositor() in DESKTOPS_SHOWING_LAYOUT


def title(description: str) -> str:
	"""A layout's description in NVDA's language, from the translations xkeyboard-config comes with."""
	import languageHandler

	# There is no language until NVDA has set its own, as it starts.
	language = languageHandler.getLanguage() or "en"
	return _translations(language).gettext(description)


@lru_cache(maxsize=4)
def _translations(language: str) -> gettext.NullTranslations:
	"""Look beside the installed XKB data when Python and XKB have different prefixes."""
	domain = "xkeyboard-config"
	try:
		return gettext.translation(domain, languages=[language])
	except FileNotFoundError:
		pass

	from . import swayLayout

	for directory in swayLayout._includePaths():
		# xkeyboard-config installs X11/xkb and locale under the same data directory.
		root = Path(directory)
		if root.parts[-2:] != ("X11", "xkb"):
			continue
		try:
			return gettext.translation(
				domain, localedir=str(root.parent.parent / "locale"), languages=[language]
			)
		except FileNotFoundError:
			continue
	return gettext.NullTranslations()


class XLayoutWatch:
	"""Says the layout an X display's keyboard is switched to."""

	def __init__(self, say: Callable[[str], None]) -> None:
		self._say = say
		self._display = None
		self._xkbEvent = 0
		self._rulesAtom = 0
		self._thread: threading.Thread | None = None
		self._stopping = False
		self._wakeRead, self._wakeWrite = -1, -1
		#: The rules, model, layouts, variants and options the root window names, and the group said last
		#: or found at the start.
		self._names: tuple[str, ...] = ()
		self._group = 0

	def start(self) -> None:
		"""
		:raise Exception: When the X display has no XKB, or cannot be reached.
		"""
		from Xlib import X, display
		from Xlib.protocol import rq

		from . import x11

		class SelectGroupLock(rq.Request):
			"""XkbSelectEvents for StateNotify, with the details that follow it."""

			_request = rq.Struct(
				rq.Card8("opcode"),
				rq.Opcode(1),
				rq.RequestLength(),
				rq.Card16("deviceSpec"),
				rq.Card16("affectWhich"),
				rq.Card16("clear"),
				rq.Card16("selectAll"),
				rq.Card16("affectMap"),
				rq.Card16("map"),
				rq.Card16("affectState"),
				rq.Card16("stateDetails"),
			)

		self._display = d = display.Display()
		try:
			info = d.query_extension(x11.XKB_EXTENSION)
			if (
				info is None
				or not x11._XkbUseExtension(
					display=d.display, opcode=info.major_opcode, wantedMajor=1, wantedMinor=0
				).supported
			):
				raise RuntimeError("the X server has no XKB")
			self._xkbEvent = info.first_event
			self._rulesAtom = d.intern_atom("_XKB_RULES_NAMES")
			d.screen().root.change_attributes(event_mask=X.PropertyChangeMask)
			SelectGroupLock(
				display=d.display,
				opcode=info.major_opcode,
				deviceSpec=x11.XKB_CORE_KEYBOARD,
				affectWhich=1 << _STATE_NOTIFY,
				clear=0,
				selectAll=0,
				affectMap=0,
				map=0,
				affectState=_GROUP_LOCK,
				stateDetails=_GROUP_LOCK,
			)
			self._names = self._readNames()
			self._group = self._lockedGroup(info.major_opcode)
			self._wakeRead, self._wakeWrite = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
		except BaseException:
			d.close()
			raise
		self._thread = threading.Thread(target=self._run, name="lindaLayoutSwitch", daemon=True)
		self._thread.start()

	def stop(self) -> None:
		if self._thread is None:
			return
		self._stopping = True
		os.write(self._wakeWrite, b"\0")
		self._thread.join(STOP_TIMEOUT)
		if self._thread.is_alive():
			log.debugWarning("The thread that hears of keyboard layouts did not end in time")
			return
		self._thread = None
		os.close(self._wakeRead)
		os.close(self._wakeWrite)

	def _lockedGroup(self, opcode: int) -> int:
		from . import x11
		from .kernel import _XkbGetState

		state = _XkbGetState(display=self._display.display, opcode=opcode, deviceSpec=x11.XKB_CORE_KEYBOARD)
		return state.lockedGroup

	def _readNames(self) -> tuple[str, ...]:
		from Xlib import X

		from . import x11

		prop = self._display.screen().root.get_full_property(self._rulesAtom, X.AnyPropertyType)
		if prop is None or not prop.value:
			return x11.DEFAULT_RULES_NAMES
		value = prop.value.decode("utf-8", "replace") if isinstance(prop.value, bytes) else str(prop.value)
		return tuple((value.split("\0") + [""] * 5)[:5])

	def _run(self) -> None:
		from Xlib import error

		try:
			self._follow()
		except (error.ConnectionClosedError, OSError):
			if not self._stopping:
				log.debugWarning("The X server closed the connection keyboard layouts are heard of through")
		except Exception:
			log.exception("Hearing of keyboard layouts")
		finally:
			try:
				self._display.close()
			except Exception:  # noqa: BLE001
				log.debugWarning(
					"Closing the connection keyboard layouts are heard of through", exc_info=True
				)

	def _follow(self) -> None:
		from Xlib import X

		d = self._display
		group = self._group
		while not self._stopping:
			while d.pending_events():
				event = d.next_event()
				if event.type == self._xkbEvent and getattr(event, "detail", None) == _STATE_NOTIFY:
					group = _LOCKED_GROUP.unpack_from(event.data)[-1]
				elif event.type == X.PropertyNotify and event.atom == self._rulesAtom:
					# Other layouts than before: which of them is in use was set, not switched to.
					self._names, self._group = self._readNames(), group
			readable, _w, _x = select.select(
				[d.fileno(), self._wakeRead], [], [], SETTLE if group != self._group else None
			)
			if not readable:
				self._group = group
				try:
					self._sayGroup(group)
				except Exception:
					log.exception("Saying the keyboard layout switched to")

	def _sayGroup(self, group: int) -> None:
		from . import waylandKeymap

		keymap = waylandKeymap.compileNames(self._names)
		if keymap is None or group >= keymap.num_layouts():
			return
		description = waylandKeymap.layoutName(keymap, group)
		if description and not isShownByDesktop():
			self._say(title(description))
