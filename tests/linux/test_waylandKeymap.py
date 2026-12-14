"""The keymap the compositor compiled, read over a Wayland connection of Linda's own, and the names
that make it found for the kernel source: the desktop's own where they make it, else the compositor's
layouts named again with the desktop's options, or with the options its keymap carries.

The tests for the X session hold the naming to keymaps xkbcommon makes as the compositors make them;
test_waylandRoute holds that the owner's X session never loads the module. The test marked for Mutter
runs the feed against the rig's Mutter, given the keymap GNOME's shell compiles for two input sources;
those marked for any compositor run it beside the rig's keymap. Run under the rig:

	nix develop . -c tests/linux/rig python3 -m pytest tests/linux/test_waylandKeymap.py
"""

import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import harness
import pytest
import waylandKeyboard
import waylandKeymapDump

DEBUG = 10
#: GNOME's default model, and the option NixOS's GNOME sets, as package AG's guest had them
#: (E5-gnome.md).
GNOME_MODEL = "pc105+inet"
GNOME_OPTIONS = "terminate:ctrl_alt_bksp"
#: The three keys E5 found the names feed wrong in with US English in use beside Polish: the space bar,
#: the numpad's Delete and the right Alt key.
E5_KEYS = [57, 83, 100]
#: The options a sway configuration may give that its IPC does not report (E21.md, DW-delivery-watch.txt).
SWAY_OPTIONS = "caps:escape,grp:alt_shift_toggle"
US_NOTICE = "NVDA cannot find this desktop's keyboard layout, so it reads keys as US English."
#: Every record the module may make.
ALLOWED_RECORDS = [
	re.compile(p)
	for p in (
		r"Keyboard layout: the compositor's keymap has \d+ layouts",
		r"Keyboard layout: the compositor has given no keymap, so the desktop's layout stands",
		(
			r"Keyboard layout: no names make the compositor's keymap, so the desktop's layout stands; "
			r"\d+ keys differ"
		),
		(
			r"Keyboard layout: the compositor's keymap does not hold the desktop's layout in use, so the "
			r"desktop's layout stands"
		),
		r"Keyboard layout: the compositor's keymap is the desktop's layout",
		r"Keyboard layout: named from the compositor's keymap: [\w,()-]+, in use [\w-]+( [\w-]+)?",
		r"Keyboard layout: no compositor socket to read its keymap from",
		r"Keyboard layout: pywayland is not installed, so the compositor's keymap is not read",
		r"Keyboard layout: no connection to the compositor for its keymap: \w+",
		r"Keyboard layout: the compositor offers no seat",
		r"Keyboard layout: naming the compositor's keymap failed",
	)
]
#: What the tests set that is not a layout's name, none of which may be logged.
UNLOGGED = ("terminate", "ctrl_alt_bksp", "caps:escape", "grp:alt_shift_toggle", "pc105")

#: Before each child's code: the module, keymaps made as compositors make them, and the comparison.
PRELUDE = r"""
import os, threading, time
from logHandler import log
log.setLevel(log.DEBUG)
from xkbcommon import xkb
from linuxPlatform.keys import desktopLayout, kernel, waylandKeymap
from linuxPlatform.keys.desktopLayout import LayoutSnapshot
import waylandKeymapDump

CODES = waylandKeymapDump.namedCodes(waylandKeymapDump.KEY_MAP)
changes = []


def onChange(snapshot):
	changes.append((time.monotonic(), threading.current_thread().name, snapshot))


def quiet():
	context = xkb.Context()
	context.set_log_level(xkb.lib.XKB_LOG_LEVEL_CRITICAL)
	return context


# As bytes: python-xkbcommon's get_as_string and keymap_new_from_string take ASCII alone, and some
# layouts' descriptions are not.
def compositorKeymap(names):
	data = quiet().keymap_new_from_names(*names).get_as_bytes()
	return xkb.Context().keymap_new_from_buffer(data), data.decode()


def asciiOnly(text):
	# waylandKeymapDump reads keymaps as ASCII; only layouts' descriptions are not, and no key is read
	# from them.
	return text.encode("ascii", "replace").decode()


def tables(keymap, group):
	made = kernel._tables(keymap, (), (0, 0, group))
	return [sorted(made.keyMods.items()), sorted(made.levelShift)]


def follows(text, snapshot):
	# Whether the kernel source's tables of snapshot are those of the keymap text, in every layout,
	# and in the snapshot's group.
	compositor = xkb.Context().keymap_new_from_buffer(text.encode())
	fed = xkb.Context().keymap_new_from_names(*snapshot.names)
	return {
		"described": waylandKeymapDump.describe(asciiOnly(fed.get_as_bytes().decode()), CODES)
		== waylandKeymapDump.describe(asciiOnly(text), CODES),
		"tables": tables(fed, snapshot.group) == tables(compositor, snapshot.group),
	}


def plain(snapshot):
	repeat = None if snapshot.repeat is None else list(snapshot.repeat)
	return [
		list(snapshot.names), snapshot.group, repeat, snapshot.locksGuess, snapshot.source,
		snapshot.inputMethod, snapshot.notice,
	]


def feedThreads():
	return [t.name for t in threading.enumerate() if t.name == "lindaKeyboardLayout"]


def stubFeed(kind, snapshot):
	# One of the desktop's feeds, which gives snapshot at start and later what the test hands onChange.
	class Stub(kind):
		def __init__(self):
			self.onChange = None

		def start(self, onChange):
			self.onChange = onChange
			return snapshot

		def stop(self):
			pass

	return Stub()
"""


