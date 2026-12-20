"""Browse mode in Firefox: NVDA reads a web page through its own virtual buffer, built by the engine's
renderer into NVDA's buffer storage, with every key pressed on the rig's display.

The tests share one NVDA, started first as on a desktop where it is the screen reader, and one Firefox,
which opens each test's page from its address bar; a document the engine cannot render has an NVDA of
its own.

LINDA_VBUF_LIB=ROOT/engine/target/vbuf/libnvdaVbuf.so \
LINDA_VBUF_ENGINE=ROOT/engine/target/release/libbre_vbuf.so \
LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_browseMode.py

The two libraries are built with:

	nix develop . -c bash engine/vbuf/build.sh engine/target/vbuf/libnvdaVbuf.so
	cd engine && nix develop .. -c cargo build --release --offline -p linda-vbufengine
"""

import json
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import harness
import pytest
import webSession
from desktopSession import DesktopSession

#: Seconds from NVDA's start to the buffer being built and its say all spoken.
BUFFER_BOUND = 60.0
#: Seconds for anything a key starts to settle before the next key.
SETTLE = 1.0
#: Seconds a followed link has to bring its page.
PAGE_BOUND = 15.0
#: Seconds in which a button of leaving.html has gone out of use after it was pressed.
LEAVING_BOUND = 8.0
#: Seconds a busy page is left to change.
BUSY_SECONDS = 5.0
#: Seconds a step's speech has to come.
STEP_BOUND = 5.0
#: What Firefox's address bar says of itself as it takes the focus.
ADDRESS_BAR = "enter address"
#: The transcript synthesizer's speech taking 10 ms a character, as a voice takes time, so that say all
#: reads while a page changes.
TIMED_SPEECH = {"LINDA_TRANSCRIPT_MODE": "timed", "LINDA_TRANSCRIPT_MS_PER_CHAR": "10"}
#: The test hook's key, which does what the hook's command file says to the focused buffer.
HOOK_KEY = "Insert+control+shift+F9"
#: The hook's command file, beside the plugin.
HOOK_COMMAND = "browseHook.txt"

#: A global plugin for the test hooks, standing in for the update thread, which hands the buffer each
#: document event the engine saw. The command file holds one of:
#: partial: mark the buffer as holding only the first part of its document;
#: events NAME...: hand the buffer those document events.
#: watchList/stopWatching: read the object at the caret on each browse mode move, as an add-on does.
#: toggleWithoutNavigator: switch modes while the object at the review position is unavailable.
HOOK_PLUGIN = """
import os
from unittest.mock import patch

import api
import globalCommands
import globalPluginHandler
import textInfos
import vision

COMMAND = os.path.join(os.path.dirname(__file__), "browseHook.txt")


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def script_browseHook(self, gesture):
		buffer = api.getFocusObject().treeInterceptor
		if buffer is None or not buffer.VBufHandle:
			return
		with open(COMMAND) as f:
			command, *arguments = f.read().split()
		if command == "partial":
			buffer.complete = False
		elif command == "events":
			buffer.onEngineEvents(tuple(arguments), {})
		elif command == "watchList":
			vision.handler.extensionPoints.post_browseModeMove.register(self.onMove)
		elif command == "stopWatching":
			vision.handler.extensionPoints.post_browseModeMove.unregister(self.onMove)
		elif command == "toggleWithoutNavigator":
			with patch.object(api, "getNavigatorObject", return_value=None):
				globalCommands.commands.script_toggleVirtualBufferPassThrough(gesture)

	def onMove(self, obj):
		item = obj.makeTextInfo(textInfos.POSITION_CARET).NVDAObjectAtStart
		with open(COMMAND + ".item", "w") as f:
			f.write(item.name)

	__gestures = {"kb:NVDA+control+shift+f9": "browseHook"}
"""

#: A command bound to Alt+F12, so that Alt is held for one of NVDA's gestures.
ALT_GESTURE_PLUGIN = """
import globalPluginHandler
import ui


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def script_altMenuTest(self, gesture):
		ui.message("Alt shortcut script")

	__gestures = {"kb:alt+f12": "altMenuTest"}
"""


