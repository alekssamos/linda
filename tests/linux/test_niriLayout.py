"""The layout in use in a niri session, read from niri's event stream: layout descriptions named again
through xkbcommon's registry, the group followed as niri switches it, the stream asked for again when niri
ends it, and nothing of the windows it tells of logged.

Each test runs the feed in a child against a stand-in that sends what niri 26.04 sends. Run under the rig:

	nix develop . -c tests/linux/rig python3 -m pytest tests/linux/test_niriLayout.py

The last runs niri itself, in a window of the rig's headless Mutter, when LINDA_TEST_NIRI names the program:

	LINDA_RIG_COMPOSITOR=mutter LINDA_TEST_NIRI=/usr/bin/niri tests/linux/rig python3 -m pytest tests/linux/test_niriLayout.py
"""

import json
import os
from pathlib import Path

import harness
import pytest
from layoutStandIn import noSystemBus
from niriSession import niriSession

TITLE = "a window's title nobody else should read"

PRELUDE = r"""
import json, os, socket, tempfile, threading, time
from logHandler import log
log.setLevel(log.DEBUG)
from linuxPlatform.keys import desktopLayout, niriLayout, waylandKeymap

niriLayout.RETRY_SECONDS = 0.05
TITLE = "a window's title nobody else should read"
WINDOW = {"id": 1, "title": TITLE, "app_id": "editor", "pid": 1, "workspace_id": 1, "is_focused": True}


class FakeNiri:
	def __init__(self, names, current=0, refuses=False):
		self.names, self.current, self.refuses = names, current, refuses
		self.requests, self.clients = [], []
		self.path = os.path.join(tempfile.mkdtemp(prefix="niri", dir="/tmp"), "niri.wayland-1.1.sock")
		self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
		self.server.bind(self.path)
		self.server.listen()
		threading.Thread(target=self._accept, name="fakeNiri", daemon=True).start()

	def _accept(self):
		while True:
			try:
				client, _address = self.server.accept()
			except OSError:
				return
			self.requests.append(client.makefile("r").readline())
			if self.refuses:
				self._send(client, {"Err": "error parsing request"})
				continue
			self._send(client, {"Ok": "Handled"})
			self._send(client, {"WorkspacesChanged": {"workspaces": []}})
			self._send(client, {"WindowsChanged": {"windows": [WINDOW]}})
			self._send(client, self._layouts())
			self._send(client, {"ConfigLoaded": {"failed": False}})
			self.clients.append(client)

	def _layouts(self):
		return {"KeyboardLayoutsChanged": {
			"keyboard_layouts": {"names": self.names, "current_idx": self.current}
		}}

	def _send(self, client, event):
		client.sendall(json.dumps(event).encode() + b"\n")

	def emit(self, event):
		for client in self.clients:
			self._send(client, event)

	def switch(self, index):
		self.current = index
		self.emit({"KeyboardLayoutSwitched": {"idx": index}})

	def configure(self, names):
		self.names, self.current = names, 0
		self.emit(self._layouts())

	def hangUp(self):
		clients, self.clients = self.clients, []
		for client in clients:
			client.shutdown(socket.SHUT_RDWR)
			client.close()

	def end(self):
		self.server.shutdown(socket.SHUT_RDWR)
		self.server.close()
		os.unlink(self.path)
		self.hangUp()


def until(condition, seconds=5):
	deadline = time.monotonic() + seconds
	while not condition() and time.monotonic() < deadline:
		time.sleep(0.01)
	return bool(condition())


def plain(snapshot):
	return [snapshot.names[2], snapshot.names[3], snapshot.group, snapshot.source]


def threads():
	return [t.name for t in threading.enumerate() if t.name == "lindaKeyboardLayout"]


changes = []


def onChange(snapshot):
	changes.append(plain(snapshot))

"""


def runNiri(tmp_path: Path, code: str, env: dict[str, str] | None = None) -> harness.ChildResult:
	result = harness.runChild(tmp_path, PRELUDE + code, env={**noSystemBus(), **(env or {})}, recordLevel=10)
	result.assertClean()
	assert TITLE not in json.dumps([e for e in result.events if e["kind"] == "log"])
	return result


@pytest.mark.rigSession("x11")
def test_theLayoutInUseIsFollowed(tmp_path: Path):
	result = runNiri(
		tmp_path,
		r"""
niri = FakeNiri(["English (US)", "Russian", "Polish (programmer Dvorak)"], current=1)
os.environ["NIRI_SOCKET"] = niri.path
feed = desktopLayout.create("niri")
result = {"first": plain(feed.start(onChange)), "saysGroup": waylandKeymap.saysGroup(feed)}
until(lambda: niri.clients)
niri.switch(0)
niri.emit({"WindowOpenedOrChanged": {"window": WINDOW}})
niri.switch(2)
result["switched"] = until(lambda: len(changes) == 2)
niri.configure(["Russian (phonetic)"])
result["configured"] = until(lambda: len(changes) == 3)
feed.stop()
result.update(changes=changes, requests=niri.requests, threads=threads())
""",
	)
	names = ["us,ru,pl", ",,dvp"]
	assert result.value["first"] == [*names, 1, "niri"]
	assert result.value["saysGroup"] is True
	assert result.value["switched"] and result.value["configured"]
	assert result.value["changes"][:2] == [[*names, 0, "niri"], [*names, 2, "niri"]]
	assert result.value["changes"][2] == ["ru", "phonetic", 0, "niri"]
	assert result.value["requests"] == ['"EventStream"\n']
	assert result.value["threads"] == []