def runModule(tmp_path: Path, code: str, env: dict[str, str | None] | None = None, **clean) -> object:
	result = harness.runChild(
		tmp_path,
		f"import sys\nsys.path.insert(0, {str(harness.HERE)!r})\n" + PRELUDE + code,
		env=env,
		recordLevel=DEBUG,
		timeout=300,
	)
	result.assertClean(**clean)
	assertOnlyNamesLogged(result)
	return result


def moduleRecords(result) -> list[str]:
	return [
		e["message"]
		for e in result.events
		if e["kind"] == "log" and (e.get("codepath") or "").startswith("linuxPlatform.keys.waylandKeymap")
	]


def assertOnlyNamesLogged(result) -> None:
	for message in moduleRecords(result):
		assert any(p.fullmatch(message) for p in ALLOWED_RECORDS), f"an unexpected record: {message!r}"
		for value in UNLOGGED:
			assert value not in message, f"{value!r} was logged: {message!r}"


def gnomeNames(layouts: str) -> tuple[str, str, str, str, str]:
	count = len(layouts.split(","))
	return ("evdev", GNOME_MODEL, layouts, "," * (count - 1), GNOME_OPTIONS)


def describedNames(names: tuple[str, ...]) -> list[str]:
	from xkbcommon import xkb

	keymap = xkb.Context().keymap_new_from_names(*names)
	return waylandKeymapDump.describe(keymap.get_as_string(), codes())


def codes() -> list[int]:
	return waylandKeymapDump.namedCodes(waylandKeymapDump.KEY_MAP)


# The naming, against keymaps made here.


@pytest.mark.rigSession("x11")
def test_gnomesTwoSourcesAreNamedWhole(tmp_path: Path):
	"""E5's case: GNOME's shell compiles Polish and US English into one keymap, and the names feed gives
	the source in use alone, which is wrong in three keys with US English in use. Named from the
	compositor's keymap, every code keyMap names matches in both groups, as do the kernel source's
	tables, and the group is the source's."""
	result = runModule(
		tmp_path,
		rf"""
keymap, text = compositorKeymap({gnomeNames("pl,us")!r})
result = {{}}
for layout in ("us", "pl"):
	base = LayoutSnapshot(("evdev", {GNOME_MODEL!r}, layout, "", {GNOME_OPTIONS!r}), source="gnome")
	naming = waylandKeymap.nameKeymap(keymap, text, base)
	group = waylandKeymap.mapGroup(naming, base, keymap)
	own = waylandKeymap.signature(xkb.Context().keymap_new_from_names(*base.names))[0]
	theirs = waylandKeymap.signature(keymap)[group]
	result[layout] = {{
		"names": list(naming.names),
		"desktops": naming.desktops,
		"group": group,
		"follows": follows(text, base._replace(names=naming.names, group=group)),
		"aloneFollows": follows(text, base),
		"aloneDiffers": sorted(
			a[0] - 8 for a, b in zip(own, theirs) if a != b and a is not None and a[0] - 8 in CODES
		),
	}}
""",
	)
	value = result.value
	for layout, group in (("us", 1), ("pl", 0)):
		assert value[layout]["names"] == list(gnomeNames("pl,us")), value[layout]
		assert value[layout]["desktops"] is False
		assert value[layout]["group"] == group
		assert value[layout]["follows"] == {"described": True, "tables": True}
	# The control: the names feed alone is the compositor's keymap in Polish, and not in US English
	# beside it, where the right Alt key is Alt and not AltGr.
	assert value["pl"]["aloneDiffers"] == []
	assert value["us"]["aloneDiffers"] == E5_KEYS
	assert value["us"]["aloneFollows"]["tables"] is False


