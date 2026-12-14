"""Linda with linda-keyd running, in one boot, the desktop having set the core keyboard's repeat and
turned sticky keys on before Linda starts:

- Linda says in its log that keys come from the kernel, and how long after its start that was.
- The helper's virtual keyboard has the repeat, sticky keys and the rest of AccessX as the desktop set
  them on the core keyboard: before Linda started, which the virtual keyboard, coming later, would not
  have from the X server, and again while it runs; a key held on a keyboard the helper holds then
  repeats at the desktop's pace.
- On the kernel route the Linda key with T reads the title and never reaches the program, and typing
  reaches the program through the virtual keyboard. With a menu open, the Linda key with T is spoken
  and the menu never has it, and Escape, passed on, closes the menu.
- With the helper stopped Linda reads X and the Linda key is still its own, and while the helper comes
  back up under a running Linda it is Linda's throughout.
- The X route's leak through a grab, ended by the kernel route: a program that has taken the keyboard
  for itself, as a password prompt does, never has the Linda key with T on the kernel route; the same
  grab on the X route, with the helper stopped, still leaks, and is recorded as the expected failure
  it is there. This comes last, as the grab would take the keys of everything after it.
"""

import itertools
import json
import shlex
from typing import TYPE_CHECKING

from ground import GROUND, KERNEL_ROUTE, VIRTIO_KEYBOARD, VIRTUAL_KEYBOARD, WINDOW_TITLE, X_ROUTE

if TYPE_CHECKING:
	from ground import FakeKeyboard, Ground, Mark

