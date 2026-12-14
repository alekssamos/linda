"""What a test does to the key capture helper and the keyboards from outside, as root.

	poke.py leds NAME
	poke.py stall PID SECONDS

leds prints, as a JSON object, the lock lights the kernel has on for each input device named NAME, by
event node, as bits of the LED codes. stall stops the thread PID, and that thread alone, for SECONDS,
through ptrace: the helper's loop is its main thread, whose number is the process's, and its watchdog
thread goes on.
"""

import ctypes
import json
import os
import sys
import time

from evdev import InputDevice, list_devices

PTRACE_DETACH = 17
PTRACE_SEIZE = 0x4206
PTRACE_INTERRUPT = 0x4207
WALL = 0x40000000


def devices(name: str) -> list[InputDevice]:
	found = []
	for path in list_devices():
		device = InputDevice(path)
		if device.name == name:
			found.append(device)
		else:
			device.close()
	if not found:
		sys.exit(f"no input device is named {name!r}")
	return found


def leds(name: str) -> None:
	print(json.dumps({d.path: sum(1 << led for led in d.leds()) for d in devices(name)}))


def ptraceCall() -> ctypes.CDLL:
	libc = ctypes.CDLL(None, use_errno=True)
	libc.ptrace.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p]
	return libc


def stall(tid: int, seconds: float) -> None:
	libc = ptraceCall()
	for request in (PTRACE_SEIZE, PTRACE_INTERRUPT):
		if libc.ptrace(request, tid, None, None) != 0:
			sys.exit(f"ptrace {request:#x} of {tid}: errno {ctypes.get_errno()}")
	print(json.dumps({"stopped": time.monotonic()}), flush=True)
	# A traced thread that dies stays until its tracer has waited for it, and its parent, systemd,
	# hears of the process's end only then: it is waited for at once, so that systemd hears of it
	# when it would have without the tracer.
	deadline = time.monotonic() + seconds
	while time.monotonic() < deadline:
		waited, status = os.waitpid(tid, os.WNOHANG | WALL)
		if waited and (os.WIFEXITED(status) or os.WIFSIGNALED(status)):
			print(json.dumps({"ended": time.monotonic()}), flush=True)
			return
		time.sleep(0.005)
	libc.ptrace(PTRACE_DETACH, tid, None, None)


if __name__ == "__main__":
	command, arguments = sys.argv[1:2], sys.argv[2:]
	if command == ["leds"] and len(arguments) == 1:
		leds(arguments[0])
	elif command == ["stall"] and len(arguments) == 2:
		stall(int(arguments[0]), float(arguments[1]))
	else:
		sys.exit("usage: poke.py leds NAME | stall PID SECONDS")