@pytest.mark.rigSession("x11")
def test_theDesktopsOwnNamesStandWhereTheyMakeTheKeymap(tmp_path: Path):
	result = runModule(
		tmp_path,
		r"""
names = ("evdev", "pc104", "pl,de", ",nodeadkeys", "")
keymap, text = compositorKeymap(names)
base = LayoutSnapshot(names, group=1, source="kde")
naming = waylandKeymap.nameKeymap(keymap, text, base)
result = [list(naming.names), naming.desktops, waylandKeymap.mapGroup(naming, base, keymap)]
""",
	)
	assert result.value == [["evdev", "pc104", "pl,de", ",nodeadkeys", ""], True, 1]


@pytest.mark.rigSession("x11")
def test_optionsTheDesktopDoesNotSayAreFoundInTheKeymap(tmp_path: Path):
	"""sway's IPC reports no options, so its feed gives the environment's; the keymap's own section names
	carry the components the options added, and the options found from them make the keymap."""
	result = runModule(
		tmp_path,
		rf"""
names = ("evdev", "pc105", "pl,us", ",", {SWAY_OPTIONS!r})
keymap, text = compositorKeymap(names)
base = LayoutSnapshot(("evdev", "pc105", "pl,us", ",", ""), group=1, source="sway")
naming = waylandKeymap.nameKeymap(keymap, text, base)
group = waylandKeymap.mapGroup(naming, base, keymap)
result = {{
	"found": waylandKeymap.optionsIn(text),
	"names": list(naming.names),
	"group": group,
	"follows": follows(text, base._replace(names=naming.names, group=group)),
}}
""",
	)
	assert result.value == {
		"found": SWAY_OPTIONS,
		"names": ["evdev", "pc105", "pl,us", ",", SWAY_OPTIONS],
		"group": 1,
		"follows": {"described": True, "tables": True},
	}


@pytest.mark.rigSession("x11")
def test_aKeymapNoNamesMakeIsLeftUnnamed(tmp_path: Path):
	"""A keymap the user wrote, as sway's xkb_file gives one: no names make it, and none are given; the
	feed keeps the desktop's own layout, and the log says once how many keys differ."""
	result = runModule(
		tmp_path,
		r"""
keymap, text = compositorKeymap(("evdev", "pc105", "pl", "", ""))
import re

# The A key types b at its first level, which no layout of the rules has it do.
edited = re.sub(r"(key <AC01>[^\[]*\[\s*)(a|0x61)\b", r"\g<1>0x62", text, count=1)
assert edited != text
keymap = xkb.Context().keymap_new_from_string(edited)
base = LayoutSnapshot(("evdev", "pc105", "pl", "", ""), source="environment")
feed = waylandKeymap.WaylandKeymapFeed(stubFeed(desktopLayout.GnomeLayoutFeed, base._replace(source="gnome")), None)
feed._keymapChanged(edited.encode())
first = feed.start(onChange)
feed.stop()
result = {"named": waylandKeymap.nameKeymap(keymap, edited, base), "first": plain(first)}
""",
	)
	assert result.value["named"] is None
	assert result.value["first"][0] == ["evdev", "pc105", "pl", "", ""]
	assert result.value["first"][4] == "gnome"
	records = moduleRecords(result)
	assert (
		"Keyboard layout: no names make the compositor's keymap, so the desktop's layout stands; 1 keys differ"
		in records
	), records


