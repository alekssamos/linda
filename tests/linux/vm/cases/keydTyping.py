"""Typing through the helper, FEATURE_TYPING granted, against the guest's own kernel: the power keys are
never typed; no typed press is taken by the kernel's SysRq handler, which the user's own key under Alt
and SysRq is seen to reach; and typing is refused after the emergency chord, and a typed key held down
is released by it. Where a typed key goes in line, how one typed to be decided is answered, and the
line's limit and the rate are engine/crates/keyd's unit tests'.
"""

from collections.abc import Iterable
from typing import TYPE_CHECKING

from ground import VIRTUAL_KEYBOARD

if TYPE_CHECKING:
	from ground import Ground, KeydClient

UHID = "Ground uhid keyboard"
#: FEATURE_TYPING, FEATURE_WAIT and TYPED_DEVICE in protocol.rs.
FEATURE_TYPING, FEATURE_WAIT = 1, 2
TYPED_DEVICE = 0xFFFFFFFF
#: KEY_POWER, KEY_SLEEP, KEY_SUSPEND, KEY_POWER2 and KEY_RESTART.
POWER_CODES = (116, 142, 205, 0x164, 0x198)
SYSRQ_TEXT = "sysrq"


def typeKey(client: "KeydClient", tag: int, key: str | int, down: bool, mode: str = "inject") -> None:
	fields = {"code": key} if isinstance(key, int) else {"key": key}
	client.call("type", tag=tag, down=down, mode=mode, **fields)


def answers(client: "KeydClient", since: object, tags: Iterable[int], timeout: float = 5) -> dict[int, dict]:
	"""The TYPED that answered each tag, once every one has come."""
	wanted = set(tags)
	found: dict[int, dict] = {}

	def arrived() -> bool:
		found.update({r["tag"]: r for r in client.records(since, "TYPED") if r["tag"] in wanted})
		return wanted <= set(found)

	try:
		client.ground.waitFor(arrived, f"TYPED for {sorted(wanted)}", timeout)
	except AssertionError as e:
		raise AssertionError(f"{e}; the client recorded {client.records(since)[-30:]}") from None
	return found


def waitForKey(ground: "Ground", source: str, key: str, value: int, since: object, device: str) -> dict:
	"""The first record of key with value from device, whatever came before it."""
	return ground.waitFor(
		lambda: next(
			(r for r in ground.keys(source, since, device=device) if (r["key"], r["value"]) == (key, value)),
			None,
		),
		f"{key} {value} from {device} at {source}",
	)


def sysrqLines(ground: "Ground") -> list[str]:
	return [line for line in ground.shell("dmesg").splitlines() if SYSRQ_TEXT in line.lower()]


def appKeyvals(ground: "Ground", since: object) -> list[str]:
	"""The keys the window had pressed, with the repeats of a key held, which GDK hands over as
	presses, folded into its press: a key typed by two test calls is held a third of a second."""
	down: set[str] = set()
	pressed = []
	for r in ground.keys("app", since):
		if r["value"] == 1 and r["key"] not in down:
			pressed.append(r["keyval"])
			down.add(r["key"])
		elif r["value"] == 0:
			down.discard(r["key"])
	return pressed


def waitForTyped(ground: "Ground", since: object, keyvals: list[str]) -> None:
	"""Wait until the window has had keyvals pressed and every key it had pressed released."""

	def arrived() -> bool:
		records = ground.keys("app", since)
		pressed = {r["key"] for r in records if r["value"] == 1}
		released = {r["key"] for r in records if r["value"] == 0}
		return appKeyvals(ground, since) == keyvals and pressed <= released

	try:
		ground.waitFor(arrived, f"the window to have {keyvals}", 5)
	except AssertionError as e:
		raise AssertionError(f"{e}; it had {ground.keys('app', since)}") from None


