"""A Flatpak browser on the Wayland route: Firefox with its accessibility bus reached through
xdg-dbus-proxy, both in a Flatpak app's scope. Its name on the bus is the proxy's connection, so the
process the bus records for it is the proxy's. The capture feed and NVDA's own objects must both find
Firefox itself behind the proxy and name the same process, and browse mode's letters must then be
Linda's in the page. test_processIdentity holds a proxy that no Flatpak scope holds.

Under Mutter and sway, through tests/linux/wayland-gate SCRATCH, or one of them:

	LINDA_RIG_COMPOSITOR=sway nix develop . -c tests/linux/rig python3 -m pytest -q -s tests/linux/test_waylandProxyApp.py
"""

import json
import time
from collections.abc import Iterator
from pathlib import Path

import chromiumSession
import harness
import keysPage as browseKeys
import pytest
import webSession
from containerSandbox import sandboxed
from waylandSession import (
	USABLE_WALK,
	WaylandLinda,
	lettersKept,
	processNamed,
	sessionName,
	socketDir,  # noqa: F401
	waitForTheWholePage,
	waylandLinda,
)

pytestmark = pytest.mark.rigSession("wayland")

#: Seconds for Linda's focus and the feed's foreground to agree that the page has the keyboard.
AGREE_BOUND = 10.0

#: Records, every 200 ms as JSON lines in the file LINDA_IDENTITY_PROBE names, the process NVDA's focus
#: and its application hold and the one the capture feed has for its foreground, with the capture
#: state the kernel source reads.
IDENTITY_PROBE = """\
import json
import os
import time

import api
import globalPluginHandler
import wx
from linuxPlatform import inputHook

PATH = os.environ.get("LINDA_IDENTITY_PROBE")


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def __init__(self):
		super().__init__()
		if not PATH:
			return
		self.timer = wx.Timer()
		self.timer.Bind(wx.EVT_TIMER, self.poll)
		self.timer.Start(200)

	def poll(self, evt):
		feed = getattr(getattr(inputHook._source, "_environment", None), "feed", None)
		if feed is None:
			return
		focus = api.getFocusObject()
		foreground = feed.foreground
		state = feed.captureState
		line = {
			"t": time.monotonic(),
			"focus": focus.processID if focus is not None else None,
			"appModule": focus.appModule.processID if focus is not None and focus.appModule else None,
			"feed": foreground[2] if foreground is not None else None,
			"mode": state.mode,
			"windowProcess": state.windowProcess,
			"processID": state.processID,
			"focused": state.focused,
		}
		with open(PATH, "a", encoding="utf-8") as out:
			out.write(json.dumps(line) + "\\n")
"""


#: With LINDA_TEST_FLATPAK_ROOT naming a directory, the test's xdg-dbus-proxy, the sandbox that runs it
#: and every process that sandbox starts are in the scope of an instance of the app
#: LINDA_TEST_FLATPAK_APP names, as Flatpak runs an app: the directory stands for the cgroup hierarchy,
#: in which the scope lists them. The rig has no systemd to make a scope with, and the Linda under test
#: may read no more of another process than anyone may: its stat, comm and command line.
FLATPAK_SCOPE = """\
import os

import globalPluginHandler
from linuxPlatform import processes

ROOT = os.environ.get("LINDA_TEST_FLATPAK_ROOT")
#: The proxy sandboxed() starts listens on a socket in a directory named so.
PROXY_SOCKET = b"a11y-bus-proxy-"


def read(processID, name):
	try:
		with open(f"/proc/{processID}/{name}", "rb") as file:
			return file.read()
	except OSError:
		return b""


def parentOf(processID):
	fields = read(processID, "stat").rsplit(b")", 1)[-1].split()
	return int(fields[1]) if len(fields) > 1 else 0


def running():
	return [int(entry) for entry in os.listdir("/proc") if entry.isdecimal()]


def sandboxes():
	\"\"\"The sandboxes the test's proxies were started beside: each proxy's parent.\"\"\"
	return {
		parentOf(processID)
		for processID in running()
		if read(processID, "comm").strip() == b"xdg-dbus-proxy" and PROXY_SOCKET in read(processID, "cmdline")
	}


def inScope(processID, roots):
	for _level in range(32):
		if processID in roots:
			return True
		if processID <= 1:
			return False
		processID = parentOf(processID)
	return False


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def __init__(self):
		super().__init__()
		if not ROOT:
			return
		scope = "/app.slice/app-flatpak-" + os.environ["LINDA_TEST_FLATPAK_APP"] + "-1.scope"
		original = processes._cgroupOf

		def cgroupOf(processID):
			roots = sandboxes()
			if not inScope(processID, roots):
				return original(processID)
			members = [member for member in running() if inScope(member, roots)]
			os.makedirs(ROOT + scope, exist_ok=True)
			with open(ROOT + scope + "/cgroup.procs", "w") as procs:
				procs.write("".join(f"{member}\\n" for member in members))
			return scope

		processes._cgroupOf = cgroupOf
		processes.cgroupRoot = ROOT
"""


