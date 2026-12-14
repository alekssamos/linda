"""Tests for the Wine <-> Linda IPC toolchain, wire protocol, server, C client, and core lifecycle.

Runs inside tests/linux/rig: builds 64-bit and 32-bit PE test binaries out-of-tree via
wine/Makefile, initializes an isolated WoW64 prefix in /tmp, and verifies
XDG_RUNTIME_DIR discovery, authenticated hello, bad-token/version rejection, bidirectional RPC
(including UTF-8 and large frames), async CorePump events, 1 MiB file-backed SHM, and disconnect
wakeups.

	LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_wine_ipc.py
"""

from __future__ import annotations

import json
import mmap
import os
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import harness
import pytest
from desktopSession import DesktopSession

SESSION_CONFIG = harness.HERE / "fixtures" / "sessionConfig" / "nvda.ini"
STARTUP_BOUND = 60.0
WINE_ENV_DEFAULTS = {
	"WINEDLLOVERRIDES": "mscoree,mshtml=",
	"WINEDEBUG": "-all",
}

E2E_PLUGIN = '''\
"""Test globalPlugin verifying wineServer integration with CorePump and queueHandler."""

import threading

import globalPluginHandler
import queueHandler
import ui
from linuxPlatform.wine import server as wineServer


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def __init__(self):
		super().__init__()
		self._lock = threading.Lock()
		self._handledReady = set()
		wineServer.registerRequestHandler("test.echo", self._onEcho)
		wineServer.registerEventListener("test.ready", self._onWineReady)

	def terminate(self):
		wineServer.unregisterRequestHandler("test.echo")
		wineServer.unregisterEventListener("test.ready", self._onWineReady)
		super().terminate()

	def _onEcho(self, session, method, params, respond):
		respond(True, {"text": params.get("text", ""), "arch": session.arch}, 0, "")

	def _onWineReady(self, session, method, params):
		with self._lock:
			if session.sessionId in self._handledReady:
				return
			self._handledReady.add(session.sessionId)
		ping = session.call("test.ping", {}, timeout=5.0)
		assert ping == {"pong": True}, ping
		session.call("test.shutdown", {}, timeout=5.0)
		label = "sixtyfour" if session.arch == "x64" else "thirtytwo"
		queueHandler.queueFunction(
			queueHandler.eventQueue,
			ui.message,
			f"Wine bridge active {label}",
		)
'''


def _fnv1a64(data: bytes) -> str:
	h = 14695981039346656037
	for byte in data:
		h ^= byte
		h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
	return f"{h:016x}"


def _installLinuxPlatform() -> None:
	sourceStr = str(harness.SOURCE)
	if sourceStr not in sys.path:
		sys.path.insert(0, sourceStr)
	from linuxPlatform import bootstrap

	bootstrap.install()


@pytest.fixture(scope="module")
def wineModules() -> tuple[Any, Any]:
	_installLinuxPlatform()
	from linuxPlatform.wine import protocol, server

	return protocol, server


@pytest.fixture(scope="module")
def winePeDir(tmp_path_factory: pytest.TempPathFactory) -> Path:
	for tool in ("make", "wine", "x86_64-w64-mingw32-gcc", "i686-w64-mingw32-gcc"):
		assert shutil.which(tool), f"{tool} must be on PATH inside rig"
	buildDir = tmp_path_factory.mktemp("wine-pe")
	result = subprocess.run(
		["make", "-C", str(harness.ROOT / "wine"), f"BUILD_DIR={buildDir}", "all"],
		capture_output=True,
		text=True,
		timeout=120,
		check=False,
	)
	assert result.returncode == 0, f"wine build failed:\n{result.stdout}\n{result.stderr}"
	return buildDir


