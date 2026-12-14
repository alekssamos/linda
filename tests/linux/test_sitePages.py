"""Browse mode on pages laid out as the kinds of site people read, for the gross things only: the page
is read from the top soon after it opens, quick navigation finds a heading, the log has no error and
NVDA exits cleanly.

	nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_sitePages.py

The pages stand in for an encyclopedia's article, a page of widget patterns, a search engine's plain
results and a reference's documentation, which these tests once loaded from the live sites (issue
114): each has its site's skip links, menus, landmarks, search forms, tables and figures. They are
served from the rig's loopback in parts, as a site sends a page, and one NVDA and Firefox go to each
in turn from the address bar, and nothing is typed into them.
"""

import time
from collections.abc import Iterator
from dataclasses import dataclass

import harness
import pytest
import webSession
from desktopSession import DesktopSession

#: The pages, under fixtures/web: a long article, a page of widget patterns, plain search results and
#: documentation with landmarks.
SITES = {
	"article": "siteArticle.html",
	"widgetPatterns": "siteWidgetPatterns.html",
	"plainSearchResults": "siteSearchResults.html",
	"developerDocumentation": "siteDocumentation.html",
}
#: Seconds from NVDA's start to its being ready, and from Return in the address bar to the page being
#: read.
STARTUP_BOUND = 60.0
READ_BOUND = 15.0
#: Records the reading of the page must have given by then, the page's name among them.
READ_RECORDS = 3
#: Seconds a key has to be answered.
KEY_BOUND = 5.0
SETTLE = 1.0
#: What Firefox's address bar says of itself as it takes the focus.
ADDRESS_BAR = "enter address"


@dataclass
class Session:
	desktop: DesktopSession
	nvda: harness.Launch
	pages: webSession.PageServer


@pytest.fixture(scope="module")
def session(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Session]:
	webSession.requireBrowseLibraries()
	directory = tmp_path_factory.mktemp("sitePages")
	with DesktopSession(directory / "desktop") as desktop, webSession.servePages() as pages:
		nvda = desktop.startNVDA(webSession.BROWSE_CONFIG)
		nvda.waitForLog("NVDA initialized", STARTUP_BOUND)
		webSession.startFirefox(desktop, "basic.html")
		nvda.waitForLog("Buffer rendered", READ_BOUND)
		yield Session(desktop, nvda, pages)


def _rendered(session: Session) -> int:
	return session.nvda.text("nvda.log").count("Buffer rendered")


@pytest.mark.parametrize("site", SITES.values(), ids=SITES.keys())
def test_siteIsReadAndNavigated(session: Session, site: str):
	desktop = session.desktop
	desktop.press("Control_L")
	mark = desktop.mark()
	desktop.press("ctrl+l")
	deadline = time.monotonic() + KEY_BOUND
	while not any(ADDRESS_BAR in text for text in desktop.spokenSince(mark)):
		assert time.monotonic() < deadline, f"no address bar: {desktop.spokenSince(mark)}"
		time.sleep(0.05)
	time.sleep(SETTLE)
	desktop.typeText(session.pages.url(site))
	time.sleep(SETTLE)
	rendered = _rendered(session)
	mark = desktop.mark()
	desktop.press("Return")
	deadline = time.monotonic() + READ_BOUND
	# Speech leaves out the bar some titles put between their parts.
	title = webSession._pageTitle(site).split("|")[0].strip()

	def reading() -> list[str]:
		spoken = desktop.spokenSince(mark)
		named = [i for i, text in enumerate(spoken) if title in text]
		return spoken[named[0] :] if named else []

	while (_rendered(session) == rendered or len(reading()) < READ_RECORDS) and time.monotonic() < deadline:
		time.sleep(0.1)
	assert _rendered(session) > rendered, f"no buffer for {site} within {READ_BOUND} s"
	assert len(reading()) >= READ_RECORDS, (
		f"the page was not read within {READ_BOUND} s: {desktop.spokenSince(mark)}"
	)
	desktop.press("Control_L")
	time.sleep(SETTLE)
	mark = desktop.mark()
	desktop.press("control+Home")
	time.sleep(SETTLE)
	desktop.press("h")
	deadline = time.monotonic() + KEY_BOUND
	while not any("heading" in text for text in desktop.spokenSince(mark)) and time.monotonic() < deadline:
		time.sleep(0.1)
	heard = desktop.spokenSince(mark)
	assert any("heading level" in text for text in heard), f"h found no heading: {heard}"


def test_exitIsClean(session: Session):
	desktop, nvda = session.desktop, session.nvda
	mark = desktop.mark()
	desktop.press("Insert+q")
	desktop.expect("Exit Linda…", since=mark, timeout=KEY_BOUND)
	time.sleep(SETTLE)
	desktop.press("Return")
	nvda.waitForExit(10)
	assert nvda.process.returncode == 0, nvda.describe()
	nvda.assertClean(logNames=("nvda.log",))
