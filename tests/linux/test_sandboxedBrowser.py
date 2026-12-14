"""Browse mode in a browser whose own accessibility server cannot be reached, as in Steam's container
and in Flatpak: issue 6.

A program run by pressure-vessel or Flatpak has a runtime directory of its own, and the socket it
offers in answer to GetApplicationBusAddress is in there, where nothing outside can connect to it.
Under Flatpak its name on the accessibility bus also belongs to the proxy between it and the bus,
xdg-dbus-proxy, not to the process that holds the socket. Everything it offers over the bus still
works. Here a real browser is put in the same place with bubblewrap: its runtime directory is a
private one, which holds only the accessibility bus's socket, or its bus is proxied with the filter
Flatpak gives that proxy, or both. Browse mode must start, read the page and move by single letters,
all over the bus, and the log must say once which way the program is read and why.

LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_sandboxedBrowser.py
"""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import chromiumSession
import harness
import pytest
import webSession
from containerSandbox import sandboxed
from desktopSession import DesktopSession
from webSteps import EXIT_BOUND, STARTUP_BOUND, TIMED_SPEECH, step, stopReading

#: What the engine logs when a program's own server could not be used and it reads it over the bus.
OVER_THE_BUS = "over the accessibility bus, which is slower, because its peer-to-peer server at"
#: What the engine logs when it reads a program over its own server.
PEER_TO_PEER = "over its own peer-to-peer connection because"
#: What NVDA says of a document the engine could not render.
NO_BROWSE_MODE = "No browse mode for this document"


@dataclass
class Session:
	desktop: DesktopSession
	nvda: harness.Launch
	browser: webSession.FirefoxProcess
	directory: Path


def startSandboxedChromium(desktop: DesktopSession, page: str, **where: bool) -> webSession.FirefoxProcess:
	"""Chromium on page, a name under webSession.PAGES, in a sandbox as sandboxed makes it."""
	profile = desktop.directory / f"chromium{len(desktop._apps)}"
	profile.mkdir()
	command = [
		"chromium",
		f"--user-data-dir={profile}",
		*chromiumSession.CHROMIUM_SWITCHES,
		webSession.pageURL(page),
	]
	process = chromiumSession._start(
		desktop,
		sandboxed(command, **where),
		window=f"{webSession._pageTitle(page)}{chromiumSession.CHROMIUM_TITLE_SUFFIX}",
		logName=f"{profile.name}.log",
	)
	process.profile = profile
	return process


def _session(directory: Path, start, **where: bool) -> Iterator[Session]:
	webSession.requireBrowseLibraries()
	with DesktopSession(directory / "desktop") as desktop:
		chromiumSession.clearAccessibilityStatus()
		nvda = desktop.startNVDA(webSession.BROWSE_CONFIG, env=TIMED_SPEECH)
		nvda.waitForLog("NVDA initialized", STARTUP_BOUND)
		browser = start(desktop, "usable.html", **where)
		yield Session(desktop, nvda, browser, directory)


@pytest.fixture(scope="class")
def steamLike(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Session]:
	yield from _session(
		tmp_path_factory.mktemp("steamLike"),
		startSandboxedChromium,
		privateRuntime=True,
		proxied=False,
	)


def assertReadOverTheBus(session: Session, reason: str) -> None:
	"""The log says once that the browser is read over the bus, because of reason, and never that its
	document could not be rendered."""
	log = session.nvda.text("nvda.log")
	lines = [line for line in log.splitlines() if "Browse mode reads" in line]
	assert len(lines) == 1, lines
	assert OVER_THE_BUS in lines[0], lines[0]
	assert reason in lines[0], lines[0]
	assert "The engine could not render the document" not in log
	assert NO_BROWSE_MODE not in session.nvda.spokenTexts()


def readsThePage(session: Session) -> None:
	"""The page is read as it loads, and its headings and links are found by their letters."""
	session.desktop.expect(
		"heading level 1 Welcome",
		"This page tests browse mode.",
		since=0,
		timeout=STARTUP_BOUND,
	)
	stopReading(session)
	step(session, "ctrl+Home", "heading level 1 Welcome")
	step(session, "h", "News heading level 2")
	step(session, "h", "Contact heading level 2")
	step(session, "shift+h", "News heading level 2")
	step(session, "ctrl+Home", "heading level 1 Welcome")
	step(session, "k", "the news same page link")
	step(session, "k", "the second page link")


class TestSteamLike:
	"""Chromium with a runtime directory of its own, as pressure-vessel runs Steam's interface, which
	is what issue 6 reported: its own server's socket is not there outside."""

	@pytest.fixture
	def session(self, steamLike: Session) -> Session:
		return steamLike

	def test_browseModeReadsThePage(self, session: Session):
		readsThePage(session)
		assertReadOverTheBus(session, "No such file or directory")

	def test_exitIsClean(self, session: Session):
		step(session, "Insert+q", "Exit Linda…")
		session.desktop.press("Return")
		session.nvda.waitForExit(EXIT_BOUND)
		assert session.nvda.process.returncode == 0, session.nvda.describe()
		session.nvda.assertClean(logNames=("nvda.log",))
		assertReadOverTheBus(session, "No such file or directory")


@pytest.mark.parametrize(
	("privateRuntime", "reason"),
	[
		# Flatpak: the socket is in a runtime directory of its own, and the name is the proxy's.
		(True, "No such file or directory"),
		# Only the bus proxied: the socket is there, and held by another process than the name's.
		(False, "is served by process"),
	],
	ids=["flatpakLike", "proxiedBusOnly"],
)
def test_chromiumBehindFlatpaksProxy(tmp_path: Path, privateRuntime: bool, reason: str):
	for session in _session(tmp_path, startSandboxedChromium, privateRuntime=privateRuntime, proxied=True):
		readsThePage(session)
		assertReadOverTheBus(session, reason)


def test_aBrowserOutsideAnySandboxIsReadPeerToPeer(tmp_path: Path):
	for session in _session(tmp_path, chromiumSession.startChromium):
		readsThePage(session)
		log = session.nvda.text("nvda.log")
		lines = [line for line in log.splitlines() if "Browse mode reads" in line]
		assert len(lines) == 1 and PEER_TO_PEER in lines[0], lines
