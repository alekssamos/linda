"""Linda's acceptance in a Wayland guest with the real helper: what the cases wlGnomeLinda and
wlPlasmaLinda check of a Linda started in the session as a user starts it, with linda-keyd holding a
uhid keyboard, and experiment E8, which rides on the same boot.

A Wayland guest has no layer that sees every key. That a key Linda keeps reaches nobody is shown by
three records all lacking it: the test window's, the evdev recorder's of "Linda virtual keyboard",
through which everything Linda passes goes out, and the evdev recorder's of the uhid keyboard itself,
which no reader has while the helper grabs it. Lights are the kernel's, as the uhid keyboard records
what it is told to light.

The file has two halves. On the host the cases use what is defined here. In the guest, as
ground-linda-acceptance, which cases/wlGnomeLinda.nix installs with the paths it needs in the
environment:

	lindaAcceptance.py xsockets PID
	lindaAcceptance.py pointer-keyboard NAME
	lindaAcceptance.py listen OUT

xsockets runs as root and prints, as JSON, the Unix sockets of process PID and its descendants and
those of them whose peer is a socket an X server listens on (a name under /tmp/.X11-unix, abstract or
not), with the processes that do hold X connections counted by name for the log. pointer-keyboard
runs as root and makes, through uhid, a keyboard whose one HID application also carries relative
axes and buttons, as a keyboard with a pointing stick has, which the helper leaves alone as a
pointer; it is then served as guest/fakeKeyboard.py serves its own, so Ground's FakeKeyboard drives
it. listen runs in the session and writes each window:activate and window:deactivate it hears on a
connection of its own to OUT, one JSON object a line, stamped as it was handed the event, on the
guest's CLOCK_MONOTONIC.
"""

import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import time
from types import ModuleType
from typing import TYPE_CHECKING

if __name__ != "__main__":
	from ground import (
		PREFIX_MARK,
		VIRTUAL_KEYBOARD,
		WINDOW_TITLE,
		FakeKeyboard,
		Mark,
		unitName,
	)

if TYPE_CHECKING:
	from ground import Ground

TOOL = "ground-linda-acceptance"
UHID = "Ground uhid keyboard"
CHORD_KEYS = ("KEY_INSERT", "KEY_T")
#: Longer than NVDA's double press, after which a second chord is a new one.
APART = 0.8
#: Seconds to listen for speech that must come once and not twice.
ONCE = 2.0
#: Typed into a program and looked for in every log: nothing typed is ever written to one.
MARKER = "kqzmxjwv"

#: What Linda says, as the synthesizer is given it: the source's NVDA is spoken as Linda. A text ending
#: in PREFIX_MARK need only start a speak record.
NO_HELPER = "Linda cannot take keys in this Wayland session until linda-keyd runs\N{HORIZONTAL ELLIPSIS}"
HAS_KEYBOARD = "Linda has the keyboard"
HINT = "If typing stops reaching programs, hold Backspace, Escape and Enter together."
#: What Linda logs when linda-keyd's light probe shows the desktop reads its keyboard, which comes before
#: Linda takes the keyboard and so before the hint would be said.
PROBE_PROVED = "Keys NVDA passes on reach the desktop: the desktop wrote the lights of linda-keyd's keyboard"


def hintsExpected(ground) -> int:
	"""How often the rescue hint is said at a first take of the keyboard: once, unless the helper's light
	probe has proved the keyboard, as it does wherever the desktop writes a new keyboard's lights."""
	return 0 if ground.lindaLogRecords(PROBE_PROVED) else 1


LOST = "Linda has lost the keyboard and takes it again as soon as linda-keyd lets it."
LET_GO = "Linda has let go of the keyboard and has no keys now.\N{HORIZONTAL ELLIPSIS}"
UNHEARD = "Linda cannot hear one of the keyboards, so its keys reach programs without Linda."
#: What Linda logs on the Wayland route with no helper holding the keyboard.
WITHOUT_KEYS = "NVDA has no keys in this Wayland session"
LAYOUT_LOG = "Keyboard layout from gnome: "
#: Where the linda that Alt+F2 starts writes its process number, in ground's LINDA_DIRECTORY, as
#: cases/wlGnomeLinda.nix has it.
STARTED_FROM_PATH = "/tmp/ground/linda/startedFromPath.pid"
#: The kernel's light bit of Caps Lock, as a uhid keyboard records its lights.
CAPS_LIGHT = 1 << 1
#: An NVDA log record at ERROR or above, as tests/linux/harness.py finds them.
ERROR_RECORD = re.compile(r"^(?:ERROR|CRITICAL) - .*$", re.MULTILINE)
#: What listen writes, in ground's GROUND.
WINDOW_EVENTS = "/tmp/ground/windowEvents.jsonl"