def hooksDirectory(directory: Path) -> Path:
	"""A test hooks directory with the transcript synth and the hook plugin."""
	hooks = directory / "browseHooks"
	(hooks / "globalPlugins").mkdir(parents=True)
	(hooks / "synthDrivers").symlink_to(harness.HERE / "synthDrivers")
	(hooks / "globalPlugins" / "browseHook.py").write_text(HOOK_PLUGIN)
	return hooks


def hook(desktop: DesktopSession, command: str, *expected: str) -> None:
	"""Have the hook plugin carry out command on the focused buffer."""
	(desktop.directory / "browseHooks" / "globalPlugins" / HOOK_COMMAND).write_text(command)
	step(desktop, HOOK_KEY, *expected)


def expect(desktop: DesktopSession, *texts: str, since: int, timeout: float = 5) -> None:
	"""desktop.expect, read again when it met a transcript line the synth was still writing."""
	for _ in range(50):
		try:
			return desktop.expect(*texts, since=since, timeout=timeout)
		except json.JSONDecodeError:
			time.sleep(0.01)
	return desktop.expect(*texts, since=since, timeout=timeout)


def step(desktop: DesktopSession, chord: str, *expected: str, timeout: float = 5) -> None:
	mark = desktop.mark()
	desktop.press(chord)
	expect(desktop, *expected, since=mark, timeout=timeout)
	time.sleep(SETTLE)


def quit(desktop: DesktopSession, nvda: harness.Launch) -> None:
	step(desktop, "Insert+q", "Exit Linda…")
	desktop.press("Return")
	nvda.waitForExit(10)
	assert nvda.process.returncode == 0, nvda.describe()
	nvda.assertClean(logNames=("nvda.log",))


@dataclass
class Session:
	desktop: DesktopSession
	nvda: harness.Launch
	pages: webSession.PageServer


@pytest.fixture(scope="class")
def session(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Session]:
	webSession.requireBrowseLibraries()
	directory = tmp_path_factory.mktemp("browseMode")
	with DesktopSession(directory / "desktop") as desktop, webSession.servePages() as pages:
		hooks = hooksDirectory(desktop.directory)
		(hooks / "globalPlugins" / "altMenuTest.py").write_text(ALT_GESTURE_PLUGIN)
		nvda = desktop.startNVDA(
			webSession.BROWSE_CONFIG, env={"LINDA_TEST_HOOKS_DIR": str(hooks), **TIMED_SPEECH}
		)
		nvda.waitForLog("NVDA initialized", BUFFER_BOUND)
		# On a page no test reads or links to, so that each test's page is one Firefox goes to and its
		# links are not visited.
		webSession.startFirefox(desktop, "usable.html")
		nvda.waitForLog("Buffer rendered", BUFFER_BOUND)
		yield Session(desktop, nvda, pages)


def openPage(session: Session, address: str, *expected: str) -> int:
	"""Go to address, a page under webSession.PAGES or an address, from Firefox's address bar, and wait
	for NVDA to say expected as the page loads; returns the mark taken before Return."""
	desktop = session.desktop
	mark = desktop.mark()
	desktop.press("ctrl+l")
	deadline = time.monotonic() + STEP_BOUND
	while not any(ADDRESS_BAR in text for text in desktop.spokenSince(mark)):
		assert time.monotonic() < deadline, f"no address bar: {desktop.spokenSince(mark)}"
		time.sleep(0.05)
	time.sleep(SETTLE)
	desktop.typeText(webSession.pageURL(address))
	time.sleep(SETTLE)
	mark = desktop.mark()
	desktop.press("Return")
	expect(desktop, *expected, since=mark, timeout=BUFFER_BOUND)
	time.sleep(SETTLE)
	return mark


