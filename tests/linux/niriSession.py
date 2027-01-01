"""niri itself, in a window of the rig's headless Mutter, for tests marked needsVariable("LINDA_TEST_NIRI")."""

import os
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def niriSession(directory: Path, config: str) -> Iterator[tuple[Path, dict[str, str]]]:
	"""niri with config, as the file it reads and what the environment of a program in it has."""
	file = directory / "config.kdl"
	file.write_text(config)
	log = directory / "niri.log"
	environment = {k: v for k, v in os.environ.items() if k != "DISPLAY"} | {"LIBGL_ALWAYS_SOFTWARE": "1"}
	with open(log, "w") as output:
		process = subprocess.Popen(
			[os.environ["LINDA_TEST_NIRI"], "--config", str(file)],
			env=environment,
			stdout=output,
			stderr=output,
		)
	try:
		deadline = time.monotonic() + 20
		runtime = Path(os.environ["XDG_RUNTIME_DIR"])
		while not (sockets := list(runtime.glob(f"niri.*.{process.pid}.sock"))):
			assert process.poll() is None and time.monotonic() < deadline, log.read_text()
			time.sleep(0.05)
		yield file, {"NIRI_SOCKET": str(sockets[0]), "WAYLAND_DISPLAY": sockets[0].name.split(".")[1]}
	finally:
		process.terminate()
		process.wait(10)
