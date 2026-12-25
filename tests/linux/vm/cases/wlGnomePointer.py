"""Verify the helper's absolute pointer and Linda's click and lock commands on GNOME Wayland.

The independent observer is the application's GTK event stream, not the helper's acknowledgements
or Linda's speech. A fullscreen window makes the click target independent of window placement.
"""

import struct
from typing import TYPE_CHECKING

from ground import KERNEL_ROUTE, LOGS, WINDOW_TITLE

if TYPE_CHECKING:
	from ground import Ground


def run(ground: "Ground") -> None:
	ground.waitForHelper()
	ground.start(
		"window",
		["ground-window", LOGS["app"], WINDOW_TITLE, "pointer"],
		env={"GDK_BACKEND": "wayland"},
	)
	ground.waitFor(lambda: any(r["kind"] == "ready" for r in ground.records("app")), "fullscreen window")
	name = "Ground pointer test keyboard"
	keyboard = ground.uhidKeyboard(name)
	pointer = "Linda virtual pointer"

	with ground.subtest("a move reaches the native window and a disconnect ends a drag"):
		client = ground.keydClient("pointer")
		assert client.connect(features=32)["welcome"]["features"] == 32
		client.capture(name)
		ground.waitForDisplayDevice(pointer)
		ground.settle(1.2)
		client.call("send", hex=struct.pack("<BIHH", 9, 1, 16384, 49152).hex())
		assert client.waitFor("POINTED")["outcome"] == 1
		mark = ground.mark()

		def buttons() -> list[tuple[int, bool]]:
			return [(r["button"], r["down"]) for r in ground.records("app", mark) if r["kind"] == "button"]

		client.call("send", hex=struct.pack("<BIBB", 10, 2, 1, 1).hex())
		assert client.waitFor("POINTED", where=lambda r: r["tag"] == 2)["outcome"] == 1
		ground.waitFor(lambda: buttons() == [(1, True)], "a press in the application")
		event = next(r for r in ground.records("app", mark) if r["kind"] == "button")
		assert abs(event["x"] - 0.25) < 0.02 and abs(event["y"] - 0.75) < 0.02, event
		client.call("close")
		ground.waitFor(lambda: buttons() == [(1, True), (1, False)], "a release after disconnect")
		ground.waitForDisplayDevice(pointer, change="removed")

	with ground.subtest("Linda clicks and locks the left button through the Wayland route"):
		ground.startLinda()
		ground.waitForLindaLog(KERNEL_ROUTE, timeout=30)
		ground.waitForDisplayDevice(pointer)
		ground.settle(1.2)
		mark = ground.mark()
		keyboard.tap("KEY_KPSLASH")
		ground.waitFor(lambda: buttons() == [(1, True), (1, False)], "a single click")
		ground.waitForSpeech("Left click", mark)
		ground.settle(0.6)
		mark = ground.mark()
		keyboard.chord("KEY_LEFTSHIFT", "KEY_KPSLASH")
		ground.waitFor(lambda: buttons() == [(1, True)], "lock")
		ground.settle(0.6)
		keyboard.chord("KEY_LEFTSHIFT", "KEY_KPSLASH")
		ground.waitFor(lambda: buttons() == [(1, True), (1, False)], "unlock")
		ground.stopLinda()
		ground.waitForDisplayDevice(pointer, change="removed")