def matches(expected: str, spoken: str) -> bool:
	if expected.endswith(PREFIX_MARK):
		return spoken.startswith(expected[: -len(PREFIX_MARK)])
	return spoken == expected


def said(ground: "Ground", since: "Mark") -> list[str]:
	return [text for _t, text in ground.speech(since)]


def saidCount(ground: "Ground", since: "Mark", expected: str) -> int:
	return sum(matches(expected, text) for text in said(ground, since))


def saidOnce(ground: "Ground", since: "Mark", expected: str, timeout: float = 10) -> float:
	"""Wait until Linda says expected, then for ONCE more seconds, and fail unless it said it once;
	answers when it was said."""
	at = ground.waitForSpeech(expected, since, timeout)
	ground.settle(ONCE)
	count = saidCount(ground, since, expected)
	assert count == 1, f"Linda said {expected!r} {count} times: {said(ground, since)}"
	return at


def assertKept(ground: "Ground", since: "Mark", keys: tuple[str, ...], keyboard: str = UHID) -> None:
	"""None of keys reached the test windows, went out through the virtual keyboard, or came to a
	reader of the keyboard they were typed on."""
	for source, device in (
		("app", None),
		("app4", None),
		("evdev", VIRTUAL_KEYBOARD),
		("evdev", keyboard),
	):
		reached = [
			(r["key"], r["value"]) for r in ground.keys(source, since, device=device) if r["key"] in keys
		]
		assert not reached, f"{source} {device or ''} had {reached}"


def lindaKeyWorks(ground: "Ground", keyboard: "FakeKeyboard", nvdaKey: str = "KEY_INSERT") -> "Mark":
	"""The Linda key with T reads the window's title, and neither key reaches anything."""
	ground.settle(APART)
	mark = ground.mark()
	keyboard.chord(nvdaKey, "KEY_T")
	ground.waitForSpeech(WINDOW_TITLE, mark)
	ground.settle(0.5)
	assertKept(ground, mark, (nvdaKey, "KEY_T"), keyboard.name)
	return mark


def typedThrough(
	ground: "Ground",
	keyboard: "FakeKeyboard",
	key: str,
	keyval: str,
	*,
	through: str | None = None,
	echo: str | None = None,
	log: str = "app",
) -> list[dict]:
	"""A key typed reaches the program as keyval by way of the device through, the virtual keyboard by
	default, and with echo Linda says it."""
	through = through or VIRTUAL_KEYBOARD
	mark = ground.mark()
	keyboard.tap(key)
	expected = [(key, 1), (key, 0)]
	ground.waitForKeys("evdev", expected, mark, device=through)
	app = ground.waitForKeys(log, expected, mark)
	assert app[0]["keyval"] == keyval, app
	if echo is not None:
		ground.waitForSpeech(echo, mark)
	return app


def lindaPid(ground: "Ground") -> int:
	"""The process the session runner started as Linda."""
	return ground.session({"op": "status", "name": "linda"})["pid"]


def processRunning(ground: "Ground", pid: int) -> bool:
	return ground.machine.execute(f"test -d /proc/{pid} && ! grep -q '^State:.*Z' /proc/{pid}/status")[0] == 0


def xSockets(ground: "Ground", pid: int) -> dict:
	return json.loads(ground.shell(f"{TOOL} xsockets {pid}"))


def assertNoXConnection(ground: "Ground", pid: int, when: str) -> dict:
	"""Experiment E8: Linda's processes hold no connection to an X socket, though Xwayland runs."""
	found = xSockets(ground, pid)
	ground.machine.log(
		f"E8 {when}: Linda's processes {found['pids']} hold {found['sockets']} Unix sockets, "
		f"{len(found['toX'])} to an X server; the X server's clients by name: {found['xClients']}"
	)
	assert found["sockets"], found
	assert not found["toX"], found
	return found


def gsettings(ground: "Ground", *arguments: str) -> str:
	answer = ground.run(["gsettings", *arguments])
	assert answer.returncode == 0, answer
	return answer.stdout.strip()


