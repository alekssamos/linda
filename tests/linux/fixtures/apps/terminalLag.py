"""A shell on a slow link, as over SSH: what it prints reaches the terminal only some time later, so
the caret moves that long after a key.

terminalLag.py MILLISECONDS BASH

Runs BASH interactively in a pseudo-terminal of its own and passes keys to it at once, but holds back
everything it prints for MILLISECONDS. Ends when the shell does.
"""

import fcntl
import os
import pty
import select
import sys
import termios
import time
import tty
from collections import deque


def main() -> None:
	delay = int(sys.argv[1]) / 1000
	pid, master = pty.fork()
	if pid == 0:
		os.execv(sys.argv[2], [sys.argv[2], "--norc", "--noprofile", "-i"])
	stdin = sys.stdin.fileno()
	fcntl.ioctl(master, termios.TIOCSWINSZ, fcntl.ioctl(stdin, termios.TIOCGWINSZ, bytes(8)))
	saved = termios.tcgetattr(stdin)
	tty.setraw(stdin)
	held: deque[tuple[float, bytes]] = deque()
	try:
		while True:
			timeout = max(0.0, held[0][0] - time.monotonic()) if held else None
			ready, _, _ = select.select([stdin, master], [], [], timeout)
			if stdin in ready:
				os.write(master, os.read(stdin, 1024))
			if master in ready:
				try:
					data = os.read(master, 4096)
				except OSError:
					data = b""
				if not data:
					break
				held.append((time.monotonic() + delay, data))
			while held and held[0][0] <= time.monotonic():
				os.write(sys.stdout.fileno(), held.popleft()[1])
		time.sleep(delay)
		while held:
			os.write(sys.stdout.fileno(), held.popleft()[1])
	finally:
		termios.tcsetattr(stdin, termios.TCSADRAIN, saved)
		os.waitpid(pid, 0)


if __name__ == "__main__":
	main()