@pytest.mark.rigSession("x11")
def test_aLayoutTheRegistryDoesNotNameIsTheDesktops(tmp_path: Path):
	"""Of the descriptions the registry gives two layouts, the desktop's own layout wins; and a keymap
	whose layouts neither knows is not named."""
	result = runModule(
		tmp_path,
		r"""
from linuxPlatform.keys import swayLayout

registry = swayLayout.registry("evdev")
# hr(glagyz) calls itself what hr(glag) calls itself, and the registry has hr(glag) for it (E21.md).
names = ("evdev", "pc105", "pl,hr", ",glagyz", "")
keymap, text = compositorKeymap(names)
description = keymap.layout_get_name(1)
known = LayoutSnapshot(names, source="sway")
fromRegistry = LayoutSnapshot(("evdev", "pc105", "pl", "", ""), source="gnome")
result = {
	"registry": list(registry[description]),
	"known": list(waylandKeymap.nameKeymap(keymap, text, known).names),
	"fromRegistry": waylandKeymap.nameKeymap(keymap, text, fromRegistry),
}
""",
	)
	assert result.value["registry"] == ["hr", "glag"]
	assert result.value["known"] == ["evdev", "pc105", "pl,hr", ",glagyz", ""]
	# hr(glag) does not make hr(glagyz)'s keys, so nothing is named, and the desktop's layout stands.
	assert result.value["fromRegistry"] is None


#: The variants of xkeyboard-config 2.49 whose descriptions are not ASCII, as (layout, variant).
NON_ASCII = [("fr", "ergol"), ("tr", "us"), ("lv", "ergonomic"), ("vn", "aderty")]


@pytest.mark.rigSession("x11")
def test_layoutsDescribedOutsideASCIIAreNamed(tmp_path: Path):
	"""Polish beside a layout whose description is not ASCII, that layout in use: the keymap is taken
	and named, rather than refused as one xkbcommon cannot read."""
	result = runModule(
		tmp_path,
		rf"""
result = {{}}
for layout, variant in {NON_ASCII!r}:
	names = ("evdev", "pc105", "pl," + layout, "," + variant, "")
	keymap, text = compositorKeymap(names)
	base = LayoutSnapshot(("evdev", "pc105", layout, variant, ""), source="gnome")
	feed = waylandKeymap.WaylandKeymapFeed(stubFeed(desktopLayout.GnomeLayoutFeed, base), None)
	feed._keymapChanged(text.encode())
	first = feed.start(onChange)
	feed.stop()
	result[layout] = {{
		"nonAscii": not text.isascii(),
		"names": list(first.names),
		"group": first.group,
		"follows": follows(text, first),
	}}
""",
	)
	for layout, variant in NON_ASCII:
		assert result.value[layout] == {
			"nonAscii": True,
			"names": ["evdev", "pc105", f"pl,{layout}", f",{variant}", ""],
			"group": 1,
			"follows": {"described": True, "tables": True},
		}, layout
	assert "Keyboard layout: the compositor sent a keymap xkbcommon cannot read" not in moduleRecords(result)


@pytest.mark.rigSession("x11")
def test_aDesktopLayoutDescribedOutsideASCIIBesideAnotherKeymap(tmp_path: Path):
	"""The desktop names fr(ergol) and the compositor's keymap is US English, as when sway's seat last
	typed on another keyboard: the feed starts, and gives the compositor's layout."""
	result = runModule(
		tmp_path,
		r"""
keymap, text = compositorKeymap(("evdev", "pc105", "us", "", ""))
base = LayoutSnapshot(("evdev", "pc105", "fr", "ergol", ""), source="gnome")
feed = waylandKeymap.WaylandKeymapFeed(stubFeed(desktopLayout.GnomeLayoutFeed, base), None)
feed._keymapChanged(text.encode())
first = feed.start(onChange)
feed.stop()
result = {"names": list(first.names), "group": first.group, "follows": follows(text, first)}
""",
	)
	assert result.value == {
		"names": ["evdev", "pc105", "us", "", ""],
		"group": 0,
		"follows": {"described": True, "tables": True},
	}


@pytest.mark.rigSession("x11")
def test_aNamingThatFailsGivesTheDesktopsLayout(tmp_path: Path):
	"""Naming that raises, at start or on a later change, gives the desktop's own layout, as it was
	before the compositor's keymap was read, and the feed goes on."""
	result = runModule(
		tmp_path,
		r"""
keymap, text = compositorKeymap(("evdev", "pc105", "pl,us", ",", ""))
base = LayoutSnapshot(("evdev", "pc105", "us", "", ""), source="gnome")
desktop = stubFeed(desktopLayout.GnomeLayoutFeed, base)
feed = waylandKeymap.WaylandKeymapFeed(desktop, None)
feed._keymapChanged(text.encode())


def fail(*args, **kwargs):
	raise RuntimeError("naming failed")


waylandKeymap.nameKeymap = fail
first = feed.start(onChange)
desktop.onChange(base._replace(names=("evdev", "pc105", "pl", "", "")))
feed.stop()
result = {"first": list(first.names), "changes": [list(s.names) for _at, _thread, s in changes]}
""",
		ignoring=("logErrors",),
	)
	assert result.value == {
		"first": ["evdev", "pc105", "us", "", ""],
		"changes": [["evdev", "pc105", "pl", "", ""]],
	}
	assert moduleRecords(result).count("Keyboard layout: naming the compositor's keymap failed") == 2