def layoutChanges(ground: "Ground", layout: str) -> int:
	return len(ground.lindaLogRecords(f"{LAYOUT_LOG}{layout}\n"))


def gestureName(ground: "Ground", keyboard: "FakeKeyboard", *chord: str) -> list[str]:
	"""What input help says for chord, which reaches no program."""
	ground.settle(APART)
	mark = ground.mark()
	keyboard.chord("KEY_INSERT", "KEY_1")
	ground.waitForSpeech("input help on\N{HORIZONTAL ELLIPSIS}", mark)
	ground.settle(APART)
	mark = ground.mark()
	keyboard.chord(*chord)
	ground.waitFor(lambda: ground.speech(mark), f"input help to name {chord}")
	ground.settle(0.5)
	name = said(ground, mark)
	assertKept(ground, mark, chord)
	ground.settle(APART)
	off = ground.mark()
	keyboard.chord("KEY_INSERT", "KEY_1")
	ground.waitForSpeech("input help off", off)
	return name


def pointerKeyboard(ground: "Ground", name: str) -> "FakeKeyboard":
	"""A uhid keyboard that is also a pointer, which the helper leaves alone."""
	ground.machine.succeed(
		f"systemd-run --collect --unit={unitName('ground-pointer-', name)} {TOOL} pointer-keyboard "
		+ shlex.quote(name)
	)
	return FakeKeyboard(ground, name, started=True)


def logErrors(text: str) -> list[str]:
	return ERROR_RECORD.findall(text)


def _letters(text: str) -> str:
	return "".join(c for c in text.casefold() if c.isalnum())


def _keyPerLine(text: str) -> str:
	"""The last one-character word of each line, a run of one taken once, as tests/linux/harness.py's
	marker check reads a log that wrote each key on a line of its own."""
	keys = []
	for line in text.splitlines():
		if re.match(r"^[A-Z_]+ - .+? \(\d\d:\d\d:\d\d\.\d{3}\) - .*:$", line):
			continue
		words = re.findall(r"[^\W_]+", line.casefold())
		if words and len(words[-1]) == 1:
			keys.append(words[-1])
	joined = "".join(keys)
	return "".join(c for i, c in enumerate(joined) if i == 0 or joined[i - 1] != c)


#: How speech.speak writes what it says at IO level, which --debug-logging takes in.
SPOKEN_LINE = "Speaking ["
#: How speakTypedCharacters writes each word typed, at IO level, once a character ends it.
TYPED_WORD_LINE = "typed word: "
#: A string item of a speak record, as Python's repr writes a str.
_STRING_ITEM = re.compile(r"'((?:[^'\\\n]|\\.)*)'|\"((?:[^\"\\\n]|\\.)*)\"")
#: The fault that the IO records above hold what was typed: typing echo speaks each typed character
#: as a speak record of its own, and inputHook's _TypedKeyMask masks only inputCore's "Input:" records.
TYPED_IN_IO = (
	"Linda's log at --debug-logging writes what was typed, in speech.speak's IO-level 'Speaking' records "
	"(each typed character's echo) and speakTypedCharacters' 'typed word' records, which "
	"inputHook._TypedKeyMask, masking only inputCore's 'Input:' records, does not cover"
)


def _spokenCharacters(text: str) -> str:
	"""The one-character string items of the speak records in turn, as typing echo writes a typed
	character in each."""
	characters = []
	for line in text.splitlines():
		if line.startswith(SPOKEN_LINE):
			characters += [s or d for s, d in _STRING_ITEM.findall(line) if len(s or d) == 1]
	return "".join(characters).casefold()


def holdingMarker(texts: dict[str, str]) -> list[str]:
	"""The names of the texts that hold MARKER, matched the three ways tests/linux/harness.py's
	textsHoldingMarker matches it, which the cases cannot import, and as typing echo's speak records
	write it, a character to a record, which harness.py does not see."""
	return [
		name
		for name, text in texts.items()
		if MARKER in text.casefold()
		or MARKER in _letters(text)
		or MARKER in _keyPerLine(text)
		or MARKER in _spokenCharacters(text)
	]


def withoutTypedInIo(text: str) -> str:
	"""text without the IO records of TYPED_IN_IO, to hold the rest of the log to the rule while that
	fault stands."""
	return "\n".join(
		line for line in text.splitlines() if not line.startswith((SPOKEN_LINE, TYPED_WORD_LINE))
	)