@pytest.fixture(scope="module")
def winePrefix(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
	prefix = tmp_path_factory.mktemp("wineprefix")
	env = {**os.environ, **WINE_ENV_DEFAULTS, "WINEPREFIX": str(prefix)}
	boot = subprocess.run(
		["wineboot", "--init"],
		env=env,
		capture_output=True,
		text=True,
		timeout=90,
		check=False,
	)
	assert boot.returncode == 0, f"wineboot failed:\n{boot.stdout}\n{boot.stderr}"
	try:
		yield prefix
	finally:
		subprocess.run(
			["wineserver", "-k"],
			env=env,
			capture_output=True,
			timeout=15,
			check=False,
		)


def _exeForArch(winePeDir: Path, arch: str) -> Path:
	suffix = "64" if arch == "x64" else "32"
	return winePeDir / "bin" / f"linda_ipc_test{suffix}.exe"


def _runWine(
	winePrefix: Path,
	exePath: Path,
	*args: str,
	env: dict[str, str | None] | None = None,
	timeout: float = 30.0,
) -> subprocess.CompletedProcess[str]:
	merged = {**os.environ, **WINE_ENV_DEFAULTS, "WINEPREFIX": str(winePrefix)}
	if env:
		for key, val in env.items():
			if val is None:
				merged.pop(key, None)
			else:
				merged[key] = val
	return subprocess.run(
		["wine", str(exePath), *args],
		env=merged,
		capture_output=True,
		text=True,
		timeout=timeout,
		check=False,
	)


def _spawnWine(
	winePrefix: Path,
	exePath: Path,
	*args: str,
	env: dict[str, str | None] | None = None,
) -> subprocess.Popen[str]:
	merged = {**os.environ, **WINE_ENV_DEFAULTS, "WINEPREFIX": str(winePrefix)}
	if env:
		for key, val in env.items():
			if val is None:
				merged.pop(key, None)
			else:
				merged[key] = val
	return subprocess.Popen(
		["wine", str(exePath), *args],
		env=merged,
		stdout=subprocess.PIPE,
		stderr=subprocess.PIPE,
		text=True,
	)


def test_discoveryViaXdgRuntimeDirAndOverrides(
	wineModules: tuple[Any, Any],
	winePeDir: Path,
	winePrefix: Path,
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	# Discovery is the same C code under either architecture; test_connectAndAuthHelloMetadata runs both.
	arch = "x64"
	_protocol, serverMod = wineModules
	xdgRun = tmp_path / f"xdg-{arch}"
	xdgRun.mkdir(mode=0o700)
	monkeypatch.setenv("XDG_RUNTIME_DIR", str(xdgRun))
	monkeypatch.delenv("LINDA_WINE_BRIDGE_INFO", raising=False)
	monkeypatch.delenv("LINDA_WINE_BRIDGE_SOCKET", raising=False)
	monkeypatch.delenv("LINDA_WINE_BRIDGE", raising=False)

	srv = serverMod.WineBridgeServer()
	srv.start()
	try:
		expectedDir = xdgRun / "linda"
		expectedInfo = expectedDir / "wine-bridge.json"
		assert Path(srv.infoPath) == expectedInfo
		assert expectedInfo.is_file()
		assert stat.S_IMODE(expectedDir.stat().st_mode) == 0o700
		assert stat.S_IMODE(expectedInfo.stat().st_mode) == 0o600

		meta = json.loads(expectedInfo.read_text(encoding="utf-8"))
		assert meta["port"] == srv.port
		assert meta["pid"] == os.getpid()
		assert meta["protocolVersion"] == 1
		assert isinstance(meta["token"], str) and len(meta["token"]) >= 32

		res = _runWine(
			winePrefix,
			_exeForArch(winePeDir, arch),
			"hello",
			env={"XDG_RUNTIME_DIR": str(xdgRun), "LINDA_WINE_BRIDGE_INFO": None},
		)
		assert res.returncode == 0, f"{res.stdout}\n{res.stderr}"
		data = json.loads(res.stdout)
		assert data["ok"] is True
		assert data["arch"] == arch
		assert data["sessionId"] >= 1
	finally:
		srv.stop()
	assert not (xdgRun / "linda" / "wine-bridge.json").exists()


def test_bindPortOverrideAndDisableSwitch(
	wineModules: tuple[Any, Any],
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	_protocol, serverMod = wineModules
	with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
		probe.bind(("127.0.0.1", 0))
		freePort = probe.getsockname()[1]

	infoPath = tmp_path / "override-bridge.json"
	monkeypatch.setenv("LINDA_WINE_BRIDGE_INFO", str(infoPath))
	monkeypatch.setenv("LINDA_WINE_BRIDGE_SOCKET", f"127.0.0.1:{freePort}")
	monkeypatch.delenv("LINDA_WINE_BRIDGE", raising=False)

	srv = serverMod.WineBridgeServer()
	srv.start()
	try:
		assert srv.port == freePort
		assert infoPath.is_file()
	finally:
		srv.stop()
	assert not infoPath.exists()

	monkeypatch.setenv("LINDA_WINE_BRIDGE", "off")
	serverMod.start()
	assert not serverMod.isRunning()
	assert not infoPath.exists()
	serverMod.stop()


@pytest.mark.parametrize("arch", ["x64", "x86"])
def test_connectAndAuthHelloMetadata(
	wineModules: tuple[Any, Any],
	winePeDir: Path,
	winePrefix: Path,
	tmp_path: Path,
	arch: str,
) -> None:
	_protocol, serverMod = wineModules
	infoPath = tmp_path / f"bridge-{arch}.json"
	captured: list[dict[str, Any]] = []
	doneEvent = threading.Event()

	srv = serverMod.WineBridgeServer(infoPath=str(infoPath))

	def onReady(session: Any, method: str, params: dict[str, Any], respond: Any) -> None:
		captured.append(
			{
				"sessionId": session.sessionId,
				"arch": session.arch,
				"winePid": session.winePid,
				"exeName": session.exeName,
				"prefixId": session.prefixId,
				"desktopNamespace": session.desktopNamespace,
			}
		)
		respond(True, {"text": params.get("text", "")}, 0, "")
		doneEvent.set()

	srv.registerRequestHandler("test.echo", onReady)
	srv.start()
	try:
		res = _runWine(
			winePrefix,
			_exeForArch(winePeDir, arch),
			"rpc-echo",
			"hello-metadata",
			env={"LINDA_WINE_BRIDGE_INFO": str(infoPath)},
		)
		assert res.returncode == 0, f"{res.stdout}\n{res.stderr}"
		assert doneEvent.wait(2.0)
		info = captured[0]
		assert info["arch"] == arch
		assert info["winePid"] > 0
		assert info["exeName"].lower().endswith(".exe")
		assert info["prefixId"]
		assert "." in info["desktopNamespace"]
	finally:
		srv.stop()


@pytest.mark.parametrize("arch", ["x64", "x86"])
def test_badTokenAndBadVersionRejected(
	wineModules: tuple[Any, Any],
	winePeDir: Path,
	winePrefix: Path,
	tmp_path: Path,
	arch: str,
) -> None:
	_protocol, serverMod = wineModules
	infoPath = tmp_path / f"bridge-{arch}.json"
	srv = serverMod.WineBridgeServer(infoPath=str(infoPath), authTimeout=20.0)
	srv.start()
	try:
		good = json.loads(infoPath.read_text(encoding="utf-8"))

		badTokenPath = tmp_path / f"bad-token-{arch}.json"
		badToken = {**good, "token": "0" * len(good["token"])}
		badTokenPath.write_text(json.dumps(badToken), encoding="utf-8")

		t0 = time.monotonic()
		resBadToken = _runWine(
			winePrefix,
			_exeForArch(winePeDir, arch),
			"hello",
			env={"LINDA_WINE_BRIDGE_INFO": str(badTokenPath)},
			timeout=20.0,
		)
		assert resBadToken.returncode != 0
		assert "auth failed" in resBadToken.stderr
		assert time.monotonic() - t0 < 15.0
		assert not srv.getSessions()

		badVerPath = tmp_path / f"bad-ver-{arch}.json"
		badVer = {**good, "protocolVersion": 99}
		badVerPath.write_text(json.dumps(badVer), encoding="utf-8")

		resBadVer = _runWine(
			winePrefix,
			_exeForArch(winePeDir, arch),
			"hello",
			env={"LINDA_WINE_BRIDGE_INFO": str(badVerPath)},
			timeout=20.0,
		)
		assert resBadVer.returncode != 0

		# Valid client still succeeds after rejected attempts.
		resOk = _runWine(
			winePrefix,
			_exeForArch(winePeDir, arch),
			"hello",
			env={"LINDA_WINE_BRIDGE_INFO": str(infoPath)},
		)
		assert resOk.returncode == 0, resOk.stderr
	finally:
		srv.stop()


@pytest.mark.parametrize("arch", ["x64", "x86"])
def test_bidirectionalRpcWineToLinuxAndLinuxToWine(
	wineModules: tuple[Any, Any],
	winePeDir: Path,
	winePrefix: Path,
	tmp_path: Path,
	arch: str,
) -> None:
	protocol, serverMod = wineModules
	infoPath = tmp_path / f"bridge-{arch}.json"
	readyEvent = threading.Event()
	readySessions: list[Any] = []

	srv = serverMod.WineBridgeServer(infoPath=str(infoPath))
	srv.registerRequestHandler(
		"test.echo",
		lambda session, method, params, respond: respond(True, {"text": params["text"]}, 0, ""),
	)
	srv.registerEventListener(
		"test.ready",
		lambda session, method, params: (readySessions.append(session), readyEvent.set()),
	)
	srv.start()
	try:
		exe = _exeForArch(winePeDir, arch)
		env = {"LINDA_WINE_BRIDGE_INFO": str(infoPath)}

		# Wine -> Linux UTF-8 Polish + emoji RPC.
		utfPayload = "Zażółć gęślą jaźń 😀"
		resUtf = _runWine(winePrefix, exe, "rpc-echo", utfPayload, env=env)
		assert resUtf.returncode == 0, f"{resUtf.stdout}\n{resUtf.stderr}"
		assert json.loads(resUtf.stdout)["text"] == utfPayload

		# Wine -> Linux 128 KiB large multi-chunk frame.
		resBig = _runWine(winePrefix, exe, "rpc-echo-size", "131072", env=env)
		assert resBig.returncode == 0, f"{resBig.stdout}\n{resBig.stderr}"
		assert json.loads(resBig.stdout) == {"ok": True, "bytes": 131072}

		# Linux -> Wine bidirectional RPC + server->Wine async event push.
		proc = _spawnWine(winePrefix, exe, "bidir-serve", env=env)
		try:
			deadline = time.monotonic() + 10.0
			while not readyEvent.is_set() and time.monotonic() < deadline:
				srv.pumpAll()
				time.sleep(0.02)
			assert readyEvent.is_set(), "Wine bidir-serve never sent test.ready"
			session = readySessions[0]

			assert session.call("test.ping", {}) == {"pong": True}
			assert session.call("test.reverse", {"text": "HelloLindaWine123"}) == {
				"text": "321eniWadniLolleH"
			}
			with pytest.raises(protocol.WineRpcError) as excInfo:
				session.call("test.fail", {})
			assert excInfo.value.code == 499

			assert session.sendEvent("test.notify", {"seq": 42, "msg": utfPayload})
			assert session.call("test.shutdown", {}) == {"bye": True}
			stdout, stderr = proc.communicate(timeout=10.0)
			assert proc.returncode == 0, f"{stdout}\n{stderr}"
			summary = json.loads(stdout)
			assert summary["ok"] is True
			assert summary["events"] == [{"method": "test.notify", "params": {"seq": 42, "msg": utfPayload}}]
		finally:
			if proc.poll() is None:
				proc.kill()
				proc.wait(timeout=5.0)
	finally:
		srv.stop()


def test_lindaCoreLifecycleAndPumpEndToEnd(
	winePeDir: Path,
	winePrefix: Path,
	tmp_path: Path,
) -> None:
	"""Start real Linda (source/linda.py), connect 64-bit & 32-bit Wine clients, verify CorePump
	async event dispatch, bidirectional RPC, clean shutdown, wine-bridge.json removal, and
	assertClean()."""
	hooks = tmp_path / "hooks"
	(hooks / "globalPlugins").mkdir(parents=True)
	(hooks / "synthDrivers").symlink_to(harness.HERE / "synthDrivers")
	(hooks / "globalPlugins" / "wineE2ePlugin.py").write_text(E2E_PLUGIN, encoding="utf-8")

	infoPath = tmp_path / "live-wine-bridge.json"
	with DesktopSession(tmp_path / "desktop") as desktop:
		nvda = desktop.startNVDA(
			SESSION_CONFIG,
			env={
				"LINDA_TEST_HOOKS_DIR": str(hooks),
				"LINDA_WINE_BRIDGE_INFO": str(infoPath),
			},
		)
		deadline = time.monotonic() + STARTUP_BOUND
		while not infoPath.is_file():
			assert time.monotonic() < deadline and nvda.process.poll() is None, nvda.describe()
			time.sleep(0.05)

		bridgeMeta = json.loads(infoPath.read_text(encoding="utf-8"))
		token = bridgeMeta["token"]
		env = {"LINDA_WINE_BRIDGE_INFO": str(infoPath)}

		for arch in ("x64", "x86"):
			exe = _exeForArch(winePeDir, arch)
			echo = _runWine(winePrefix, exe, "rpc-echo", f"live-{arch}", env=env)
			assert echo.returncode == 0, f"{echo.stdout}\n{echo.stderr}"
			assert json.loads(echo.stdout) == {"text": f"live-{arch}", "arch": arch}

			mark = desktop.mark()
			bidir = _runWine(winePrefix, exe, "bidir-serve", env=env)
			assert bidir.returncode == 0, f"{bidir.stdout}\n{bidir.stderr}"
			label = "sixtyfour" if arch == "x64" else "thirtytwo"
			desktop.expect(f"Wine bridge active {label}", since=mark, timeout=10.0)

		desktop.close()
		assert nvda.process.returncode == 0, nvda.describe()
		nvda.assertClean(logNames=("nvda.log",))
		assert not infoPath.exists(), "wine-bridge.json lingered after Linda shutdown"
		assert token not in nvda.text("nvda.log"), "bridge auth token leaked into nvda.log"


@pytest.mark.parametrize("arch", ["x64", "x86"])
def test_shmBulkTransfer(
	wineModules: tuple[Any, Any],
	winePeDir: Path,
	winePrefix: Path,
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	arch: str,
) -> None:
	_protocol, serverMod = wineModules
	xdgRun = tmp_path / f"xdg-shm-{arch}"
	xdgRun.mkdir(mode=0o700)
	monkeypatch.setenv("XDG_RUNTIME_DIR", str(xdgRun))
	infoPath = tmp_path / f"bridge-shm-{arch}.json"

	srv = serverMod.WineBridgeServer(infoPath=str(infoPath))
	reported: list[dict[str, Any]] = []
	srv.registerRequestHandler(
		"test.shmDone",
		lambda session, method, params, respond: (
			reported.append(params),
			respond(True, {"ok": True}, 0, ""),
		),
	)
	srv.start()
	try:
		totalSize = 1024 * 1024
		half = totalSize // 2
		shmPath = srv.createShmFile(totalSize, tag=arch)
		inData = bytes((i * 17 + 3) & 0xFF for i in range(half))
		expectedInHash = _fnv1a64(inData)

		with open(shmPath, "r+b") as f, mmap.mmap(f.fileno(), totalSize) as mm:
			mm[:half] = inData
			mm.flush()

		res = _runWine(
			winePrefix,
			_exeForArch(winePeDir, arch),
			"shm-xfer",
			shmPath,
			str(totalSize),
			env={"LINDA_WINE_BRIDGE_INFO": str(infoPath)},
		)
		assert res.returncode == 0, f"{res.stdout}\n{res.stderr}"
		assert json.loads(res.stdout) == {"ok": True}
		assert len(reported) == 1
		assert reported[0]["inHash"] == expectedInHash
		assert reported[0]["halfSize"] == half

		with open(shmPath, "rb") as f, mmap.mmap(f.fileno(), totalSize, access=mmap.ACCESS_READ) as mm:
			outData = mm[half:]
		expectedOut = bytes((i * 31 + 7) & 0xFF for i in range(half))
		assert outData == expectedOut
		assert reported[0]["outHash"] == _fnv1a64(outData)
	finally:
		srv.stop()


@pytest.mark.parametrize("arch", ["x64", "x86"])
def test_disconnectWakesPendingWaiters(
	wineModules: tuple[Any, Any],
	winePeDir: Path,
	winePrefix: Path,
	tmp_path: Path,
	arch: str,
) -> None:
	_protocol, serverMod = wineModules
	infoPath = tmp_path / f"bridge-disc-{arch}.json"
	srv = serverMod.WineBridgeServer(infoPath=str(infoPath))
	blocked = threading.Event()
	srv.registerRequestHandler(
		"test.block",
		lambda session, method, params, respond: blocked.set(),
	)
	srv.start()
	try:
		proc = _spawnWine(
			winePrefix,
			_exeForArch(winePeDir, arch),
			"wait-disconnect",
			env={"LINDA_WINE_BRIDGE_INFO": str(infoPath)},
		)
		try:
			assert blocked.wait(10.0), "Wine client did not reach test.block"
			t0 = time.monotonic()
			srv.stop()
			stdout, stderr = proc.communicate(timeout=10.0)
			assert time.monotonic() - t0 < 5.0
			assert proc.returncode == 0, f"{stdout}\n{stderr}"
			assert json.loads(stdout) == {"disconnected": True}
		finally:
			if proc.poll() is None:
				proc.kill()
				proc.wait(timeout=5.0)
	finally:
		srv.stop()


def _closedSoon(s: socket.socket, within: float) -> bool:
	"""Whether the server closes s within the time, reading nothing from it."""
	deadline = time.monotonic() + within
	s.settimeout(0.05)
	while time.monotonic() < deadline:
		try:
			if s.recv(1, socket.MSG_PEEK) == b"":
				return True
		except TimeoutError:
			pass
		except OSError:
			return True
	return False


def test_unauthenticatedConnectionsArePendingFewAtOnce(
	wineModules: tuple[Any, Any],
	tmp_path: Path,
) -> None:
	"""Connections that have not said hello are taken MAX_PENDING_CLIENTS at a time, below the limit of
	clients, so that a local process cannot hold every slot a bridge needs."""
	_protocol, serverMod = wineModules
	srv = serverMod.WineBridgeServer(infoPath=str(tmp_path / "pending.json"), authTimeout=5.0)
	srv.start()
	sockets: list[socket.socket] = []
	try:
		for _ in range(serverMod.MAX_PENDING_CLIENTS + 4):
			sockets.append(socket.create_connection(("127.0.0.1", srv.port), timeout=1.0))
			time.sleep(0.02)
		closed = sum(_closedSoon(s, 0.3) for s in sockets[serverMod.MAX_PENDING_CLIENTS :])
		assert closed == 4, f"{closed} of the connections past the pending limit were closed"
	finally:
		for s in sockets:
			s.close()
		srv.stop()


def test_anOversizedHelloIsRefusedUnread(
	wineModules: tuple[Any, Any],
	tmp_path: Path,
) -> None:
	"""A hello that says it is larger than MAX_HELLO_SIZE is refused as its header comes, rather than
	the server reading up to the 16 MiB a frame from a bridge may hold."""
	protocol, serverMod = wineModules
	srv = serverMod.WineBridgeServer(infoPath=str(tmp_path / "large.json"), authTimeout=5.0)
	srv.start()
	sock = socket.create_connection(("127.0.0.1", srv.port), timeout=1.0)
	try:
		sock.sendall(protocol.HEADER_STRUCT.pack(serverMod.MAX_HELLO_SIZE + 1))
		assert _closedSoon(sock, 1.0), "the oversized hello was waited for"
	finally:
		sock.close()
		srv.stop()


def test_shmFilesNotTakenGoAndNoneAreMadeWhileStopping(
	wineModules: tuple[Any, Any],
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	"""A shared-memory file the bridge asked for and never sent the update of goes once SHM_MAX_AGE has
	passed, rather than lasting the session in the runtime directory; and none is made once the server
	is stopping, after its files were removed."""
	_protocol, serverMod = wineModules
	xdgRun = tmp_path / "xdg-shm-age"
	xdgRun.mkdir(mode=0o700)
	monkeypatch.setenv("XDG_RUNTIME_DIR", str(xdgRun))
	srv = serverMod.WineBridgeServer(infoPath=str(tmp_path / "age.json"))
	srv.start()
	try:
		old = srv.createShmFile(4096, tag="old")
		srv._shmPaths[old] -= serverMod.SHM_MAX_AGE + 1
		new = srv.createShmFile(4096, tag="new")
		assert not os.path.exists(old) and not srv.hasShmFile(old)
		assert os.path.exists(new) and srv.hasShmFile(new)
	finally:
		srv.stop()
	assert not os.path.exists(new)
	srv._stopping = True
	assert srv.createShmFile(4096, tag="late") == ""


def test_aReusedLinuxPidIsNoLongerTakenForWine(wineModules: tuple[Any, Any]) -> None:
	"""A Linux process ID taken for a Wine process's is forgotten once a process that started at another
	time has it, as a native program the ID was given to again, whose focus would otherwise be taken
	for Wine's and dropped; one still the same process stays known."""
	from linuxPlatform.wine import manager

	child = subprocess.Popen(["sleep", "30"])
	try:
		manager.registerWineLinuxPid(child.pid)
		assert manager.isKnownWineLinuxPid(child.pid)
		assert manager.isKnownWineLinuxPid(child.pid)
		# Another process given the same ID: its start time is not the one the Wine process had.
		manager._pidStartTimes[child.pid] = b"1"
		assert not manager.isKnownWineLinuxPid(child.pid)
		assert child.pid not in manager._knownWineLinuxPids
	finally:
		child.kill()
		child.wait()
		manager._knownWineLinuxPids.discard(child.pid)
		manager._pidStartTimes.pop(child.pid, None)


def test_secureModeDisablesGlobalServerAndPumpIsNoop(
	wineModules: tuple[Any, Any],
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	_protocol, serverMod = wineModules
	serverMod.stop()
	infoPath = tmp_path / "secure-bridge.json"
	monkeypatch.setenv("LINDA_WINE_BRIDGE_INFO", str(infoPath))
	monkeypatch.delenv("LINDA_WINE_BRIDGE", raising=False)
	monkeypatch.setitem(
		sys.modules,
		"globalVars",
		types.SimpleNamespace(appArgs=types.SimpleNamespace(secure=True)),
	)

	serverMod.start()
	assert not serverMod.isRunning()
	assert serverMod.getServer() is None
	assert not infoPath.exists()
	serverMod.pumpAll()
	serverMod.stop()


@pytest.mark.parametrize(
	"badSocket",
	[
		"0.0.0.0:12345",
		"192.168.1.10:12345",
		"example.com:12345",
		"[::1]:12345",
		"127.0.0.2:12345",
		"127.0.0.1:65536",
		"127.0.0.1:-1",
		"notaport",
	],
)
def test_bindOverrideRejectsNonLoopbackAndInvalidPorts(
	wineModules: tuple[Any, Any],
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	badSocket: str,
) -> None:
	_protocol, serverMod = wineModules
	infoPath = tmp_path / "bad-bind.json"
	monkeypatch.setenv("LINDA_WINE_BRIDGE_INFO", str(infoPath))
	monkeypatch.setenv("LINDA_WINE_BRIDGE_SOCKET", badSocket)
	monkeypatch.delenv("LINDA_WINE_BRIDGE", raising=False)

	with pytest.raises(ValueError):
		serverMod.parseBindOverride()

	srv = serverMod.WineBridgeServer()
	with pytest.raises(ValueError):
		srv.start()
	assert not infoPath.exists()


def test_runtimeDirPermissionAndSymlinkRejectedAtStart(
	wineModules: tuple[Any, Any],
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	_protocol, serverMod = wineModules
	monkeypatch.delenv("LINDA_WINE_BRIDGE_INFO", raising=False)

	xdgPerm = tmp_path / "xdg-perm"
	xdgPerm.mkdir(mode=0o700)
	monkeypatch.setenv("XDG_RUNTIME_DIR", str(xdgPerm))
	srv = serverMod.WineBridgeServer()
	lindaDir = xdgPerm / "linda"
	assert lindaDir.is_dir()
	os.chmod(lindaDir, 0o777)
	with pytest.raises(PermissionError):
		srv.start()
	assert not (lindaDir / "wine-bridge.json").exists()

	xdgSym = tmp_path / "xdg-sym"
	xdgSym.mkdir(mode=0o700)
	symTarget = tmp_path / "sym-target"
	symTarget.mkdir(mode=0o700)
	(xdgSym / "linda").symlink_to(symTarget)
	monkeypatch.setenv("XDG_RUNTIME_DIR", str(xdgSym))
	with pytest.raises(PermissionError):
		serverMod.WineBridgeServer().start()
	assert not (symTarget / "wine-bridge.json").exists()


def test_lindaStartsCleanlyWhenWineBridgeBindFails(tmp_path: Path) -> None:
	infoPath = tmp_path / "busy-bridge.json"
	with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
		blocker.bind(("127.0.0.1", 0))
		blocker.listen(1)
		busyPort = blocker.getsockname()[1]

		with DesktopSession(tmp_path / "desktop") as desktop:
			nvda = desktop.startNVDA(
				SESSION_CONFIG,
				env={
					"LINDA_WINE_BRIDGE_SOCKET": f"127.0.0.1:{busyPort}",
					"LINDA_WINE_BRIDGE_INFO": str(infoPath),
				},
			)
			deadline = time.monotonic() + STARTUP_BOUND
			while "NVDA initialized" not in nvda.text("nvda.log"):
				assert time.monotonic() < deadline and nvda.process.poll() is None, nvda.describe()
				time.sleep(0.05)

			logText = nvda.text("nvda.log")
			assert "Failed to start Wine bridge server" in logText
			assert "core failure" not in logText
			assert not infoPath.exists()
			desktop.close()
			assert nvda.process.returncode == 0, nvda.describe()


def test_shmCreateAndRemoveValidation(
	wineModules: tuple[Any, Any],
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	_protocol, serverMod = wineModules
	xdgRun = tmp_path / "xdg-shm-val"
	xdgRun.mkdir(mode=0o700)
	monkeypatch.setenv("XDG_RUNTIME_DIR", str(xdgRun))

	srv = serverMod.WineBridgeServer(infoPath=str(tmp_path / "shm-val.json"))
	try:
		for badSize in (True, False, 0, -1, 1.5, "4096"):
			with pytest.raises(ValueError):
				srv.createShmFile(badSize)

		for badTag in ("", "../x", "a/b", "a\\b", "a\x00b", "a\nb", "bad tag", 123):
			with pytest.raises(ValueError):
				srv.createShmFile(4096, tag=badTag)

		shmPath = srv.createShmFile(4096, tag="valid_Tag-1")
		assert Path(shmPath).is_file()
		assert stat.S_IMODE(Path(shmPath).stat().st_mode) == 0o600

		unrelated = tmp_path / "do_not_delete.txt"
		unrelated.write_text("KEEP_ME", encoding="utf-8")
		srv.removeShmFile(str(unrelated))
		assert unrelated.is_file()
		assert unrelated.read_text(encoding="utf-8") == "KEEP_ME"

		srv.removeShmFile(shmPath)
		assert not Path(shmPath).exists()
	finally:
		srv.stop()