UHID = "Ground uhid keyboard"
GRABBER = "Grabbing window"
CHORD_KEYS = ("KEY_INSERT", "KEY_T")
#: Longer than NVDA's double press, after which a second Linda key with T spells the title.
APART = 0.8
CONTROLS = f"{GROUND}/controls.py"
#: Run in the session with the ground tools' Python: "read" prints each keyboard's repeat delay and
#: interval and whether sticky keys are on, by device name; "set DELAY INTERVAL STICKY" sets the core
#: keyboard's repeat and turns sticky keys on or off, as a desktop does.
CONTROLS_SCRIPT = r"""
import json, sys
from Xlib import display
from Xlib.ext import xinput
from Xlib.protocol import rq


class GetControls(rq.ReplyRequest):
	_request = rq.Struct(rq.Card8("opcode"), rq.Opcode(6), rq.RequestLength(), rq.Card16("deviceSpec"), rq.Pad(2))
	_reply = rq.Struct(
		rq.ReplyCode(), rq.Card8("deviceID"), rq.Card16("sequence_number"), rq.ReplyLength(),
		rq.Card8("mkDfltBtn"), rq.Card8("numGroups"), rq.Card8("groupsWrap"), rq.Card8("internalMods"),
		rq.Card8("ignoreLockMods"), rq.Card8("internalRealMods"), rq.Card8("ignoreLockRealMods"), rq.Pad(1),
		rq.Card16("internalVMods"), rq.Card16("ignoreLockVMods"), rq.Card16("repeatDelay"),
		rq.Card16("repeatInterval"), rq.Card16("slowKeysDelay"), rq.Card16("debounceDelay"),
		rq.Card16("mkDelay"), rq.Card16("mkInterval"), rq.Card16("mkTimeToMax"), rq.Card16("mkMaxSpeed"),
		rq.Int16("mkCurve"), rq.Card16("axOptions"), rq.Card16("axTimeout"), rq.Card16("axtOptsMask"),
		rq.Card16("axtOptsValues"), rq.Pad(2), rq.Card32("axtCtrlsMask"), rq.Card32("axtCtrlsValues"),
		rq.Card32("enabledCtrls"), rq.FixedBinary("perKeyRepeat", 32),
	)


class SetControls(rq.Request):
	_request = rq.Struct(
		rq.Card8("opcode"), rq.Opcode(7), rq.RequestLength(), rq.Card16("deviceSpec"),
		rq.Card8("affectInternalRealMods"), rq.Card8("internalRealMods"), rq.Card8("affectIgnoreLockRealMods"),
		rq.Card8("ignoreLockRealMods"), rq.Card16("affectInternalVirtualMods"), rq.Card16("internalVirtualMods"),
		rq.Card16("affectIgnoreLockVirtualMods"), rq.Card16("ignoreLockVirtualMods"), rq.Card8("mouseKeysDfltBtn"),
		rq.Card8("groupsWrap"), rq.Card16("accessXOptions"), rq.Pad(2), rq.Card32("affectEnabledControls"),
		rq.Card32("enabledControls"), rq.Card32("changeControls"), rq.Card16("repeatDelay"),
		rq.Card16("repeatInterval"), rq.Card16("slowKeysDelay"), rq.Card16("debounceDelay"),
		rq.Card16("mouseKeysDelay"), rq.Card16("mouseKeysInterval"), rq.Card16("mouseKeysTimeToMax"),
		rq.Card16("mouseKeysMaxSpeed"), rq.Int16("mouseKeysCurve"), rq.Card16("accessXTimeout"),
		rq.Card32("accessXTimeoutMask"), rq.Card32("accessXTimeoutValues"), rq.Card16("accessXTimeoutOptionsMask"),
		rq.Card16("accessXTimeoutOptionsValues"), rq.FixedBinary("perKeyRepeat", 32),
	)


d = display.Display()
info = d.query_extension("XKEYBOARD")
op = info.major_opcode
# UseExtension
class Use(rq.ReplyRequest):
	_request = rq.Struct(rq.Card8("opcode"), rq.Opcode(0), rq.RequestLength(), rq.Card16("wantedMajor"), rq.Card16("wantedMinor"))
	_reply = rq.Struct(rq.ReplyCode(), rq.Bool("supported"), rq.Card16("sequence_number"), rq.ReplyLength(), rq.Card16("serverMajor"), rq.Card16("serverMinor"), rq.Pad(20))
Use(display=d.display, opcode=op, wantedMajor=1, wantedMinor=0)
if sys.argv[1] == "set":
	delay, interval, sticky = int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
	cur = GetControls(display=d.display, opcode=op, deviceSpec=0x100)
	SetControls(
		display=d.display, opcode=op, deviceSpec=0x100, affectInternalRealMods=0, internalRealMods=0,
		affectIgnoreLockRealMods=0, ignoreLockRealMods=0, affectInternalVirtualMods=0, internalVirtualMods=0,
		affectIgnoreLockVirtualMods=0, ignoreLockVirtualMods=0, mouseKeysDfltBtn=cur.mkDfltBtn,
		groupsWrap=cur.groupsWrap, accessXOptions=cur.axOptions, affectEnabledControls=8,
		enabledControls=8 if sticky else 0, changeControls=1 | (1 << 31), repeatDelay=delay,
		repeatInterval=interval, slowKeysDelay=cur.slowKeysDelay, debounceDelay=cur.debounceDelay,
		mouseKeysDelay=cur.mkDelay, mouseKeysInterval=cur.mkInterval, mouseKeysTimeToMax=cur.mkTimeToMax,
		mouseKeysMaxSpeed=cur.mkMaxSpeed, mouseKeysCurve=cur.mkCurve, accessXTimeout=cur.axTimeout,
		accessXTimeoutMask=cur.axtCtrlsMask, accessXTimeoutValues=cur.axtCtrlsValues,
		accessXTimeoutOptionsMask=cur.axtOptsMask, accessXTimeoutOptionsValues=cur.axtOptsValues,
		perKeyRepeat=cur.perKeyRepeat,
	)
	d.sync()
	print("set")
else:
	found = {}
	for dev in d.xinput_query_device(xinput.AllDevices).devices:
		if dev.use in (xinput.MasterKeyboard, xinput.SlaveKeyboard):
			c = GetControls(display=d.display, opcode=op, deviceSpec=dev.deviceid)
			found[str(dev.name)] = [c.repeatDelay, c.repeatInterval, bool(c.enabledCtrls & 8)]
	print(json.dumps(found))
"""
WITH_TOOLS_PYTHON = (
	'tool=$(readlink -f "$(command -v ground-keyboard)"); '
	'python=$(cat "$tool" "$(dirname "$tool")/.ground-keyboard-wrapped" 2>/dev/null | tr "\\000" "\\n" '
	"| grep -o '/nix/store/[a-z0-9]*-python3[^/]*/bin/python3[.0-9]*' | head -1); "
	'exec "$python" "$@"'
)


def reached(ground: "Ground", mark: "Mark") -> list[dict]:
	"""The Linda key's and T's records at the test windows after mark."""
	return [r for r in ground.keys("app", mark) if r["key"] in CHORD_KEYS]


def titles(ground: "Ground", mark: "Mark") -> int:
	return sum(text == WINDOW_TITLE for _t, text in ground.speech(mark))


def controls(ground: "Ground", *args: str) -> str:
	ran = ground.run(["sh", "-c", WITH_TOOLS_PYTHON, "controls", CONTROLS, *args])
	assert ran.returncode == 0, ran
	return ran.stdout