def logSize(ground: "Ground", path: str) -> int:
	return int(ground.shell(f"stat -c %s {shlex.quote(path)} 2>/dev/null || echo 0").strip())


def logSince(ground: "Ground", path: str, offset: int) -> str:
	return ground.shell(f"tail -c +{offset + 1} {shlex.quote(path)} 2>/dev/null || true")


def assertNotHolding(texts: dict[str, str]) -> None:
	holding = holdingMarker(texts)
	assert not holding, f"what the test typed is written in {', '.join(holding)}"


def assertLogClean(ground: "Ground", texts: dict[str, str]) -> None:
	"""Nothing in Linda's logs texts holds MARKER: beyond the IO records of TYPED_IN_IO, as must hold
	today, and with them, which fails until that fault is fixed."""
	assertNotHolding(
		{f"{name}, IO speech and typed words aside": withoutTypedInIo(t) for name, t in texts.items()}
	)
	with ground.expectedFailure(TYPED_IN_IO):
		assertNotHolding(texts)


def typedMarker(ground: "Ground", keyboard: "FakeKeyboard", log: str) -> None:
	"""Type MARKER into the program, and hold the log at path log, from just before it was typed to a
	second after, to assertLogClean: the window in which the keys go through Linda, before anything
	reads the field they went into back aloud. The helper's journal must not hold it at all."""
	offset = logSize(ground, log)
	mark = ground.mark()
	keys = [f"KEY_{c.upper()}" for c in MARKER]
	keyboard.tap(*keys)
	ground.waitForKeys("app", [(key, value) for key in keys for value in (1, 0)], mark)
	ground.settle(1)
	assertLogClean(ground, {"Linda's log as the marker was typed": logSince(ground, log, offset)})
	assertNotHolding({"linda-keyd's journal": "\n".join(m for _t, m in ground.helperLog(mark))})


def linesHoldingMarker(text: str) -> list[str]:
	return [line for line in text.splitlines() if MARKER in _letters(line)]


# Window events, by which wlPlasmaLinda times the activation of Linda's own windows.


def windowEvents(ground: "Ground", since: float) -> list[dict]:
	return [r for r in ground.readJsonLines(WINDOW_EVENTS) if r.get("t", 0) >= since]


def startListening(ground: "Ground") -> None:
	ground.shell(f"rm -f {WINDOW_EVENTS}")
	ground.start("windowEvents", [TOOL, "listen", WINDOW_EVENTS])
	ground.waitFor(
		lambda: any(r.get("kind") == "ready" for r in ground.readJsonLines(WINDOW_EVENTS)),
		"the window event listener",
		30,
	)


def written(records: list[dict], key: str, value: int) -> float:
	return next(r["t"] for r in records if r["key"] == key and r["value"] == value)


def activeTitle(ground: "Ground") -> str | None:
	window = ground.activeWindow()
	return window["title"] if window and not window.get("shell") else None


# The guest half.


def _load(name: str, path: str) -> ModuleType:
	spec = importlib.util.spec_from_file_location(name, path)
	module = importlib.util.module_from_spec(spec)
	sys.modules[name] = module
	spec.loader.exec_module(module)
	return module


def _descendants(root: int) -> list[int]:
	parents: dict[int, int] = {}
	for entry in os.listdir("/proc"):
		if not entry.isdigit():
			continue
		try:
			with open(f"/proc/{entry}/stat") as f:
				# The command name, in parentheses, may itself hold spaces and parentheses.
				parents[int(entry)] = int(f.read().rsplit(")", 1)[1].split()[1])
		except (OSError, IndexError, ValueError):
			continue
	found = [root]
	for pid in found:
		found += [child for child, parent in parents.items() if parent == pid and child not in found]
	return found


def _socketInodes(pid: int) -> set[int]:
	inodes = set()
	try:
		fds = os.listdir(f"/proc/{pid}/fd")
	except OSError:
		return inodes
	for fd in fds:
		try:
			target = os.readlink(f"/proc/{pid}/fd/{fd}")
		except OSError:
			continue
		if target.startswith("socket:["):
			inodes.add(int(target[8:-1]))
	return inodes


