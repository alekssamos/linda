"""Where NVDA's BRLTTY driver looks for BRLTTY's BrlAPI socket: in /run/BrlAPI, where Debian 13's BRLTTY
makes it, and in /var/lib/BrlAPI, where nixpkgs' and older releases' do, preferring /run/BrlAPI, which
no socket of an earlier boot can be left in. Run under the rig:

	nix develop . -c tests/linux/rig python3 -m pytest tests/linux/test_brlapiSockets.py
"""

from pathlib import Path

import harness
import pytest

#: Stands two directories in for the real ones, as they are ordered in brlapiClient, and makes in
#: them the sockets each test names by directory, "run" or "varLib", and socket name.
CHILD = """
import os
import socket
import tempfile

from linuxPlatform import brlapiClient

base = tempfile.mkdtemp(prefix="brlapi")
directories = {"run": os.path.join(base, "run"), "varLib": os.path.join(base, "varLib")}
for directory in directories.values():
	os.mkdir(directory)
brlapiClient.SOCKET_DIRECTORIES = (directories["run"], directories["varLib"])
listening = []
for where, name in SOCKETS:
	server = socket.socket(socket.AF_UNIX)
	server.bind(os.path.join(directories[where], name))
	listening.append(server)
path = brlapiClient.localSocketPath()
result = {
	"where": next((where for where, directory in directories.items() if path.startswith(directory + "/")), None),
	"name": os.path.basename(path),
	"reachable": brlapiClient.isReachable(),
}
for server in listening:
	server.close()
"""


def look(tmpPath: Path, sockets: list[tuple[str, str]], host: str | None = None) -> dict:
	done = harness.runChild(tmpPath, f"SOCKETS = {sockets!r}\n" + CHILD, env={"BRLAPI_HOST": host})
	done.assertClean()
	return done.value


@pytest.mark.parametrize("where", ["run", "varLib"])
def test_socketIsFoundInEitherDirectory(tmp_path: Path, where: str):
	assert look(tmp_path, [(where, "0")]) == {"where": where, "name": "0", "reachable": True}


def test_runIsPreferredWhenBothHoldTheSocket(tmp_path: Path):
	assert look(tmp_path, [("varLib", "0"), ("run", "0")]) == {"where": "run", "name": "0", "reachable": True}


def test_withoutASocketRunIsNamedAndNothingIsReachable(tmp_path: Path):
	assert look(tmp_path, []) == {"where": "run", "name": "0", "reachable": False}


def test_hostNamesTheSocketLookedFor(tmp_path: Path):
	"""A BRLTTY's other sockets, as a second instance's, do not stand in for the one BRLAPI_HOST names."""
	assert look(tmp_path, [("run", "1"), ("varLib", "2")], host=":2") == {
		"where": "varLib",
		"name": "2",
		"reachable": True,
	}
	assert look(tmp_path, [("run", "1")], host=":2") == {"where": "run", "name": "2", "reachable": False}