def held(ground: "Ground", keyboard: "FakeKeyboard") -> list[float]:
	"""Hold A for a second and a half: the gaps between the presses the window had."""
	mark = ground.mark()
	keyboard.run({"press": "KEY_A"}, {"sleep": 1.5}, {"release": "KEY_A"})
	ground.settle(0.5)
	presses = [r["t"] for r in ground.keys("app", mark) if r["key"] == "KEY_A" and r["value"] == 1]
	return [round(later - earlier, 3) for earlier, later in itertools.pairwise(presses)]


def menuShown(ground: "Ground", mark: "Mark | None" = None) -> bool:
	return any(r["kind"] == "menu" and r["change"] == "shown" for r in ground.records("app", mark))


def menuHidden(ground: "Ground", mark: "Mark | None" = None) -> bool:
	return any(r["kind"] == "menu" and r["change"] == "hidden" for r in ground.records("app", mark))


def startedRoute(ground: "Ground") -> None:
	with ground.subtest("Linda's log says keys come from the kernel, and when"):
		kernelAt, record = ground.waitForLindaLog(KERNEL_ROUTE, timeout=30)
		assert "linda-keyd admitted NVDA" in record, record
		startAt = ground.lindaLogRecords("Starting NVDA version")[0][0]
		xAt, xRecord = ground.lindaLogRecords(X_ROUTE)[0]
		assert "until linda-keyd holds the keyboard" in xRecord, xRecord
		ground.machine.log(
			f"Linda read keys from X {xAt - startAt:.3f} s after its start, and from the kernel "
			f"{kernelAt - startAt:.3f} s after it, {kernelAt - xAt:.3f} s after the X route"
		)


def virtualControls(ground: "Ground", keyboard: "FakeKeyboard") -> None:
	ground.settle(1)

	with ground.subtest("the virtual keyboard has the controls the desktop set before Linda started"):
		found = json.loads(controls(ground, "read"))
		ground.machine.log(f"each keyboard's repeat delay, interval and sticky keys: {found}")
		assert found[VIRTUAL_KEYBOARD] == found["Virtual core keyboard"] == [300, 20, True], found

	with ground.subtest("a held key repeats at the desktop's pace"):
		# Sticky keys off again, which the rest of the case types with.
		controls(ground, "set", "400", "30", "0")
		ground.settle(0.5)
		found = json.loads(controls(ground, "read"))
		assert found[VIRTUAL_KEYBOARD] == [400, 30, False], found
		gaps = held(ground, keyboard)
		ground.machine.log(f"A held: the gaps between its presses {gaps}")
		assert gaps and 0.35 <= gaps[0] <= 0.5, gaps
		assert all(0.02 <= gap <= 0.06 for gap in gaps[1:]), gaps


def kernelRoute(ground: "Ground", keyboard: "FakeKeyboard") -> None:
	with ground.subtest("on the kernel route the Linda key with T is Linda's alone"):
		for name, press in (
			(UHID, lambda: keyboard.chord(*CHORD_KEYS)),
			(VIRTIO_KEYBOARD, lambda: ground.press("insert-t")),
		):
			mark = ground.mark()
			press()
			ground.expect(WINDOW_TITLE, since=mark)
			ground.settle(0.5)
			assert not reached(ground, mark), (name, reached(ground, mark))
			# Kept in the kernel: neither the X server nor any reader of the keyboards had it.
			for source in ("evdev", "x"):
				chord = [r for r in ground.keys(source, mark) if r["key"] in CHORD_KEYS]
				assert not chord, (name, source, chord)
			ground.settle(APART)

	with ground.subtest("typing on the kernel route reaches the program through the virtual keyboard"):
		mark = ground.mark()
		keyboard.tap("KEY_A", "KEY_B")
		typed = [("KEY_A", 1), ("KEY_A", 0), ("KEY_B", 1), ("KEY_B", 0)]
		ground.waitForKeys("x", typed, mark, device=VIRTUAL_KEYBOARD)
		app = ground.waitForKeys("app", typed, mark)
		assert [r["keyval"] for r in app if r["value"] == 1] == ["a", "b"], app
		ground.expect("a", "b", since=mark)


def menu(ground: "Ground", keyboard: "FakeKeyboard") -> None:
	with ground.subtest("F10 opens the File menu"):
		mark = ground.mark()
		ground.press("f10")
		ground.waitFor(lambda: menuShown(ground, mark), "the File menu to be shown")
		ground.expect("File\N{HORIZONTAL ELLIPSIS}", since=mark)

	with ground.subtest("in the open menu the Linda key with T is spoken and the menu never has it"):
		for name, press in (
			(VIRTIO_KEYBOARD, lambda: ground.press("insert-t")),
			(UHID, lambda: keyboard.chord(*CHORD_KEYS)),
		):
			mark = ground.mark()
			press()
			ground.expect(f"{WINDOW_TITLE}\N{HORIZONTAL ELLIPSIS}", since=mark)
			ground.settle(1)
			assert not reached(ground, mark), (name, reached(ground, mark))
			for source in ("evdev", "x"):
				chord = [r for r in ground.keys(source, mark) if r["key"] in CHORD_KEYS]
				assert not chord, (name, source, chord)
			assert menuShown(ground) and not menuHidden(ground)
			ground.settle(APART)

	with ground.subtest("Escape, passed on, closes the menu"):
		mark = ground.mark()
		ground.press("esc")
		ground.waitFor(lambda: menuHidden(ground, mark), "the File menu to be hidden")