#: Left Alt and Left Shift pressed and released, as NVDA passes them on: grp:alt_shift_toggle's switch.
ALT_SHIFT = [(64, False), (50, False), (50, True), (64, True)]


@pytest.mark.rigSession("x11")
def test_swaysGroupIsPassedOnWhereItsFeedGivesLocaledsNames(tmp_path: Path):
	"""sway's feed falls back to localed's names, with sway's own group, where the registry knows no
	layout sway lists: a group sway reports is passed on, as the feed says it, and not held to the
	keys."""
	result = runModule(
		tmp_path,
		rf"""
from linuxPlatform.keys import swayLayout

names = ("evdev", "pc105", "pl,us", ",", "")
keymap, text = compositorKeymap(names)
base = LayoutSnapshot(names, group=0, source="localed")
sway = stubFeed(swayLayout.SwayLayoutFeed, base)
feed = waylandKeymap.WaylandKeymapFeed(desktopLayout._WithFallback("swayLayout", sway, None), None)
feed._keymapChanged(text.encode())
first = feed.start(onChange)
sway.onChange(base._replace(group=1))
for keycode, isUp in {ALT_SHIFT!r}:
	feed.notePassed(keycode, isUp)
time.sleep(0.5)
feed.stop()
result = {{
	"first": first.group,
	"changes": [[s.group, s.source] for _at, _thread, s in changes],
	"threads": feedThreads(),
}}
""",
	)
	assert result.value == {"first": 0, "changes": [[1, "localed"]], "threads": []}


@pytest.mark.rigSession("x11")
def test_gnomesLayoutStandsAfterItsFallbackToLocaled(tmp_path: Path):
	"""GNOME's feed gives localed's names while the input sources are empty, then GNOME's once they are
	filled in: a key passed on that switched the group in localed's keymap does not bring localed's
	names back."""
	result = runModule(
		tmp_path,
		rf"""
localed = LayoutSnapshot(("evdev", "pc105", "pl,us", ",", "grp:alt_shift_toggle"), source="localed")
gnome = stubFeed(desktopLayout.GnomeLayoutFeed, localed)
feed = waylandKeymap.WaylandKeymapFeed(gnome, None)
first = feed.start(onChange)
gnome.onChange(LayoutSnapshot(("evdev", "pc105", "de", "", ""), source="gnome"))
for keycode, isUp in {ALT_SHIFT!r}:
	feed.notePassed(keycode, isUp)
time.sleep(0.5)
feed.stop()
result = {{
	"changes": [[list(s.names), s.group, s.source] for _at, _thread, s in changes],
	"threads": feedThreads(),
}}
""",
	)
	assert result.value == {"changes": [[["evdev", "pc105", "de", "", ""], 0, "gnome"]], "threads": []}


@pytest.mark.rigSession("x11")
def test_feedsOfNamesAloneHaveTheirGroupFollowed(tmp_path: Path):
	"""localed's feed and gamescope's say no group, so the keys passed on lock it."""
	result = runModule(
		tmp_path,
		rf"""
from linuxPlatform.keys import gamescopeLayout

names = ("evdev", "pc105", "pl,us", ",", "grp:alt_shift_toggle")
result = {{}}
for kind in (desktopLayout.LocaledLayoutFeed, gamescopeLayout.GamescopeLayoutFeed):
	del changes[:]
	base = LayoutSnapshot(names, source="localed")
	feed = waylandKeymap.WaylandKeymapFeed(stubFeed(kind, base), None)
	feed.start(onChange)
	for keycode, isUp in {ALT_SHIFT!r}:
		feed.notePassed(keycode, isUp)
	deadline = time.monotonic() + 5
	while not changes and time.monotonic() < deadline:
		time.sleep(0.01)
	feed.stop()
	result[kind.__name__] = [s.group for _at, _thread, s in changes]
result["threads"] = feedThreads()
""",
	)
	assert result.value == {"LocaledLayoutFeed": [1], "GamescopeLayoutFeed": [1], "threads": []}