def _unixSockets() -> list[dict]:
	"""Every Unix socket as ss lists it: its address, its inode, its peer's inode and its holders."""
	text = subprocess.run(
		["ss", "-x", "-a", "-n", "-p", "-H"], capture_output=True, text=True, check=True
	).stdout
	sockets = []
	for line in text.splitlines():
		fields = line.split()
		if len(fields) < 8:
			continue
		try:
			inode, peer = int(fields[5]), int(fields[7])
		except ValueError:
			continue
		holders = re.findall(r'\("([^"]*)",pid=(\d+)', " ".join(fields[8:]))
		sockets.append(
			{
				"address": fields[4],
				"inode": inode,
				"peer": peer,
				"holders": [(name, int(pid)) for name, pid in holders],
			}
		)
	return sockets


def xsockets(root: int) -> dict:
	pids = _descendants(root)
	mine = {inode: pid for pid in pids for inode in _socketInodes(pid)}
	sockets = _unixSockets()
	address = {s["inode"]: s["address"] for s in sockets}
	toX = []
	for s in sockets:
		if s["inode"] in mine and ".X11-unix" in address.get(s["peer"], "") + s["address"]:
			toX.append({"pid": mine[s["inode"]], "inode": s["inode"], "peer": address.get(s["peer"])})
	byInode = {s["inode"]: s for s in sockets}
	xClients: dict[str, int] = {}
	for s in sockets:
		if ".X11-unix" in s["address"] and s["peer"] in byInode:
			for name, _pid in byInode[s["peer"]]["holders"]:
				xClients[name] = xClients.get(name, 0) + 1
	return {"pids": pids, "sockets": len(mine), "toX": toX, "xClients": xClients}


#: The HID boot keyboard of guest/fakeKeyboard.py, its application collection left open, then three
#: buttons and relative X and Y in a physical pointer collection, and the application closed.
POINTER_KEYBOARD_DESCRIPTOR = bytes.fromhex(
	"05010906a101050719e029e71500250175019508810295017508810195057501"
	"050819012905910295017503910195067508150025650507190029658100"
	"05010901a100"
	"050919012903150025017501950381027505950181010501093009311581257f750895028106"
	"c0c0"
)


def servePointerKeyboard(name: str) -> None:
	fake = _load("fakeKeyboard", os.environ["GROUND_FAKE_KEYBOARD"])
	fake.BOOT_KEYBOARD = POINTER_KEYBOARD_DESCRIPTOR

	class PointerKeyboard(fake.UhidKeyboard):
		def send(self, code: int, value: int) -> None:
			if code in fake.HID_MODIFIERS:
				bit = 1 << fake.HID_MODIFIERS.index(code)
				self.modifiers = self.modifiers | bit if value else self.modifiers & ~bit
			elif value and code not in self.down:
				self.down.append(code)
			elif not value and code in self.down:
				self.down.remove(code)
			usages = [fake.USAGES[c] for c in self.down] + [0] * (6 - len(self.down))
			# The keys, then no button and no movement.
			report = bytes([self.modifiers, 0, *usages, 0, 0, 0])
			os.write(self.fd, fake.struct.pack("<IH", fake.UHID_INPUT2, len(report)) + report)

	os.makedirs(fake.DIRECTORY, exist_ok=True)
	fake.serve(PointerKeyboard(name))


def listen(out: str) -> None:
	import gi

	gi.require_version("Atspi", "2.0")
	from gi.repository import Atspi, GLib

	stream = open(out, "a", buffering=1)  # noqa: SIM115

	def write(record: dict) -> None:
		stream.write(json.dumps(record) + "\n")

	def onEvent(event: Atspi.Event) -> None:
		t = time.monotonic()
		try:
			title = event.source.get_name()
			application = event.source.get_application().get_name()
		except GLib.Error:
			title, application = "?", "?"
		write({"t": t, "type": event.type, "title": title, "application": application})

	Atspi.init()
	listener = Atspi.EventListener.new(onEvent)
	for name in ("window:activate", "window:deactivate"):
		listener.register(name)
	write({"kind": "ready", "t": time.monotonic()})
	Atspi.event_main()


if __name__ == "__main__":
	command = sys.argv[1:2]
	if command == ["xsockets"] and len(sys.argv) == 3:
		print(json.dumps(xsockets(int(sys.argv[2]))))
	elif command == ["pointer-keyboard"] and len(sys.argv) == 3:
		servePointerKeyboard(sys.argv[2])
	elif command == ["listen"] and len(sys.argv) == 3:
		listen(sys.argv[2])
	else:
		sys.exit("usage: lindaAcceptance.py xsockets PID | pointer-keyboard NAME | listen OUT")