def helperGoesAndComes(ground: "Ground", keyboard: "FakeKeyboard") -> None:
	with ground.subtest("with the helper stopped, Linda reads X and the Linda key is still its own"):
		ground.settle(APART)
		ground.shell("systemctl stop linda-keyd.service")
		ground.waitForLindaLog(X_ROUTE, count=2, timeout=10)
		mark = ground.mark()
		keyboard.chord(*CHORD_KEYS)
		ground.expect(WINDOW_TITLE, since=mark)
		ground.waitForKeys(
			"x", [("KEY_INSERT", 1), ("KEY_T", 1), ("KEY_T", 0), ("KEY_INSERT", 0)], mark, device=UHID
		)
		ground.settle(0.5)
		assert not reached(ground, mark), reached(ground, mark)
		ground.settle(APART)

	with ground.subtest("while the helper comes back, the Linda key with T is Linda's throughout"):
		mark = ground.mark()
		ground.shell("systemctl start linda-keyd.service")
		presses = 0
		after = 0
		while after < 3:
			switched = len(ground.lindaLogRecords(KERNEL_ROUTE)) >= 2
			keyboard.chord(*CHORD_KEYS)
			presses += 1
			ground.waitFor(lambda want=presses: titles(ground, mark) >= want, f"title number {presses}", 10)
			assert not reached(ground, mark), (presses, reached(ground, mark))
			after += switched
			assert presses < 40, "Linda did not move to the kernel route within 30 s of the helper's start"
			ground.settle(APART)
		ground.settle(0.5)
		assert titles(ground, mark) == presses, (presses, ground.speech(mark))
		assert not reached(ground, mark), reached(ground, mark)
		ground.machine.log(
			f"{presses} presses of the Linda key with T over the change, {presses - after} of them before Linda "
			"logged the kernel route, every one Linda's"
		)


def grab(ground: "Ground", keyboard: "FakeKeyboard") -> None:
	ground.openWindow(GRABBER, name="grabber", grab=True)

	with ground.subtest("a program holding the keyboard never has the Linda key with T"):
		ground.settle(APART)
		mark = ground.mark()
		keyboard.chord(*CHORD_KEYS)
		ground.expect(f"{GRABBER}\N{HORIZONTAL ELLIPSIS}", since=mark)
		ground.settle(1)
		assert not reached(ground, mark), reached(ground, mark)
		# The grab is real: a key Linda passes on comes to the grabbing window.
		mark = ground.mark()
		keyboard.tap("KEY_G")
		app = ground.waitForKeys("app", [("KEY_G", 1), ("KEY_G", 0)], mark)
		assert {r["window"] for r in app} == {GRABBER}, app

	with ground.subtest("the same grab on the X route, with the helper stopped"):
		routes = len(ground.lindaLogRecords(X_ROUTE))
		ground.shell("systemctl stop linda-keyd.service")
		ground.waitForLindaLog(X_ROUTE, count=routes + 1)
		ground.settle(APART)
		mark = ground.mark()
		keyboard.chord(*CHORD_KEYS)
		ground.expect(f"{GRABBER}\N{HORIZONTAL ELLIPSIS}", since=mark)
		ground.settle(1)
		with ground.expectedFailure("on the X route Linda's key reaches a program that holds the keyboard"):
			assert not reached(ground, mark), (
				f"the grabbing window had Linda's chord: {reached(ground, mark)}"
			)


def run(ground: "Ground") -> None:
	ground.openWindow()
	ground.waitForHelper()
	keyboard = ground.uhidKeyboard(UHID)
	ground.machine.succeed(f"echo {shlex.quote(CONTROLS_SCRIPT)} > {CONTROLS}", f"chmod 644 {CONTROLS}")
	controls(ground, "set", "300", "20", "1")
	ground.startLinda()
	startedRoute(ground)
	virtualControls(ground, keyboard)
	kernelRoute(ground, keyboard)
	menu(ground, keyboard)
	helperGoesAndComes(ground, keyboard)
	grab(ground, keyboard)