@pytest.mark.rigSession("x11")
def test_noCompositorNoFeed(tmp_path: Path):
	"""Told the session is Wayland with no compositor socket, or with pywayland missing, the module
	offers no feed, and desktopLayout goes on to the next."""
	result = runModule(
		tmp_path,
		r"""
import sys
first = waylandKeymap.create(None)
os.environ["WAYLAND_DISPLAY"] = os.path.join(os.environ["XDG_RUNTIME_DIR"], "no-such-socket")
second = waylandKeymap.create(None)
result = [first, second]
""",
		env={"LINDA_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": None},
	)
	assert result.value == [None, None]
	assert moduleRecords(result).count("Keyboard layout: no compositor socket to read its keymap from") == 2


# The feed, against the rig's compositors.


def compositorDump() -> list[str]:
	"""The keymap the compositor gives a client's keyboard, as tests/linux/waylandKeymapDump.py prints it."""
	dumped = subprocess.run(
		[sys.executable, str(harness.HERE / "waylandKeymapDump.py")],
		capture_output=True,
		text=True,
		timeout=30,
		check=True,
	)
	return dumped.stdout.splitlines()


def rigKeymapText() -> str:
	keymap, _state = waylandKeyboard._keymap()
	return keymap.get_as_string()


class MutterKeymap:
	"""A remote desktop session of the test's own, through which it sets the keymap Mutter compiles, as
	gnome-shell sets the one it builds from the input sources."""

	def __init__(self) -> None:
		from gi.repository import Gio, GLib

		self._gio, self._glib = Gio, GLib
		self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
		(self._session,) = self._call(
			"/org/gnome/Mutter/RemoteDesktop", waylandKeyboard.REMOTE_DESKTOP, "CreateSession", reply="(o)"
		).unpack()
		self._interface = waylandKeyboard.REMOTE_DESKTOP + ".Session"
		self._call(self._session, self._interface, "Start")

	def _call(self, objectPath, interface, method, args=None, reply=None):
		return self._bus.call_sync(
			waylandKeyboard.REMOTE_DESKTOP,
			objectPath,
			interface,
			method,
			args,
			self._glib.VariantType(reply) if reply else None,
			self._gio.DBusCallFlags.NONE,
			5000,
			None,
		)

	def set(self, text: str, layoutIndex: int = 0) -> None:
		Gio, GLib = self._gio, self._glib
		fd = waylandKeyboard._keymapFile(text)
		fds = Gio.UnixFDList.new()
		index = fds.append(fd)
		os.close(fd)
		options = {
			"keymap-type": GLib.Variant("u", waylandKeyboard.KEYMAP_TYPE_XKB),
			"xkb-keymap-format": GLib.Variant("u", waylandKeyboard.XKB_KEYMAP_FORMAT_TEXT_V1),
			"xkb-keymap": GLib.Variant("h", index),
			"xkb-keymap-layout-index": GLib.Variant("u", layoutIndex),
		}
		self._bus.call_with_unix_fd_list_sync(
			waylandKeyboard.REMOTE_DESKTOP,
			self._session,
			self._interface,
			"SetKeymap",
			GLib.Variant("(a{sv})", (options,)),
			None,
			Gio.DBusCallFlags.NONE,
			5000,
			fds,
			None,
		)

	def close(self) -> None:
		try:
			# The rig's keyboard types in pl for every later test.
			self.set(rigKeymapText())
		finally:
			self._call(self._session, self._interface, "Stop")


@contextmanager
def mutterKeymap(names: tuple[str, ...], layoutIndex: int) -> Iterator[MutterKeymap]:
	from xkbcommon import xkb

	keymap = MutterKeymap()
	try:
		keymap.set(xkb.Context().keymap_new_from_names(*names).get_as_string(), layoutIndex)
		time.sleep(0.3)
		yield keymap
	finally:
		keymap.close()