class TestOneSession:
	@pytest.fixture(autouse=True)
	def recoverAfterAFailure(self, request: pytest.FixtureRequest, session: Session) -> Iterator[None]:
		"""Close what a failed test left open, a dialog, a menu or focus mode."""
		failed = request.session.testsfailed
		yield
		if request.session.testsfailed > failed and session.nvda.process.poll() is None:
			session.desktop.press("Escape", "Escape", gap=SETTLE)

	def test_loadSaysAllThenReadsByLineCharacterAndWord(self, session: Session):
		desktop = session.desktop
		openPage(
			session,
			"basic.html",
			"Basic page…",
			"heading level 1 Basic page",
			"The first paragraph has same page link a link to the contact section on this page.",
			"content info landmark heading level 2 Contact",
			"Write to us.",
		)
		step(desktop, "control+Home", "heading level 1 Basic page")
		step(
			desktop,
			"Down",
			"The first paragraph has same page link a link to the contact section on this page.",
		)
		step(desktop, "Up", "heading level 1 Basic page")
		step(desktop, "h", "main landmark Text heading level 2")
		step(desktop, "Down", "An emoji  grinning face  sits in this sentence.")
		step(desktop, "Right", "n")
		step(desktop, "control+Right", "emoji")
		# The emoji is two UTF-16 code units in the buffer, and one word.
		step(desktop, "control+Right", "grinning face")
		step(desktop, "control+Right", "sits")
		step(desktop, "control+Left", "grinning face")

	def test_quickNavigationAndRefresh(self, session: Session):
		desktop = session.desktop
		# Say all starts where the test before left the page, which the buffer remembers by its address.
		openPage(session, "basic.html", "Basic page…")
		step(desktop, "control+Home", "heading level 1 Basic page")
		step(
			desktop, "p", "The first paragraph has same page link a link to the contact section on this page."
		)
		step(desktop, "p", "main landmark An emoji  grinning face  sits in this sentence.")
		step(
			desktop,
			"shift+p",
			"The first paragraph has same page link a link to the contact section on this page.",
		)
		step(desktop, "shift+p", "no previous text paragraph")
		step(desktop, "control+Home", "heading level 1 Basic page")
		step(desktop, "h", "main landmark Text heading level 2")
		step(desktop, "shift+h", "Basic page heading level 1")
		step(desktop, "2", "main landmark Text heading level 2")
		step(desktop, "control+Home", "heading level 1 Basic page")
		step(desktop, "k", "a link to the contact section same page link")
		step(desktop, "k", "Pages navigation landmark list with 2 items The second page link")
		step(desktop, "shift+k", "a link to the contact section same page link")
		step(desktop, "u", "Pages navigation landmark list with 2 items The second page link")
		step(desktop, "v", "This page again visited same page link")
		step(desktop, "d", "main landmark…")
		step(desktop, "q", "block quote…")
		step(desktop, "s", "separator")
		step(desktop, "l", "list with 2 items bullet  First item")
		step(desktop, "i", "bullet  Second item")
		# The layout table before it is passed over.
		step(desktop, "t", "Prices table with 3 rows and 2 columns…")
		step(desktop, "e", "Your name edit has auto complete")
		step(desktop, "f", "clickable Subscribe check box not checked")
		step(desktop, "r", "Size grouping clickable Small radio button checked")
		step(desktop, "c", "Colour combo box collapsed Red")
		step(desktop, "shift+x", "clickable Subscribe check box not checked")
		step(desktop, "b", "Press me button")
		step(desktop, "g", "A small square graphic")
		step(desktop, "3", "Frame and application heading level 3")
		step(desktop, "m", "Inner frame frame Text inside the frame.")
		# An application's content is its own, as Gecko's buffer leaves it on Windows.
		step(desktop, "o", "Embedded application application")
		step(desktop, "h", "content info landmark Contact heading level 2")
		step(desktop, "h", "no next heading")
		step(desktop, "p", "Write to us.")
		step(desktop, "p", "no next text paragraph")
		step(desktop, "Insert+F5", "Refreshed")
		# While the rest of a page is still to come, a failed search says so, until the rest arrives.
		hook(desktop, "partial")
		desktop.press("control+End")
		time.sleep(SETTLE)
		step(desktop, "h", "Loading")
		hook(desktop, "events complete")
		step(desktop, "h", "no next heading")
		# A document Firefox replaced loses its buffer, and NVDA+Space makes a new one.
		hook(desktop, "events gone")
		step(desktop, "Insert+space", "Browse mode")
		step(desktop, "control+Home", "heading level 1 Basic page")

	def test_statesLostAfterThePageWentAreNotNews(self, session: Session):
		"""Firefox may tell that the link followed lost its states only once the page's buffer, which
		says nothing of that, is gone. Here each button goes out of use four seconds after it is
		pressed."""
		desktop = session.desktop
		openPage(session, "leaving.html", "Leaving page…", "heading level 1 Leaving", "button Second")
		step(desktop, "control+Home", "heading level 1 Leaving")
		step(desktop, "Tab", "First button")
		# On a page that stays, it is news.
		mark = desktop.mark()
		desktop.press("Return")
		expect(desktop, "unavailable", since=mark, timeout=LEAVING_BOUND)
		time.sleep(SETTLE)
		step(desktop, "Tab", "Second button")
		mark = desktop.mark()
		desktop.press("Return")
		hook(desktop, "events gone")
		time.sleep(LEAVING_BOUND)
		assert "unavailable" not in desktop.spokenSince(mark), desktop.spokenSince(mark)

	def test_pageStillLoadingIsReadWhole(self, session: Session):
		# Firefox focuses the page while it holds only its first line; reading waits for the rest.
		desktop = session.desktop
		mark = openPage(
			session,
			session.pages.url("realSlow.html"),
			"Slow page…",
			"same page link Skip to the content",
			"main landmark heading level 1 Arrived late",
			"The last paragraph of the slow page.",
		)
		# What the page adds as it loads goes into the document's text, which is not typing.
		echoed = [text for text in desktop.spokenSince(mark) if "\ufffc" in text]
		assert not echoed, f"the loading page was echoed as typed: {desktop.spokenSince(mark)}"

	def test_fieldBuiltAgainWhenFocusedIsInFocusMode(self, session: Session):
		# The focus moves to a box the buffer does not hold until the update after it; Escape must
		# still reach browse mode rather than the page.
		desktop = session.desktop
		openPage(session, "realSearchBox.html", "Search box page…", "The search box is built again…")
		step(desktop, "control+Home", "banner landmark search landmark Search the site edit…")
		step(desktop, "Return", "Focus mode", "Search the site combo box…")
		step(desktop, "Escape", "Browse mode")
		step(desktop, "Down", "main landmark…")

	def test_toggleWithoutNavigatorObject(self, session: Session):
		# A page update can remove the object at the review cursor between mode switches (#220).
		desktop = session.desktop
		openPage(session, "keys.html", "Keys page…")
		step(desktop, "control+Home", "heading level 1 Keys page")
		step(desktop, "Tab", "Field edit…", "Focus mode")
		# Lose the navigator first during object review, then during document review.
		hook(desktop, "toggleWithoutNavigator", "Browse mode")
		step(desktop, "Insert+space", "Focus mode")
		step(desktop, "Insert+space", "Browse mode")
		hook(desktop, "toggleWithoutNavigator", "Focus mode")
		step(desktop, "Insert+space", "Browse mode")
		step(desktop, "shift+h", "Field and link heading level 2")

	def test_busyPageKeepsThePlace(self, session: Session):
		# A clock, a carousel and a feed change the top of the page thirteen times a second.
		desktop = session.desktop
		openPage(session, "realTicker.html", "Ticker page…", "The last paragraph of the ticker page.")
		step(desktop, "control+Home", "banner landmark Time now:…")
		step(desktop, "h", "main landmark Ticker page heading level 1")
		step(desktop, "Down", "The first paragraph stays where it is.")
		step(desktop, "Down", "The second paragraph stays where it is.")
		time.sleep(BUSY_SECONDS)
		step(desktop, "Up", "The first paragraph stays where it is.")

	def test_sayAllKeepsItsPlaceAsThePageChangesAboveIt(self, session: Session):
		# Headlines above the article grow and shrink while say all reads it, which moves every line
		# after them in the buffer; speech that takes time lets the page change between lines.
		desktop = session.desktop
		paragraphs = [f"Paragraph {n} is read whole." for n in ("one", "two", "three", "four", "five", "six")]
		openPage(session, "realSayAll.html", "Say all page…", *paragraphs)
		step(desktop, "Control_L")
		step(desktop, "control+Home", "banner landmark…")
		step(desktop, "h", "main landmark Say all page heading level 1")
		mark = desktop.mark()
		desktop.press("Insert+Down")
		expect(desktop, *paragraphs, since=mark, timeout=PAGE_BOUND)
		step(desktop, "Control_L")

	def test_dialogOverThePageIsReadInBrowseMode(self, session: Session):
		# As on Windows, a dialog on a page gets a buffer of its own, which keeps reading inside it.
		desktop = session.desktop
		openPage(session, "realDialog.html", "Consent page…", "Reject all button")
		step(desktop, "control+Home", "heading level 2 Before you continue")
		step(desktop, "Down", "We use cookies to keep the site working.")
		step(desktop, "control+End", "button Reject all button Accept all")
		step(desktop, "Tab", "Accept all button")
		# Answered, the dialog leaves the page, whose own buffer takes the focus.
		step(desktop, "Return", "main landmark Video site heading level 1…")
		step(desktop, "Down", "The videos would be here.")

	def test_unfocusedWebDialogDoesNotStealFocusOnLoadOrReload(self, session: Session, tmp_path: Path):
		"""Firefox fires window:activate on an in-page ARIA <div role='dialog'> even when focus never
		enters it (GitHub #119); focus must stay in the outer document on initial load and after
		reload."""
		desktop = session.desktop
		page = tmp_path / "unfocusedDialog.html"
		page.write_text(
			"""<!doctype html>
<html>
<head><meta charset="utf-8"><title>Unfocused dialog page</title></head>
<body>
<p>This webpage contains a dialog</p>
<div role="dialog">
	<h2>Inside dialog heading</h2>
	<ul><li>First</li><li>Second</li></ul>
</div>
</body>
</html>
""",
			encoding="utf-8",
		)
		mark = openPage(session, page.as_uri(), "Unfocused dialog page", "This webpage contains a dialog")
		spoken = desktop.spokenSince(mark)
		assert not any("Inside dialog heading" in text for text in spoken), spoken
		for _ in range(2):
			mark = desktop.mark()
			desktop.press("ctrl+r")
			expect(
				desktop,
				"Unfocused dialog page",
				"This webpage contains a dialog",
				since=mark,
				timeout=BUFFER_BOUND,
			)
			time.sleep(SETTLE)
			spoken = desktop.spokenSince(mark)
			assert not any("Inside dialog heading" in text for text in spoken), spoken

	def test_unfocusableWebDialogFocusesFirstFocusableDescendant(self, session: Session, tmp_path: Path):
		"""Activating an unfocusable ARIA dialog focuses its first focusable descendant (#182)."""
		desktop = session.desktop
		page = tmp_path / "unfocusableDialog.html"
		page.write_text(
			"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Unfocusable dialog page</title></head>
<body>
<h1>Outer heading</h1>
<div id="f" tabindex="0"><div role="dialog" aria-modal="true" aria-label="Cookies">
<p>We use cookies. <a href="https://example.com/policy">Cookie policy</a></p>
<button type="button">Reject</button>
</div></div>
</body>
</html>
""",
			encoding="utf-8",
		)
		openPage(session, page.as_uri(), "Unfocusable dialog page", "heading level 1 Outer heading")
		step(desktop, "control+Home", "heading level 1 Outer heading")
		step(desktop, "o", "Cookies dialog")
		mark = desktop.mark()
		desktop.press("Return")
		expect(desktop, "Cookie policy link", "button Reject", since=mark, timeout=PAGE_BOUND)
		time.sleep(SETTLE)
		step(desktop, "control+Home", "We use cookies. link Cookie policy")
		step(desktop, "b", "Reject button")

	def test_focusedOptionAtCaretDuringListNavigation(self, session: Session, tmp_path: Path):
		"""An add-on querying the caret on a focus move must not read the previous option (#213)."""
		desktop = session.desktop
		page = tmp_path / "listBox.html"
		page.write_text(
			"""<!doctype html><title>Bug tracker</title>
<h1>Bug report</h1>
<select size="3" aria-label="Component">
<option selected>Audio</option><option>Display</option><option>Network</option>
</select><p>End.</p>""",
			encoding="utf-8",
		)
		openPage(session, page.as_uri(), "heading level 1 Bug report")
		step(desktop, "control+Home", "heading level 1 Bug report")
		step(desktop, "Tab", "Component list", "Focus mode")
		item = desktop.directory / "browseHooks" / "globalPlugins" / (HOOK_COMMAND + ".item")
		hook(desktop, "watchList")
		try:
			for chord, option in (("Down", "Display"), ("Down", "Network"), ("Up", "Display")):
				step(desktop, chord, option + "…")
				assert item.read_text() == option
		finally:
			hook(desktop, "stopWatching")
		step(desktop, "Escape", "Browse mode")

	def test_altGestureDoesNotOpenMenuBarOnAltRelease(self, session: Session):
		desktop = session.desktop
		# At an address of its own, so that no place left there before is remembered.
		openPage(session, webSession.pageURL("basic.html") + "?altGesture", "Basic page…")
		step(desktop, "control+Home", "heading level 1 Basic page")
		# Releasing Alt after an Alt-modified NVDA gesture does not open Firefox's menu bar (#181): the
		# focus stays in the document rather than moving to a menu bar item like File.
		mark = desktop.mark()
		desktop.press("alt+F12")
		expect(desktop, "Alt shortcut script", since=mark, timeout=PAGE_BOUND)
		time.sleep(SETTLE)
		spoken = " ".join(desktop.spokenSince(mark)).lower()
		assert "menu" not in spoken and "file" not in spoken, spoken
		step(
			desktop,
			"Down",
			"The first paragraph has same page link a link to the contact section on this page.",
		)
		# A bare Alt still opens Firefox's menu bar, so the check above is meaningful.
		mark = desktop.mark()
		desktop.press("Alt_L")
		expect(desktop, "Menu Bar tool bar", "File sub Menu…", since=mark, timeout=PAGE_BOUND)
		time.sleep(SETTLE)
		desktop.press("Escape", gap=SETTLE)

	def test_exitIsClean(self, session: Session):
		quit(session.desktop, session.nvda)


#: Makes every render fail as the engine fails on a document it cannot reach.
FAILING_ENGINE_PLUGIN = """
import globalPluginHandler
from linuxPlatform import vbufEngine


def _render(busName, docPath, docHandle, **kwargs):
	raise RuntimeError(f"the engine could not render {busName} {docPath}: refused by the test")


vbufEngine.render = _render


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	pass
"""


def test_aDocumentTheEngineCannotRenderIsReadWithoutBrowseMode(desktop: DesktopSession, tmp_path: Path):
	webSession.requireBrowseLibraries()
	hooks = hooksDirectory(desktop.directory)
	(hooks / "globalPlugins" / "failingEngine.py").write_text(FAILING_ENGINE_PLUGIN)
	webSession.startFirefox(desktop, "basic.html")
	webSession.waitForDocument("Basic page")
	nvda = desktop.startNVDA(webSession.BROWSE_CONFIG, env={"LINDA_TEST_HOOKS_DIR": str(hooks)})
	expect(desktop, "No browse mode for this document", since=0, timeout=BUFFER_BOUND)
	time.sleep(SETTLE)
	# Focus mode reads the document's own objects, and browse mode is not offered again.
	step(desktop, "Tab", "a link to the contact section link")
	mark = desktop.mark()
	desktop.press("Insert+space")
	time.sleep(SETTLE)
	step(desktop, "Tab", "The second page link")
	assert not [text for text in desktop.spokenSince(mark) if "browse mode" in text.lower()]
	assert desktop.nvda.spokenTexts().count("No browse mode for this document") == 1
	quit(desktop, nvda)
	log = (nvda.directory / "nvda.log").read_text()
	assert log.count("The engine could not render the document") == 1, log
	assert "Traceback" not in log