def run(ground: "Ground") -> None:
	ground.openWindow()
	ground.waitForHelper()
	keyboard = ground.uhidKeyboard(UHID)
	client = ground.keydClient("main")
	answer = client.connect(features=FEATURE_TYPING | FEATURE_WAIT)
	assert answer["welcome"]["features"] == FEATURE_TYPING | FEATURE_WAIT, answer
	client.capture(UHID)

	with ground.subtest("the power keys are never typed"):
		before = [
			line
			for line in ground.shell("journalctl -o cat --no-pager -u systemd-logind").splitlines()
			if "key pressed" in line.lower()
		]
		mark = ground.mark()
		for n, code in enumerate(POWER_CODES):
			typeKey(client, 20 + 2 * n, code, True)
			typeKey(client, 21 + 2 * n, code, False)
		got = answers(client, mark, range(20, 20 + 2 * len(POWER_CODES)))
		outcomes = [got[tag]["outcome"] for tag in sorted(got)]
		assert outcomes == ["REFUSED_KEY", "NOT_DOWN"] * len(POWER_CODES), got
		ground.settle(0.5)
		assert not [
			r for r in ground.keys("evdev", mark, device=VIRTUAL_KEYBOARD) if r["code"] in POWER_CODES
		]
		after = [
			line
			for line in ground.shell("journalctl -o cat --no-pager -u systemd-logind").splitlines()
			if "key pressed" in line.lower()
		]
		assert after == before, after
		assert client.call("state")["connected"]

	with ground.subtest("no typed press is taken by the kernel's SysRq handler"):
		before = len(sysrqLines(ground))
		mark = ground.mark()
		# AltGr in the pl layout, which the window manager binds to nothing, and an Alt to the kernel.
		keyboard.run({"press": "KEY_RIGHTALT"})
		ground.waitForKeys("x", [("KEY_RIGHTALT", 1)], mark, device=VIRTUAL_KEYBOARD)
		typeKey(client, 30, "KEY_SYSRQ", True)
		assert answers(client, mark, [30])[30]["outcome"] == "REFUSED_KEY"
		keyboard.run({"press": "KEY_SYSRQ"}, {"sleep": 0.05}, {"release": "KEY_SYSRQ"})
		client.waitFor("KEY", mark, lambda r: r["key"] == "KEY_SYSRQ" and r["value"] == 0)
		typeKey(client, 31, "KEY_H", True)
		typeKey(client, 32, "KEY_H", False)
		got = answers(client, mark, (31, 32))
		assert (got[31]["outcome"], got[32]["outcome"]) == ("REFUSED_KEY", "NOT_DOWN"), got
		ground.settle(0.3)
		assert len(sysrqLines(ground)) == before, sysrqLines(ground)[before:]
		# The handler is active for the virtual keyboard: the user's own h is a command to it.
		keyboard.tap("KEY_H")
		said = ground.waitFor(lambda: sysrqLines(ground)[before:], "the kernel's SysRq handler to act")
		ground.machine.log(f"the user's h under AltGr and SysRq reached the kernel's handler: {said}")
		keyboard.run({"release": "KEY_RIGHTALT"})
		waitForKey(ground, "x", "KEY_RIGHTALT", 0, mark, VIRTUAL_KEYBOARD)
		after = len(sysrqLines(ground))
		mark = ground.mark()
		typeKey(client, 33, "KEY_H", True)
		typeKey(client, 34, "KEY_H", False)
		got = answers(client, mark, (33, 34))
		assert (got[33]["outcome"], got[34]["outcome"]) == ("OUT", "OUT"), got
		waitForTyped(ground, mark, ["h"])
		# A typed Alt counts as one held.
		typeKey(client, 35, "KEY_RIGHTALT", True)
		typeKey(client, 36, "KEY_SYSRQ", True)
		typeKey(client, 37, "KEY_RIGHTALT", False)
		got = answers(client, mark, (35, 36, 37))
		assert [got[tag]["outcome"] for tag in (35, 36, 37)] == ["OUT", "REFUSED_KEY", "OUT"], got
		ground.settle(0.3)
		assert len(sysrqLines(ground)) == after, sysrqLines(ground)[after:]

	with ground.subtest("typing is refused after the emergency chord, which releases a typed key"):
		mark = ground.mark()
		typeKey(client, 40, "KEY_LEFTSHIFT", True)
		assert answers(client, mark, [40])[40]["outcome"] == "OUT"
		ground.waitForKeys("x", [("KEY_LEFTSHIFT", 1)], mark, device=VIRTUAL_KEYBOARD)
		keyboard.run({"press": "KEY_BACKSPACE"}, {"press": "KEY_ESC"}, {"press": "KEY_ENTER"})
		client.waitFor("RELEASED", mark, lambda r: r["reason"] == "EMERGENCY")
		waitForKey(ground, "x", "KEY_LEFTSHIFT", 0, mark, VIRTUAL_KEYBOARD)
		typeKey(client, 41, "KEY_A", True)
		typeKey(client, 42, "KEY_B", True, "decide")
		got = answers(client, mark, (41, 42))
		assert (got[41]["outcome"], got[42]["outcome"]) == ("REFUSED_STATE", "REFUSED_STATE"), got
		assert not [k for k in client.keys(mark) if k["device"] == TYPED_DEVICE]
		keyboard.run({"release": "KEY_ENTER"}, {"release": "KEY_ESC"}, {"release": "KEY_BACKSPACE"})
		ground.settle(0.3)
		assert not [r for r in ground.keys("x", mark) if r["key"] in ("KEY_A", "KEY_B")]
		mark = ground.mark()
		client.capture(UHID, since=mark)
		typeKey(client, 43, "KEY_C", True)
		typeKey(client, 44, "KEY_C", False)
		waitForTyped(ground, mark, ["c"])