#: GNOME's feed in the child, on the rig's memory GSettings backend, with sources pl and us.
GNOME_CHILD = r"""
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

inputSources = Gio.Settings.new("org.gnome.desktop.input-sources")
inputSources.set_value("sources", GLib.Variant("a(ss)", [("xkb", "pl"), ("xkb", "us")]))
inputSources.set_value("mru-sources", GLib.Variant("a(ss)", [("xkb", "us"), ("xkb", "pl")]))
inputSources.set_value("xkb-options", GLib.Variant("as", [OPTIONS]))
feed = waylandKeymap.create("GNOME")
text = waylandKeymapDump.readKeymap(5)
first = feed.start(onChange)
result = {"first": plain(first), "firstFollows": follows(text, first), "type": type(feed).__name__}
# Super+Space to Polish, as GNOME's shell writes it.
inputSources.set_value("mru-sources", GLib.Variant("a(ss)", [("xkb", "pl"), ("xkb", "us")]))
deadline = time.monotonic() + 5
while not changes and time.monotonic() < deadline:
	time.sleep(0.02)
feed.stop()
result["changes"] = [[plain(s), follows(text, s), thread] for _t, thread, s in changes]
result["threads"] = feedThreads()
"""


@pytest.mark.rigSession("mutter")
def test_gnomesKeymapUnderMutter(tmp_path: Path):
	"""Mutter given the keymap gnome-shell compiles for Polish and US English with US English in use:
	the feed gives GNOME's own layout in use, named from Mutter's keymap, and follows Super+Space."""
	names = gnomeNames("pl,us")
	with mutterKeymap(names, layoutIndex=1):
		dumped = compositorDump()
		result = runModule(
			tmp_path,
			GNOME_CHILD.replace("OPTIONS", repr(GNOME_OPTIONS)),
			env={"XDG_CURRENT_DESKTOP": "GNOME"},
		)
	value = result.value
	print(f"{harness.rigSession()}: Mutter's layouts {dumped[0]!r}, feed {value}")
	assert dumped == describedNames(names), "Mutter does not give clients the keymap it was set"
	assert value["type"] == "WaylandKeymapFeed"
	assert value["first"][:2] == [list(names), 1]
	assert value["first"][4] == "gnome"
	assert value["firstFollows"] == {"described": True, "tables": True}
	assert value["changes"] == [
		[[list(names), 0, *value["first"][2:]], {"described": True, "tables": True}, "lindaKeyboardLayout"]
	]
	assert value["threads"] == []
	records = moduleRecords(result)
	assert "Keyboard layout: named from the compositor's keymap: pl,us, in use us" in records


@pytest.mark.rigSession("wayland")
def test_withoutPywaylandTheDesktopsFeedIsTaken(tmp_path: Path):
	"""A build without pywayland, which meson.build allows: the module offers no feed, and the desktop's
	own is taken as it was before the module was there."""
	result = runModule(
		tmp_path,
		r"""
import sys
from linuxPlatform.keys import desktopLayout

sys.modules["pywayland.client"] = None
feed = desktopLayout.create(None)
first = feed.start(onChange)
feed.stop()
result = [type(feed).__name__, waylandKeymap.create(None), plain(first)]
""",
		env={"XDG_CURRENT_DESKTOP": None, "XKB_DEFAULT_LAYOUT": "pl"},
	)
	kind, offered, first = result.value
	assert offered is None
	# sway's own feed under sway, the environment's under Mutter.
	assert kind == ("_WithFallback" if harness.rigSession() == "sway" else "LocaledLayoutFeed")
	assert first[0][2] == "pl"
	records = moduleRecords(result)
	assert (
		records.count("Keyboard layout: pywayland is not installed, so the compositor's keymap is not read")
		== 2
	)


@pytest.mark.rigSession("wayland")
def test_theUSGuessGivesWayToTheCompositorsLayout(tmp_path: Path):
	"""With nothing to say the layout, the environment's feed guesses US English and says so; the
	compositor's keymap, the rig's pl, names it, and there is nothing to say."""
	result = runModule(
		tmp_path,
		r"""
feed = waylandKeymap.create(None)
first = feed.start(onChange)
feed.stop()
result = {"first": plain(first), "follows": follows(waylandKeymapDump.readKeymap(5), first)}
""",
		env={"XDG_CURRENT_DESKTOP": None, "XKB_DEFAULT_LAYOUT": None, "SWAYSOCK": None},
	)
	first = result.value["first"]
	assert first[0] == ["evdev", "pc105", "pl", "", ""]
	assert first[4] == "environment"
	assert first[6] is None
	assert result.value["follows"] == {"described": True, "tables": True}
