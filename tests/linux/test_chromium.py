"""Browse mode in Chromium and in an Electron program.

In Chromium, NVDA is running when Chromium opens a page, and the page is read at once, by line, word
and character and by quick navigation; the page changes under the reader; pages that load in parts,
change without telling, and have placeholders, same page links and a text area; and NVDA's own exit. In an
Electron program shaped like a chat program, a sign-in screen built after its page loaded, and its
quick switcher, after which only the channel chosen is heard.

LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_chromium.py

Both are started plainly, without a switch that forces accessibility on, and the accessibility status
is switched off before NVDA starts, as a desktop has it before any screen reader runs: what lets them
join the accessibility bus is NVDA's switching it on, and it is off again once NVDA has exited.
"""

import http.server
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import chromiumSession
import harness
import pytest
import webSession
from desktopSession import DesktopSession
from webSteps import (
	EXIT_BOUND,
	FREEZE_MARKS,
	SAY_ALL_BOUND,
	SETTLE,
	STARTUP_BOUND,
	STEP_BOUND,
	TIMED_SPEECH,
	step,
	stopReading,
	text,
	transcript,
	waitForRecord,
)

#: The address bar's name, which its focus announcement holds.
ADDRESS_BAR = "Address and search bar"
#: What NVDA logs when it switched the accessibility status on, and off again.
STATUS_ON = "Accessibility status: switched IsEnabled on"
STATUS_OFF = "Accessibility status: switched IsEnabled off again"
#: The window of the Electron fixture's sign-in page.
SIGN_IN_TITLE = "Sign in fixture"
#: The window of the Electron fixture's quick switcher page, named after the channel shown.
SWITCHER_TITLE = "#general - Switcher fixture"


@dataclass
class Session:
	desktop: DesktopSession
	nvda: harness.Launch
	browser: webSession.FirefoxProcess
	directory: Path


@pytest.fixture(scope="class")
def chromium(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Session]:
	webSession.requireBrowseLibraries()
	directory = tmp_path_factory.mktemp("chromium")
	with DesktopSession(directory / "desktop") as desktop:
		chromiumSession.clearAccessibilityStatus()
		nvda = desktop.startNVDA(webSession.BROWSE_CONFIG, env=TIMED_SPEECH)
		nvda.waitForLog("NVDA initialized", STARTUP_BOUND)
		browser = chromiumSession.startChromium(desktop, "usable.html")
		yield Session(desktop, nvda, browser, directory)


@pytest.fixture(scope="class")
def signIn(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Session]:
	webSession.requireBrowseLibraries()
	directory = tmp_path_factory.mktemp("signIn")
	with DesktopSession(directory / "desktop") as desktop:
		chromiumSession.clearAccessibilityStatus()
		nvda = desktop.startNVDA(webSession.BROWSE_CONFIG, env=TIMED_SPEECH)
		nvda.waitForLog("NVDA initialized", STARTUP_BOUND)
		program = chromiumSession.startElectron(
			desktop,
			"electronChat",
			"signin.html",
			window=SIGN_IN_TITLE,
		)
		yield Session(desktop, nvda, program, directory)


@pytest.fixture(scope="class")
def switcher(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Session]:
	webSession.requireBrowseLibraries()
	directory = tmp_path_factory.mktemp("switcher")
	with DesktopSession(directory / "desktop") as desktop:
		chromiumSession.clearAccessibilityStatus()
		nvda = desktop.startNVDA(webSession.BROWSE_CONFIG, env=TIMED_SPEECH)
		nvda.waitForLog("NVDA initialized", STARTUP_BOUND)
		program = chromiumSession.startElectron(
			desktop,
			"electronChat",
			"quickSwitcher.html",
			window=SWITCHER_TITLE,
		)
		yield Session(desktop, nvda, program, directory)


