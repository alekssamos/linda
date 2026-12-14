"""BrlAPI's sockets directory, where BRLTTY opens its socket and NVDA's BRLTTY driver looks for one, made
in the rig's own root for a test. conftest.py offers the fixture to every test file."""

import shutil
from collections.abc import Iterator
from pathlib import Path

import harness
import pytest

SOCKET_DIRECTORY = Path("/var/lib/BrlAPI")
SOCKET = SOCKET_DIRECTORY / "0"


@pytest.fixture
def socketDirectory() -> Iterator[Path]:
	"""BrlAPI's sockets directory in the rig's own root, removed afterwards with every folder above it
	that this made, /var among them: test_rig.py holds that the rig has no /var."""
	harness.requireRig()
	made = next((path for path in reversed(SOCKET_DIRECTORY.parents) if not path.exists()), None)
	if made is None and not SOCKET_DIRECTORY.exists():
		made = SOCKET_DIRECTORY
	try:
		SOCKET_DIRECTORY.mkdir(parents=True, exist_ok=True)
		SOCKET_DIRECTORY.chmod(0o1777)
		SOCKET.unlink(missing_ok=True)
		yield SOCKET_DIRECTORY
	finally:
		SOCKET.unlink(missing_ok=True)
		if made is not None:
			shutil.rmtree(made, ignore_errors=True)