def startProxiedBrowser(session: WaylandLinda) -> webSession.FirefoxProcess:
	"""Firefox on the usable page as a Wayland client, its accessibility bus reached only through
	xdg-dbus-proxy with Flatpak's filter."""
	desktop = session.desktop
	profile = desktop.directory / f"firefox{len(desktop._apps)}"
	profile.mkdir()
	(profile / "user.js").write_text(webSession.USER_JS.read_text())
	command = [
		"env",
		"-u",
		"DISPLAY",
		"-u",
		"XAUTHORITY",
		"MOZ_ENABLE_WAYLAND=1",
		"MOZ_CRASHREPORTER_DISABLE=1",
		"firefox",
		"--no-remote",
		"--new-instance",
		"--profile",
		str(profile),
		webSession.pageURL("usable.html"),
	]
	window = f"{webSession._pageTitle('usable.html')} — Mozilla Firefox"
	# Its own runtime directory too, as Flatpak gives, would hide the compositor's socket in it.
	return chromiumSession._start(
		desktop,
		sandboxed(command, privateRuntime=False, proxied=True),
		window=window,
		logName=f"{profile.name}.log",
	)


def identities(path: Path) -> list[dict]:
	if not path.exists():
		return []
	return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.fixture
def session(tmp_path: Path, socketDir: Path) -> Iterator[WaylandLinda]:  # noqa: F811
	webSession.requireBrowseLibraries()
	with waylandLinda(tmp_path, socketDir, probe=False) as found:
		yield found


def test_aFlatpakBrowsersOwnProcessIsTheSameToTheFeedAndToNVDA(session: WaylandLinda, tmp_path: Path):
	# As Flatpak runs it: its proxy in its app's scope, behind which NVDA and the feed both find the
	# browser itself, and browse mode's letters are Linda's in the page.
	probe = tmp_path / "identity.jsonl"
	chromiumSession.clearAccessibilityStatus()
	nvda = session.start(
		browseKeys.browseConfig(tmp_path),
		plugins={
			"browseKeysProbe": browseKeys.PROBE_PLUGIN,
			"identityProbe": IDENTITY_PROBE,
			"flatpakScope": FLATPAK_SCOPE,
		},
		env={
			"LINDA_IDENTITY_PROBE": str(probe),
			"LINDA_TEST_FLATPAK_ROOT": str(tmp_path / "cgroup"),
			"LINDA_TEST_FLATPAK_APP": "org.mozilla.firefox",
		},
	)
	startProxiedBrowser(session)
	nvda.waitForLog("Buffer rendered", browseKeys.BUFFER_BOUND)
	browseKeys.waitForCapture(nvda, "browse", timeout=browseKeys.BUFFER_BOUND)
	deadline = time.monotonic() + AGREE_BOUND
	while not (agreed := [r for r in identities(probe) if r["mode"] == "browse" and r["focused"]]):
		assert time.monotonic() < deadline, identities(probe)[-5:]
		time.sleep(0.2)
	record = agreed[-1]
	proxies = processNamed("xdg-dbus-proxy")
	print(f"{sessionName()}: Flatpak scope, firefox: {record}; xdg-dbus-proxy processes {proxies}")
	assert record["feed"] == record["focus"] == record["appModule"], record
	assert record["windowProcess"] == record["processID"] == record["feed"], record
	assert record["feed"] not in proxies, (record, proxies)
	waitForTheWholePage(session, USABLE_WALK[0])
	lettersKept(session, USABLE_WALK)
	session.quit()
	assert harness.nvdaLogErrorRecords(nvda.text("nvda.log")) == []