#: Wait before switching to chunk 2 of a streamed search page so NVDA renders and speaks chunk 1 first.
CHUNKED_PAUSE_SECONDS = 1.5
#: HTML chunks modeled on search results streamed while the document is still loading (busy).
_CHUNKED_SEARCH_CHUNKS = (
	(
		"<!doctype html><html><head><meta charset=utf-8><title>Chunked search</title></head><body>"
		'<div id="wrap"><div id="hdr">'
		'<a id="skip" href="#main">Skip to main content</a>'
		'<a href="#help">Accessibility help</a>'
		"</div>"
		f"<!-- {'x' * 65536} -->"
		"<script>document.body.offsetHeight;</script>"
	),
	(
		'<main id="main">'
		'<h2 id="ai" tabindex="-1">AI Overview</h2>'
		"<p>Result one.</p>"
		"<h2>More results</h2>"
		"<p>Result two.</p>"
		"</main></div>"
		"<script>"
		'document.getElementById("skip").addEventListener("click", (event) => {'
		"event.preventDefault();"
		'document.getElementById("ai").focus();'
		"});"
		"</script></body></html>"
	),
)


class _ChunkedSearchHandler(http.server.BaseHTTPRequestHandler):
	protocol_version = "HTTP/1.1"

	def do_GET(self) -> None:
		self.send_response(200)
		self.send_header("Content-Type", "text/html; charset=utf-8")
		self.send_header("Transfer-Encoding", "chunked")
		self.end_headers()
		for index, part in enumerate(_CHUNKED_SEARCH_CHUNKS):
			if index:
				time.sleep(CHUNKED_PAUSE_SECONDS)
			data = part.encode("utf-8")
			self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
			self.wfile.flush()
		self.wfile.write(b"0\r\n\r\n")

	def log_message(self, format: str, *args: object) -> None:
		pass


_SPA_TABS_HTML = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>Channel tabs</title></head>
<body>
<h1>Creator channel</h1>
<nav>
	<button id="btn-home" onclick="showTab('home')">Home tab</button>
	<button id="btn-live" onclick="showTab('live')">Live tab</button>
	<button id="btn-async" onclick="loadAsync()">Async panel</button>
</nav>
<div id="tab-box">
	<div class="tab-home">
		<h2>Home tab heading</h2>
		<p>Home tab paragraph.</p>
	</div>
	<div class="tab-live" style="display:none">
		<h2>Live tab heading</h2>
		<p>Live tab paragraph.</p>
	</div>
