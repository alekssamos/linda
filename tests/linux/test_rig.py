"""The rig keeps what runs in it away from the live desktop.

The first tests look around from inside the sandbox they run in. The rest start a second rig inside
the first, which bubblewrap allows, to see the rig's own behaviour from its caller's side.

nix develop . -c tests/linux/rig python -m pytest tests/linux/test_rig.py

The tests of the rig's internet run only in a rig that has it, and are skipped otherwise:

LINDA_RIG_NET=1 nix develop . -c tests/linux/rig python -m pytest tests/linux/test_rig.py

They all expect the X display.
"""

import errno
import os
import socket
import subprocess
import sys
from pathlib import Path

import network
import pytest

pytestmark = pytest.mark.rigSession("x11")

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
RIG = HERE / "rig"


def rig(*arguments: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
	return subprocess.run(
		[str(RIG), *arguments],
		capture_output=True,
		text=True,
		timeout=120,
		check=False,
		env=env,
	)


def withoutNetwork() -> dict[str, str]:
	"""This environment without the variable that gives a rig started from it the internet."""
	return {name: value for name, value in os.environ.items() if name != network.VARIABLE}


#: Run in a rig with an address and a port: exits 0 if a TCP connection to them succeeds, 1 if not.
CONNECT = """
import socket, sys
try:
	socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=5).close()
except OSError as error:
	sys.exit(f"{error.errno} {error}")
"""


def test_readOnlyBindOfRuntimeDirectoryIsRefused():
	done = rig("true", env={**os.environ, "LINDA_RIG_RO_BIND_DIRS": "/run"})
	assert done.returncode == 125
	assert "LINDA_RIG_RO_BIND_DIRS: /run would expose or replace /run" in done.stderr


def test_noVariableNamesTheLiveSession():
	live = ("/run/user/", "/run/current-system", "/etc/profiles", "/nix/var/nix/profiles")
	named = {name: value for name, value in os.environ.items() if any(mark in value for mark in live)}
	assert not named


def test_sandboxIsItsOwnProcessTree():
	assert Path("/proc/1/comm").read_text(encoding="ascii").strip() == "bwrap"
	# A machine's process table holds hundreds; this one holds the rig's services and this test.
	assert len([entry for entry in os.listdir("/proc") if entry.isdigit()]) < 40


@pytest.mark.parametrize(
	"path",
	[
		"/run/user",
		"/run/dbus",
		"/run/current-system",
		"/dev/snd",
		"/dev/input",
		"/dev/uinput",
		"/dev/hidraw0",
		"/dev/ttyS0",
		"/tmp/.X11-unix/X0",
		"/var",
		"/mnt",
	],
)
def test_liveResourceIsAbsent(path: str):
	assert not os.path.lexists(path)


def gitHistory() -> Path:
	"""The git directory that holds the checkout's history, which the rig binds beside it: its own
	.git, or for a worktree the .git of the repository the worktree belongs to."""
	dotGit = ROOT / ".git"
	if dotGit.is_dir():
		return dotGit
	gitDir = Path(dotGit.read_text(encoding="utf-8").removeprefix("gitdir:").strip())
	common = gitDir / "commondir"
	return (gitDir / common.read_text(encoding="utf-8").strip()).resolve() if common.exists() else gitDir


def test_realHomeIsAbsent():
	# Under /home, the rig exposes the checkout, its history and named read-only dependencies.
	dependencies = tuple(
		Path(path) for path in os.environ.get("LINDA_RIG_RO_BIND_DIRS", "").split(":") if path
	)
	bound = (ROOT, gitHistory(), *dependencies)
	visible = {
		str(path)
		for path in Path("/home").rglob("*")
		if not any(path == top or top in path.parents for top in bound)
	}
	assert visible <= {str(parent) for top in bound for parent in top.parents}, sorted(visible)[:10]


def test_historyIsReadOnly():
	with pytest.raises(OSError):
		(gitHistory() / "written-by-test_rig").write_text("", encoding="ascii")


def test_runIsEmpty():
	assert os.listdir("/run") == []


def test_displayIsThePrivateOne():
	assert os.environ["DISPLAY"] == ":99"
	# X display 0 by its abstract socket, which no mount could hide: only the network namespace does.
	with socket.socket(socket.AF_UNIX) as probe, pytest.raises(OSError):
		probe.connect("\0/tmp/.X11-unix/X0")


#: An address beyond the sandbox: one of TEST-NET-1's, which RFC 5737 keeps for documentation and no
#: network routes, so that no test reaches for the internet even where the rig would let it.
OUTSIDE_ADDRESS = "192.0.2.1"


@pytest.mark.usefixtures("nestedRig")
def test_addressOutsideIsUnreachableWithoutTheVariable():
	done = rig(sys.executable, "-c", CONNECT, OUTSIDE_ADDRESS, "443", env=withoutNetwork())
	assert done.returncode == 1
	# At once, as with no route at all, rather than after a timeout somewhere on the way.
	assert done.stderr.startswith(f"{errno.ENETUNREACH} "), done.stderr


def test_checkoutIsReadOnly():
	with pytest.raises(OSError):
		(ROOT / "written-by-test_rig").write_text("", encoding="ascii")


def test_sessionBusCanStartNothing():
	names = subprocess.run(
		[
			"dbus-send",
			"--session",
			"--print-reply",
			"--dest=org.freedesktop.DBus",
			"/org/freedesktop/DBus",
			"org.freedesktop.DBus.ListActivatableNames",
		],
		capture_output=True,
		text=True,
		timeout=30,
		check=True,
	).stdout
	activatable = [line.split('"')[1] for line in names.splitlines() if "string" in line]
	assert activatable == ["org.freedesktop.DBus"]


@pytest.mark.parametrize(
	"directory",
	["/", "/tmp", "/tmp/.X11-unix", "/run", "/dev", "/dev/shm", "/proc", "/sys", "/nix", "/etc", "/home"],
)
def test_bindOfLiveOrSystemDirectoryIsRefused(directory: str):
	done = rig("--bind", directory, "true")
	assert done.returncode == 125
	assert "--bind" in done.stderr


def hostAddresses() -> list[str]:
	"""This network namespace's addresses, but for loopback's."""
	listing = subprocess.run(
		["ip", "-o", "address", "show"], capture_output=True, text=True, check=True
	).stdout
	return [fields[3].split("/")[0] for fields in map(str.split, listing.splitlines()) if fields[1] != "lo"]


def defaultGateway() -> str:
	route = subprocess.run(
		["ip", "-4", "route", "show", "default"], capture_output=True, text=True, check=True
	)
	fields = route.stdout.split()
	return fields[fields.index("via") + 1]


#: Run in a rig with address and port pairs: prints each pair a TCP connection reached.
CONNECT_ANY = """
import socket, sys
pairs = sys.argv[1:]
for address, port in zip(pairs[::2], pairs[1::2]):
	family = socket.AF_INET6 if ":" in address else socket.AF_INET
	with socket.socket(family) as probe:
		probe.settimeout(3)
		try:
			probe.connect((address, int(port)))
		except OSError:
			continue
		print(address, port)
"""


@pytest.mark.usefixtures("nestedRig")
def test_hostIsUnreachableWithTheVariable():
	network.requireNetwork()
	with (
		socket.create_server(("127.0.0.1", 0)) as loopback,
		socket.create_server(("0.0.0.0", 0)) as everywhere,
	):
		loopbackPort = str(loopback.getsockname()[1])
		everywherePort = str(everywhere.getsockname()[1])
		targets = [("127.0.0.1", loopbackPort)]
		for address in (defaultGateway(), *hostAddresses()):
			targets += [(address, loopbackPort), (address, everywherePort)]
		done = rig(sys.executable, "-c", CONNECT_ANY, *(part for target in targets for part in target))
		assert done.returncode == 0, done.stderr
		assert done.stdout == "", f"reached from inside: {done.stdout}"
		for listener in (loopback, everywhere):
			listener.setblocking(False)
			with pytest.raises(BlockingIOError):
				listener.accept()


@pytest.mark.usefixtures("nestedRig")
def test_hostAddressesAreShutOffWithTheVariable():
	# The caller here has only the address pasta copied into it, which the inner rig shares and so
	# reaches inside itself; a real host has more, and these routes are what keeps them out.
	network.requireNetwork()
	done = rig("sh", "-c", "ip -o -4 route show type prohibit && ip -o -6 route show type prohibit")
	assert done.returncode == 0, done.stderr
	shutOff = {line.split()[1] for line in done.stdout.splitlines()}
	assert set(hostAddresses()) <= shutOff, done.stdout


@pytest.mark.usefixtures("nestedRig")
def test_abstractSocketIsUnreachableWithTheVariable():
	network.requireNetwork()
	name = f"\0linda-test_rig-{os.getpid()}"
	with socket.socket(socket.AF_UNIX) as listener:
		listener.bind(name)
		listener.listen()
		probe = f"import socket; socket.socket(socket.AF_UNIX).connect({name!r})"
		done = rig(sys.executable, "-c", probe)
		assert done.returncode == 1
		assert "ConnectionRefusedError" in done.stderr, done.stderr