@pytest.mark.rigSession("x11")
def test_aStreamNiriEndsIsAskedForAgain(tmp_path: Path):
	"""As for a client that fell behind: a switch missed meanwhile is caught up with, and once niri itself
	has ended the feed's thread ends too."""
	result = runNiri(
		tmp_path,
		r"""
niri = FakeNiri(["English (US)", "Russian"])
feed = niriLayout.NiriLayoutFeed(niri.path)
feed.start(onChange)
until(lambda: niri.clients)
niri.current = 1
niri.hangUp()
result = {"caughtUp": until(lambda: changes == [["us,ru", ",", 1, "niri"]])}
until(lambda: niri.clients)
niri.switch(0)
result["followed"] = until(lambda: len(changes) == 2 and changes[1][2] == 0)
niri.end()
result["ended"] = until(lambda: not threads())
feed.stop()
""",
	)
	assert result.value == {"caughtUp": True, "followed": True, "ended": True}


@pytest.mark.rigSession("x11")
def test_layoutsTheRegistryDoesNotKnowKeepNirisGroup(tmp_path: Path):
	result = runNiri(
		tmp_path,
		r"""
os.environ["XKB_DEFAULT_LAYOUT"] = "us,ru"
niri = FakeNiri(["English (US)", "My own layout"], current=1)
feed = niriLayout.NiriLayoutFeed(niri.path)
result = plain(feed.start(onChange))
feed.stop()
""",
	)
	assert result.value[0] == "us,ru"
	assert result.value[2:] == [1, "environment"]


@pytest.mark.rigSession("x11")
def test_aNiriThatRefusesOrASocketLeftBehindGivesTheDesktopsLayout(tmp_path: Path):
	result = runNiri(
		tmp_path,
		r"""
os.environ["XKB_DEFAULT_LAYOUT"] = "de"
niri = FakeNiri(["Russian"], refuses=True)
os.environ["NIRI_SOCKET"] = niri.path
feed = desktopLayout.create("niri")
result = {"refused": plain(feed.start(onChange))}
feed.stop()
niri.end()
result["gone"] = niriLayout.create("GNOME") is None
result["threads"] = threads()
""",
	)
	assert result.value == {"refused": ["de", "", 0, "environment"], "gone": True, "threads": []}


NIRI_CONFIG = """
input { keyboard { xkb { layout "%s"; options "%s"; }; }; }
hotkey-overlay { skip-at-startup; }
"""


@pytest.mark.needsVariable("LINDA_TEST_NIRI")
@pytest.mark.rigSession("wayland")
def test_niriItselfIsFollowedWithTheOptionsOfItsKeymap(tmp_path: Path):
	niri = os.environ["LINDA_TEST_NIRI"]
	with niriSession(tmp_path, NIRI_CONFIG % ("us,ru", "grp:alt_shift_toggle")) as (config, environment):
		result = runNiri(
			tmp_path,
			rf"""
import subprocess

def niri(*arguments):
	subprocess.run([{niri!r}, "msg", *arguments], check=True, capture_output=True, timeout=10)

feed = desktopLayout.create("niri")
first = feed.start(lambda snapshot: changes.append([*plain(snapshot), snapshot.names[4]]))
result = {{"feed": type(feed._feed).__name__, "first": [*plain(first), first.names[4]], "repeat": first.repeat is not None}}
niri("action", "switch-layout", "next")
until(lambda: changes)
niri("action", "switch-layout", "prev")
until(lambda: len(changes) > 1)
result["switched"] = list(changes)
with open({str(config)!r}, "w") as file:
	file.write({NIRI_CONFIG % ("pl", "")!r})
niri("action", "load-config-file")
result["configured"] = until(lambda: changes and changes[-1] == ["pl", "", 0, "niri", ""])
result["last"] = changes[-1]
feed.stop()
result["threads"] = threads()
""",
			env=environment,
		)
	options = "grp:alt_shift_toggle"
	assert result.value["feed"] == "WaylandKeymapFeed"
	assert result.value["first"] == ["us,ru", ",", 0, "niri", options]
	assert result.value["repeat"] is True
	assert result.value["switched"] == [
		["us,ru", ",", 1, "niri", options],
		["us,ru", ",", 0, "niri", options],
	]
	assert result.value["configured"], result.value["last"]
	assert result.value["threads"] == []