</div>
<script>
function showTab(which) {
	document.querySelector('.tab-home').style.display = which === 'home' ? 'block' : 'none';
	document.querySelector('.tab-live').style.display = which === 'live' ? 'block' : 'none';
}
function loadAsync() {
	setTimeout(() => {
		const box = document.getElementById('tab-box');
		box.innerHTML = '';
		const wrap = document.createElement('div');
		wrap.className = 'async-panel';
		wrap.innerHTML = '<h2>Async panel heading</h2><p>Async panel paragraph.</p>';
		box.appendChild(wrap);
	}, 250);
}
</script>
</body>
</html>
"""


class _SpaTabsHandler(http.server.BaseHTTPRequestHandler):
	def do_GET(self) -> None:
		data = _SPA_TABS_HTML.encode("utf-8")
		self.send_response(200)
		self.send_header("Content-Type", "text/html; charset=utf-8")
		self.send_header("Content-Length", str(len(data)))
		self.end_headers()
		self.wfile.write(data)

	def log_message(self, format: str, *args: object) -> None:
		pass


def _waitForReconcileUpdate(nvda: harness.Launch, start: int, timeout: float = 10.0) -> None:
	"""Wait for a reconcile-triggered update after the tab switch."""
	deadline = time.monotonic() + timeout
	while True:
		lines = nvda.text("nvda.log")[start:].splitlines()
		if any("Update for " in line and "'reconcile" in line for line in lines):
			return
		assert time.monotonic() < deadline, nvda.describe()
		time.sleep(0.05)


def openAddress(session: Session, address: str, *expected: str) -> None:
	"""Go to address from Chromium's address bar, wait for NVDA to say expected as the page loads, and
	stop the reading."""
	desktop = session.desktop
	mark = desktop.mark()
	desktop.press("ctrl+l")
	waitForRecord(
		session,
		lambda spoken: ADDRESS_BAR in spoken,
		since=mark,
		timeout=STEP_BOUND,
		what="the address bar",
	)
	time.sleep(SETTLE)
	desktop.typeText(address)
	time.sleep(SETTLE)
	mark = desktop.mark()
	desktop.press("Return")
	desktop.expect(*expected, since=mark, timeout=STEP_BOUND * 2)
	desktop.press("Control_L")
	time.sleep(SETTLE)


class TestChromium:
	"""Chromium from NVDA's start to its exit: the usable page, then pages it goes to from its address
	bar."""

	@pytest.fixture
	def session(self, chromium: Session) -> Session:
		return chromium

	@pytest.fixture(autouse=True)
	def recoverAfterAFailure(self, request: pytest.FixtureRequest, session: Session) -> Iterator[None]:
		failed = request.session.testsfailed
		yield
		if request.session.testsfailed > failed and session.nvda.process.poll() is None:
			session.desktop.press("Escape", "Escape", gap=SETTLE)

	def test_nvdaSwitchedAccessibilityOn(self, session: Session):
		assert STATUS_ON in session.nvda.text("nvda.log")
		assert chromiumSession.accessibilityStatus() is True

	def test_pageIsReadWhenItLoads(self, session: Session):
		session.desktop.expect(
			"heading level 1 Welcome",
			"This page tests browse mode.",
			since=0,
			timeout=STARTUP_BOUND,
		)
		first = waitForRecord(
			session,
			lambda spoken: spoken == "heading level 1 Welcome",
			since=0,
			timeout=0,
			what="the first line",
		)
		assert first["t"] - session.browser.shown <= SAY_ALL_BOUND, (
			f"say all began {first['t'] - session.browser.shown:.2f} s after the window appeared"
		)
		stopReading(session)

	def test_linesWordsAndCharacters(self, session: Session):
		step(session, "ctrl+Home", "heading level 1 Welcome")
		step(session, "Down", "This page tests browse mode.")
		step(session, "Down", "Read same page link the news…")
		step(session, "Up", "This page tests browse mode.")
		step(session, "Right", "h")
		step(session, "ctrl+Right", "page")

	def test_headings(self, session: Session):
		step(session, "ctrl+Home", "heading level 1 Welcome")
		step(session, "h", "News heading level 2")
		step(session, "h", "Contact heading level 2")
		step(session, "h", "no next heading")
		step(session, "shift+h", "News heading level 2")

	def test_pageChangesUnderTheReader(self, session: Session):
		step(session, "ctrl+Home", "heading level 1 Welcome")
		step(session, "b", "form Add item button")
		session.desktop.press("Return")
		time.sleep(SETTLE)
		# Chromium gives the form the form role, so leaving it is said.
		step(session, "Down", "out of form list…")
		step(session, "Down", "bullet  Added…")

	def test_chunkedPageLoadUpdatesBufferAndKeepsBrowseMode(self, session: Session):
		"""A page streamed in chunks while busy, like search results arriving after the header bar: once
		Document:LoadComplete fires, the buffer has the late main region so activating the skip link
		keeps browse mode there instead of bouncing back to the top."""
		server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ChunkedSearchHandler)
		server.daemon_threads = True
		threading.Thread(target=server.serve_forever, daemon=True).start()
		try:
			openAddress(
				session,
				f"http://127.0.0.1:{server.server_address[1]}/search",
				"same page link Skip to main content…",
			)
			# The rest of the page is in the buffer once Chromium has loaded it.
			desktop = session.desktop
			deadline = time.monotonic() + STEP_BOUND * 2
			while True:
				mark = desktop.mark()
				desktop.press("ctrl+End")
				time.sleep(SETTLE)
				if "Result two." in desktop.spokenSince(mark):
					break
				assert time.monotonic() < deadline, (
					f"the page's end was not read: {desktop.spokenSince(mark)}"
				)
			step(session, "ctrl+Home", "same page link Skip to main content…")
			step(session, "Return", "main landmark AI Overview heading level 2")
			step(session, "Down", "Result one.")
			step(session, "h", "More results heading level 2")
		finally:
			server.shutdown()
			server.server_close()

	def test_silentWrapperDivTabSwitchUpdatesAutomatically(self, session: Session):
		"""Chromium drops AT-SPI ChildrenChanged signals when a plain wrapper div without an id or ARIA
		role is toggled with display:none/display:block or replaced via appendChild (GitHub #110). The
		engine's Chromium reconciler detects those silent DOM mutations without needing Linda+F5."""
		server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SpaTabsHandler)
		server.daemon_threads = True
		threading.Thread(target=server.serve_forever, daemon=True).start()
		url = f"http://127.0.0.1:{server.server_address[1]}/tabs"
		nvda = session.nvda
		try:
			openAddress(session, url, "heading level 1 Creator channel")

			# 1. Confirm initial Home tab is in the buffer.
			step(session, "ctrl+Home", "heading level 1 Creator channel")
			step(session, "2", "Home tab heading heading level 2")
			step(session, "Down", "Home tab paragraph.")

			# 2. Switch to Live tab (class-based wrapper div toggled via display:none/block;
			#    Chromium emits zero ChildrenChanged signals for the swapped subtree).
			step(session, "ctrl+Home", "heading level 1 Creator channel")
			step(session, "b", "navigation landmark Home tab button")
			step(session, "b", "Live tab button")
			start = len(nvda.text("nvda.log"))
			session.desktop.press("Return")
			_waitForReconcileUpdate(nvda, start)
			step(session, "2", "Live tab heading heading level 2")
			step(session, "Down", "Live tab paragraph.")

			# 3. Trigger async innerHTML clear + delayed appendChild(<div>...</div>) without id.
			step(session, "ctrl+Home", "heading level 1 Creator channel")
			step(session, "b", "navigation landmark Home tab button")
			step(session, "b", "Live tab button")
			step(session, "b", "Async panel button")
			start = len(nvda.text("nvda.log"))
			session.desktop.press("Return")
			_waitForReconcileUpdate(nvda, start)
			step(session, "2", "Async panel heading heading level 2")
			step(session, "Down", "Async panel paragraph.")
			for line in nvda.text("nvda.log").splitlines():
				if "Buffer rendered by the engine" in line or "Update for " in line:
					assert "docURL" not in line and url not in line
		finally:
			server.shutdown()
			server.server_close()

	def test_placeholderReportedInBrowseAndFocusMode(self, session: Session):
		"""Empty web inputs in Chromium report their AT-SPI placeholder in browse and focus mode (#183)."""
		page = session.directory / "placeholder.html"
		page.write_text(
			"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Placeholder page</title></head>
<body>
<h1>Placeholder</h1>
<p><label for="a">City</label> <input id="a" type="text" placeholder="for example Utrecht"></p>
<p><label for="b">Note</label> <textarea id="b" placeholder="type a note"></textarea></p>
<p><label for="c">Search</label> <input id="c" type="search" placeholder="search terms"></p>
</body></html>
""",
			encoding="utf-8",
		)
		openAddress(session, page.as_uri(), "heading level 1 Placeholder")
		step(session, "ctrl+Home", "heading level 1 Placeholder")
		step(session, "e", "City edit for example Utrecht")
		step(session, "e", "Note edit multi line type a note")
		step(session, "e", "Search edit search terms")
		step(session, "ctrl+Home", "heading level 1 Placeholder")
		step(session, "Tab", "City edit for example Utrecht blank")
		step(session, "Tab", "Note edit multi line type a note blank")
		step(session, "Escape", "Browse mode")

	def test_ariaDescriptionInBrowseMode(self, session: Session):
		"""Line reading reports aria-description but leaves a title tooltip for focus (#215)."""
		page = session.directory / "descriptions.html"
		page.write_text(
			"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Control descriptions</title></head><body>
<h1>Descriptions</h1>
<p><button aria-description="opens the help panel">Help</button></p>
<p><a href="other.html" aria-description="external site">Partner link</a></p>
<p><input type="range" aria-label="Volume" aria-description="from 0 to 100"></p>
<p><button title="tooltip only">Tooltip button</button></p>
</body></html>
""",
			encoding="utf-8",
		)
		openAddress(session, page.as_uri(), "heading level 1 Descriptions")
		step(session, "ctrl+Home", "heading level 1 Descriptions")
		step(session, "Down", "button opens the help panel Help")
		step(session, "Down", "link external site Partner link")
		step(session, "Down", "Volume slider from 0 to 100 50")
		step(session, "Down", "button Tooltip button")

	def test_samePageLinksInChromium(self, session: Session):
		"""Links to the current document are announced as 'same page' while other-page links are not
		(#184)."""
		page = session.directory / "samePage.html"
		page.write_text(
			"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Same page links</title></head><body>
<h1>Links</h1>
<p><a href="#target">Fragment link</a></p>
<p><a href="samePage.html">Same file link</a></p>
<p><a href="samePage.html#target">Same file with fragment</a></p>
<p><a href="other.html">Other page link</a></p>
<p><a href="#">Hash only link</a></p>
<h2 id="target">Target</h2><p>End.</p></body></html>
""",
			encoding="utf-8",
		)
		openAddress(session, page.as_uri(), "heading level 1 Links")
		step(session, "ctrl+Home", "heading level 1 Links")
		step(session, "k", "Fragment link same page link")
		step(session, "k", "Same file link same page link")
		step(session, "k", "Same file with fragment same page link")
		step(session, "k", "Other page link link")
		step(session, "k", "Hash only link same page link")

	def test_textareaLastLineReadWhenCaretMovesToEndOfTextContent(self, session: Session):
		"""Moving to the end of a non-newline-terminated final line reads that line instead of 'blank'
		(#185)."""
		page = session.directory / "lastLine.html"
		page.write_text(
			"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Last line editor</title></head>
<body>
<h1>Editor</h1>
<p><label for="ed">Code</label> <textarea id="ed" rows="5" cols="30"></textarea></p>
</body></html>
""",
			encoding="utf-8",
		)
		desktop = session.desktop
		openAddress(session, page.as_uri(), "heading level 1 Editor")
		step(session, "e", "Code edit multi line")
		step(session, "Return", "Focus mode")
		desktop.typeText("a")
		desktop.press("Return")
		desktop.typeText("b")
		time.sleep(SETTLE)
		step(session, "Up", "a")
		desktop.press("End")
		time.sleep(SETTLE)
		step(session, "Down", "b")
		step(session, "Up", "a")
		step(session, "ctrl+Down", "b")
		step(session, "Escape", "Browse mode")

	def test_exitIsClean(self, session: Session):
		step(session, "Insert+q", "Exit Linda…")
		session.desktop.press("Return")
		nvda = session.nvda
		nvda.waitForExit(EXIT_BOUND)
		assert nvda.process.returncode == 0, nvda.describe()
		nvda.assertClean(logNames=("nvda.log",))
		log = nvda.text("nvda.log")
		assert not [mark for mark in FREEZE_MARKS if mark in log], "the watchdog found NVDA frozen"
		if chromiumSession.launcherKeepsSettings():
			assert STATUS_OFF in log
		else:
			assert STATUS_OFF not in log, "NVDA wrote the desktop's setting where the launcher reports it"
		chromiumSession.waitForAccessibilityStatus(False)


class TestElectronSignIn:
	"""A sign-in screen that a single-page program builds and focuses a while after its page has
	loaded, as Discord's is. The field's focus event comes before the buffer has the field; the
	buffer recognizes it as its own immediately and places the caret once the update arrives."""

	@pytest.fixture
	def session(self, signIn: Session) -> Session:
		return signIn

	@pytest.fixture(autouse=True)
	def recoverAfterAFailure(self, request: pytest.FixtureRequest, session: Session) -> Iterator[None]:
		failed = request.session.testsfailed
		yield
		if request.session.testsfailed > failed and session.nvda.process.poll() is None:
			session.desktop.press("Escape", "Escape", gap=SETTLE)

	def test_theFocusedFieldIsInFocusMode(self, session: Session):
		session.desktop.expect("Focus mode", since=0, timeout=STARTUP_BOUND)
		session.desktop.expect("Email edit…", since=0, timeout=STARTUP_BOUND)
		time.sleep(SETTLE)

	def test_browseModeReadsTheScreen(self, session: Session):
		step(session, "Escape", "Browse mode")
		step(session, "ctrl+Home", "main landmark heading level 1 Welcome back")
		step(session, "e", "form Email edit…")
		step(session, "e", "Password edit…")
		step(session, "b", "Log in button")
		step(session, "shift+e", "Password edit…")
		step(session, "Return", "Focus mode")
		step(session, "Escape", "Browse mode")

	def test_exitIsClean(self, session: Session):
		step(session, "Insert+q", "Exit Linda…")
		session.desktop.press("Return")
		nvda = session.nvda
		nvda.waitForExit(EXIT_BOUND)
		assert nvda.process.returncode == 0, nvda.describe()
		nvda.assertClean(logNames=("nvda.log",))


def heardInFull(records: list[dict]) -> list[str]:
	"""The text of each speak record that the synth was not told to stop before the next one."""
	heard = []
	for index, record in enumerate(records):
		if record["kind"] != "speak":
			continue
		following = next((r for r in records[index + 1 :] if r["kind"] in ("speak", "cancel")), None)
		if following is None or following["kind"] == "speak":
			heard.append(text(record))
	return heard


class TestElectronQuickSwitcher:
	"""A chat program's quick switcher, as Discord's: a dialog in the page that Control+K opens and
	Enter takes away, with the focus in it, before the channel chosen focuses its message box. The
	focus is on the page itself for that moment, and what the page read on taking the focus back, the
	place left before the switcher opened, is cut short once the focus moves on."""

	@pytest.fixture
	def session(self, switcher: Session) -> Session:
		return switcher

	@pytest.fixture(autouse=True)
	def recoverAfterAFailure(self, request: pytest.FixtureRequest, session: Session) -> Iterator[None]:
		failed = request.session.testsfailed
		yield
		if request.session.testsfailed > failed and session.nvda.process.poll() is None:
			session.desktop.press("Escape", "Escape", gap=SETTLE)

	def test_theMessageBoxIsInFocusMode(self, session: Session):
		session.desktop.expect(
			"Message  number general edit multi line…", "Focus mode", since=0, timeout=STARTUP_BOUND
		)
		time.sleep(SETTLE)

	def test_onlyTheChannelChosenIsSpoken(self, session: Session):
		step(session, "Escape", "Browse mode")
		# The reader on a message of the channel left.
		mark = session.desktop.mark()
		session.desktop.press("shift+i")
		waitForRecord(
			session,
			lambda spoken: spoken.endswith("2. Bartek: Good morning"),
			since=mark,
			timeout=STEP_BOUND,
			what="the message",
		)
		time.sleep(SETTLE)
		step(session, "ctrl+k", "Quick switcher dialog", "general 1 of 3")
		mark = session.desktop.mark()
		session.desktop.typeText("ran")
		session.desktop.expect("random 1 of 1", since=mark, timeout=STEP_BOUND)
		time.sleep(SETTLE)
		before = len(transcript(session.nvda))
		mark = step(session, "Return", "Message  number random edit multi line…")
		time.sleep(SETTLE)
		heard = heardInFull(transcript(session.nvda)[before:])
		assert not [spoken for spoken in heard if "Good morning" in spoken], (
			f"the place left was heard after Enter: {heard}"
		)
		assert session.desktop.spokenSince(mark)[-1].startswith("Message  number random"), heard

	def test_exitIsClean(self, session: Session):
		step(session, "Insert+q", "Exit Linda…")
		session.desktop.press("Return")
		nvda = session.nvda
		nvda.waitForExit(EXIT_BOUND)
		assert nvda.process.returncode == 0, nvda.describe()
		nvda.assertClean(logNames=("nvda.log",))


class TestChromiumStartedFirst:
	"""Chromium started while the accessibility status was off, before NVDA, as a program is between one
	screen reader quitting and the next starting: it stays off the accessibility bus, and NVDA says that
	it must be restarted."""

	def test_nvdaSaysItMustBeRestarted(self, tmp_path_factory: pytest.TempPathFactory):
		webSession.requireBrowseLibraries()
		directory = tmp_path_factory.mktemp("startedFirst")
		with DesktopSession(directory / "desktop") as desktop:
			chromiumSession.clearAccessibilityStatus()
			browser = chromiumSession.startUnseenChromium(desktop, "usable.html")
			nvda = desktop.startNVDA(webSession.BROWSE_CONFIG, env=TIMED_SPEECH)
			nvda.waitForLog("NVDA initialized", STARTUP_BOUND)
			desktop.expect(
				"chromium was started before accessibility was on and cannot be read until it is restarted",
				since=0,
				timeout=STEP_BOUND * 2,
			)
			assert webSession._application(browser) is None, "Chromium joined the accessibility bus after all"
			mark = desktop.mark()
			desktop.press("Insert+q")
			desktop.expect("Exit Linda…", since=mark, timeout=STEP_BOUND)
			time.sleep(SETTLE)
			desktop.press("Return")
			nvda.waitForExit(EXIT_BOUND)
			assert nvda.process.returncode == 0, nvda.describe()
			nvda.assertClean(logNames=("nvda.log",))
