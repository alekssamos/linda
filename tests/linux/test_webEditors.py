"""Editable elements on web pages, which Linda reads as one text however the browser builds them, as NVDA
reads the same elements on Windows (NVDAObjects/AtSpi/compoundText.py):

- a comment box built as YouTube's is, an editable element with a label and no role, which the browser
  edits itself: its text is its own until Return is pressed in it, and from then on each line is in a
  block of its own and the box's text holds an embedded object character for it;
- the same box read while Firefox is still moving the caret, as on a page as busy as YouTube, where the
  box can still point at the paragraph an arrow is leaving after that paragraph has said it no longer
  holds the caret: fixtures/globalPlugins/staleCaret.py makes that happen on every move;
- a message box built as WhatsApp Web's is, with the textbox role, a label and no aria-multiline, whose
  own text is one embedded object character and whose paragraph holds what was typed and the caret;
- an empty line of a message box built as Discord's is by Slate, which holds a zero-width no-break
  space, U+FEFF, and a line break, and is read as blank;
- words joined by an apostrophe in Firefox's fields, each part read on the side of the apostrophe the
  caret is on;
- a page that is editable as a whole in Firefox, as the body of a message Thunderbird composes is;
- a rich text editor in Firefox built as ProseMirror builds claude.ai's prompt field, and one in
  Chromium of the kind chat programs write messages in, which the channel focuses as it opens.

LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_webEditors.py

Each class is one NVDA and one browser, which goes to each page from its address bar; each page's tests
are steps, each starting where the one before left the page. No session ever speaks an embedded object
character or Slate's zero-width space.
"""

import time
from collections.abc import Iterator

import chromiumSession
import desktopSession
import pytest
import webSession
from desktopSession import DesktopSession
from webSteps import EXIT_BOUND, SETTLE, STARTUP_BOUND, STEP_BOUND, TIMED_SPEECH, Session, step, typeEchoed

#: What stands in an object's text for each object inside it, which must never be spoken.
EMBEDDED_OBJECT = "\N{OBJECT REPLACEMENT CHARACTER}"
#: What Slate puts in an empty line, which must never reach the synthesizer as the line.
ZERO_WIDTH = "\N{ZERO WIDTH NO-BREAK SPACE}"
#: How deep the walk for a box goes from a browser's application object.
SEARCH_DEPTH = 40

#: The comment box: its page, its name, what it is said to be as it takes the focus, and the lines
#: typed into it, each a word so that the typing echo is the word's letters.
COMMENT_PAGE = "commentBox.html"
COMMENT = "Add a comment..."
COMMENT_BOX = f"{COMMENT} section multi line editable"
FIRST = "first"
SECOND = "second"
#: The comment box of LONG_LINES lines, more than the 500 embedded objects once asked whether they held
#: the caret.
LONG_COMMENT_PAGE = "longCommentBox.html"
LONG_LINES = 600

#: The message box built as WhatsApp's, and what is typed into it, word by word.
COMPOSE_PAGE = "composeBox.html"
COMPOSE = "Type a message to Ala"
WORDS = ("see", "you", "soon")

#: The Slate box, and its two lines either side of the empty one.
SLATE_PAGE = "slateBox.html"
SLATE_BOX = "Message to Ala"
SLATE_FIRST = "Testing"
SLATE_SECOND = "More test"

#: The fields holding a word joined by an apostrophe, what each says as it takes the focus, before its
#: text, and what each Control+Right says from the start of the text, and each Control+Left from its
#: end. The apostrophe goes with "isn", as in Firefox's word and NVDA's on Windows; at the punctuation
#: level "some" it is left to the synthesizer, which does not say it.
CONTRACTIONS_PAGE = "contractions.html"
CONTRACTION_FIELDS = (
	"Entry edit has auto complete",
	"Area edit multi line",
	"Box section multi line editable",
)
CONTRACTION_TEXT = "This isn't a test"
FORWARD = ("This", "isn'", "t", "a", "test")
BACK = ("test", "a", "t", "isn'", "This")

#: The page editable as a whole: what the document says of itself as it takes the focus, before its
#: current line, and its paragraphs, the second empty.
DOCUMENT_PAGE = "messageBody.html"
DOCUMENT = "Message body fixture document multi line editable"
DOCUMENT_LINES = ("Hello Dan,", "blank", "The meeting moved to Friday.", "Thanks")

#: The ProseMirror editor: what NVDA says as it takes the focus, before its current line, its
#: paragraphs as the fixture fills it, and the lines Firefox wraps the long one into.
EDITOR_PAGE = "firefoxEditor.html"
EDITOR = "Write your prompt edit multi line"
EDITOR_FIRST = "Alpha beta gamma"
BROKEN = ("Second line", "after a break")
WRAPPED = (
	"one two three four five six seven eight nine",
	"ten eleven twelve thirteen fourteen fifteen",
	"sixteen seventeen eighteen nineteen",
	"twenty",
)
EDITOR_LAST = "Last words here"

#: Chromium's chat composer, as it says itself with the focus.
COMPOSER_PAGE = "chromiumComposer.html"
COMPOSER = "Message  number general edit multi line"


def _start(tmp_path_factory: pytest.TempPathFactory, browser: str, env: dict[str, str]) -> Iterator[Session]:
	webSession.requireBrowseLibraries()
	directory = tmp_path_factory.mktemp(browser)
	with DesktopSession(directory / "desktop") as desktop:
		if browser == "chromium":
			chromiumSession.clearAccessibilityStatus()
		nvda = desktop.startNVDA(webSession.BROWSE_CONFIG, env=env)
		nvda.waitForLog("NVDA initialized", STARTUP_BOUND)
		# On a page no test reads, so that each test's page is one the browser goes to.
		if browser == "chromium":
			program = chromiumSession.startChromium(desktop, "basic.html")
		else:
			program = webSession.startFirefox(desktop, "basic.html")
		nvda.waitForLog("Buffer rendered", STARTUP_BOUND)
		yield Session(desktop, nvda, program, directory)


@pytest.fixture(scope="class")
def firefox(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Session]:
	yield from _start(tmp_path_factory, "firefox", TIMED_SPEECH)


@pytest.fixture(scope="class")
def staleFirefox(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Session]:
	yield from _start(tmp_path_factory, "staleFirefox", {**TIMED_SPEECH, "LINDA_STALE_CARET": COMMENT})


@pytest.fixture(scope="class")
def chromium(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Session]:
	yield from _start(tmp_path_factory, "chromium", TIMED_SPEECH)


def openPage(session: Session, page: str, *expected: str) -> None:
	"""Go to page, under webSession.PAGES, from the browser's address bar, wait for NVDA to say expected
	as it loads, and stop the reading."""
	desktop = session.desktop
	mark = desktop.mark()
	desktop.press("ctrl+l")
	deadline = time.monotonic() + STEP_BOUND
	while not any("address" in text.lower() for text in desktop.spokenSince(mark)):
		assert time.monotonic() < deadline, f"no address bar: {desktop.spokenSince(mark)}"
		time.sleep(0.05)
	time.sleep(SETTLE)
	desktop.typeText(webSession.pageURL(page))
	time.sleep(SETTLE)
	mark = desktop.mark()
	desktop.press("Return")
	desktop.expect(*expected, since=mark, timeout=STARTUP_BOUND)
	desktop.press("Control_L")
	time.sleep(SETTLE)


def toTop(session: Session) -> None:
	"""Control+Home, from wherever the page's reading as it loaded was stopped."""
	session.desktop.press("ctrl+Home")
	time.sleep(SETTLE)


def _named(node, name: str, depth: int = 0):
	if node is None or depth > SEARCH_DEPTH:
		return None
	if node.get_name() == name:
		return node
	for index in range(node.get_child_count()):
		if (found := _named(node.get_child_at_index(index), name, depth + 1)) is not None:
			return found
	return None


def _box(name: str):
	"""The box named name, read straight from the browser."""
	Atspi = desktopSession._atspi()
	desktop = Atspi.get_desktop(0)
	desktop.clear_cache()
	for index in range(desktop.get_child_count()):
		app = desktop.get_child_at_index(index)
		if app is None or app.get_toolkit_name() not in ("Gecko", "Chromium"):
			continue
		box = _named(app, name)
		if box is not None:
			return box
	raise AssertionError(f"no browser shows {name!r}")


def boxText() -> str:
	"""The comment box's own text."""
	return desktopSession._atspi().Text.get_text(_box(COMMENT), 0, -1)


def composeTexts() -> tuple[str, str]:
	"""The message box's own text and its paragraph's."""
	Atspi = desktopSession._atspi()
	entry = _box(COMPOSE)
	paragraph = entry.get_child_at_index(0)
	assert paragraph.get_role() == Atspi.Role.PARAGRAPH, paragraph.get_role_name()
	return Atspi.Text.get_text(entry, 0, -1), Atspi.Text.get_text(paragraph, 0, -1)


def typeWords(session: Session, words: tuple[str, ...]) -> None:
	for index, word in enumerate(words):
		if index:
			step(session, "space", "space")
		typeEchoed(session, word)


def nothingHiddenWasSpoken(session: Session) -> None:
	spoken = session.desktop.spokenSince(0)
	assert not [record for record in spoken if EMBEDDED_OBJECT in record or ZERO_WIDTH in record], spoken


def exitCleanly(session: Session) -> None:
	session.desktop.press("Escape")
	time.sleep(SETTLE)
	step(session, "Insert+q", "Exit Linda…")
	session.desktop.press("Return")
	nvda = session.nvda
	nvda.waitForExit(EXIT_BOUND)
	assert nvda.process.returncode == 0, nvda.describe()
	nvda.assertClean(logNames=("nvda.log",))


class _InEitherBrowser:
	"""The comment box, the message box and the Slate box, in Firefox and in Chromium."""

	@pytest.fixture(autouse=True)
	def recoverAfterAFailure(self, request: pytest.FixtureRequest, session: Session) -> Iterator[None]:
		failed = request.session.testsfailed
		yield
		if request.session.testsfailed > failed and session.nvda.process.poll() is None:
			session.desktop.press("Escape", "Escape", gap=SETTLE)

	def test_returnOnTheCommentBoxSwitchesToFocusMode(self, session: Session):
		openPage(session, COMMENT_PAGE, "main landmark heading level 1 A video")
		toTop(session)
		step(session, "ctrl+Home", "heading level 1 A video")
		step(session, "e", COMMENT_BOX)
		step(session, "Return", "Focus mode", f"{COMMENT_BOX} blank")

	def test_theCommentBoxsFirstLineIsReviewed(self, session: Session):
		typeEchoed(session, FIRST)
		assert boxText() == FIRST
		step(session, "Left", FIRST[-1])
		step(session, "Insert+Up", FIRST)
		step(session, "Home", FIRST[0])
		step(session, "End", "blank")

	def test_theCommentBoxsLinesAfterReturnAreReviewed(self, session: Session):
		session.desktop.press("Return")
		typeEchoed(session, SECOND)
		# The structure that left NVDA reading nothing in the box: the second line in a block of its
		# own, and the first in the box's text or in a block too.
		assert EMBEDDED_OBJECT in boxText()
		step(session, "Up", FIRST)
		step(session, "Down", SECOND)
		step(session, "Left", SECOND[-1])
		step(session, "Insert+Up", SECOND)
		step(session, "ctrl+Home", FIRST)
		step(session, "Right", FIRST[1])
		step(session, "ctrl+End", SECOND)
		step(session, "Home", SECOND[0])
		step(session, "Up", FIRST)

	def test_backspaceInTheCommentBoxSaysTheCharacterThatWent(self, session: Session):
		step(session, "ctrl+End", SECOND)
		step(session, "BackSpace", SECOND[-1])
		step(session, "Insert+Up", SECOND[:-1])

	def test_returnOnTheMessageBoxSwitchesToFocusMode(self, session: Session):
		openPage(session, COMPOSE_PAGE, "main landmark heading level 1 Chat with Ala")
		toTop(session)
		step(session, "e", f"{COMPOSE} edit…")
		step(session, "Return", "Focus mode")

	def test_whatWasTypedInTheMessageBoxIsReviewed(self, session: Session):
		typeWords(session, WORDS)
		assert composeTexts() == (EMBEDDED_OBJECT, " ".join(WORDS))
		step(session, "Left", WORDS[-1][-1])
		step(session, "ctrl+Left", WORDS[-1])
		step(session, "Insert+Up", " ".join(WORDS))
		step(session, "Home", WORDS[0][0])
		step(session, "Right", WORDS[0][1])

	def test_ctrlRightReadsLastWordWithPunctuation(self, session: Session):
		"""Control+Right in a text area reads the last word rather than 'blank', including across
		hyphens, commas and question marks (issue 66)."""
		step(session, "Escape", "Browse mode")
		step(session, "e", "Notes edit…")
		step(session, "Return", "Focus mode")
		for text, lastWord, maxSteps in (
			("one two three", "three", 3),
			("a-b-c", "c", 5),
			("hello, world? test", "test", 5),
		):
			session.desktop.press("ctrl+a", "BackSpace")
			time.sleep(SETTLE)
			session.desktop.typeText(text)
			time.sleep(SETTLE)
			session.desktop.press("Home")
			time.sleep(SETTLE)
			heard: list[str] = []
			for _ in range(maxSteps):
				mark = session.desktop.mark()
				session.desktop.press("ctrl+Right")
				deadline = time.monotonic() + 3.0
				while not session.desktop.spokenSince(mark) and time.monotonic() < deadline:
					time.sleep(0.05)
				time.sleep(SETTLE)
				chunk = [s for s in session.desktop.spokenSince(mark) if s.strip()]
				heard.extend(chunk)
				if chunk and chunk[-1] == lastWord:
					break
			assert heard and heard[-1] == lastWord, (text, heard)
			assert "blank" not in heard, (text, heard)
		step(session, "Escape", "Browse mode")

	def test_theSlateBoxsEmptyLineIsBlank(self, session: Session):
		openPage(session, SLATE_PAGE, "main landmark heading level 1 Chat with Ala")
		toTop(session)
		step(session, "e", f"{SLATE_BOX} edit…")
		step(session, "Return", "Focus mode")
		step(session, "ctrl+Home", SLATE_FIRST)
		step(session, "Down", "blank")
		step(session, "Down", SLATE_SECOND)
		step(session, "Up", "blank")
		step(session, "Up", SLATE_FIRST)

	def test_theSlateBoxsEmptyLineIsBlankInBrowseModeToo(self, session: Session):
		step(session, "Escape", "Browse mode")
		step(session, "ctrl+Home", "out of edit heading level 1 Chat with Ala")
		step(session, "Down", f"{SLATE_BOX} edit…")
		step(session, "Down", "blank")
		step(session, "Down", SLATE_SECOND)


class TestFirefox(_InEitherBrowser):
	@pytest.fixture
	def session(self, firefox: Session) -> Session:
		return firefox

	@pytest.mark.parametrize("field", CONTRACTION_FIELDS)
	def test_eachPartOfAWordJoinedByAnApostrophe(self, session: Session, field: str):
		"""Firefox's caret stops inside such a word, at "isn" and at "t" of "isn't", and Firefox makes each
		part a word of its own; on Linux Control+Right stops at the end of each word it moves over. NVDA
		on Windows reads each part on the side of the apostrophe the caret is on, and so must Linda:
		"isn't" read at both stops gave no way to tell which part the caret was in."""
		if field == CONTRACTION_FIELDS[0]:
			openPage(session, CONTRACTIONS_PAGE, "main landmark heading level 1 Contractions")
			toTop(session)
		step(session, "e", f"{field} {CONTRACTION_TEXT}")
		step(session, "Return", "Focus mode")
		step(session, "ctrl+Home", CONTRACTION_TEXT)
		for word in FORWARD:
			step(session, "ctrl+Right", word)
		for word in BACK:
			step(session, "ctrl+Left", word)
		step(session, "Escape", "Browse mode")

	def test_anEditableDocumentTakesTheFocus(self, session: Session):
		# Firefox may still be building the page's objects as the document takes the focus, and the
		# text read then is what it has built.
		openPage(session, DOCUMENT_PAGE, f"{DOCUMENT}…")
		time.sleep(1 + SETTLE)
		# Once built, it says its name, its role and the line the caret is on, not the characters
		# standing for its paragraphs.
		step(
			session,
			"Insert+Tab",
			f"Message body fixture document focused multi line editable {DOCUMENT_LINES[0]}",
		)

	def test_upAndDownReadEachLineOfTheDocument(self, session: Session):
		for line in DOCUMENT_LINES[1:]:
			step(session, "Down", line)
		for line in reversed(DOCUMENT_LINES[:-1]):
			step(session, "Up", line)

	def test_leftAndRightReadEachCharacterOfTheDocument(self, session: Session):
		step(session, "Right", "e")
		step(session, "Right", "l")
		step(session, "Left", "e")
		step(session, "Home", "H")

	def test_enterOnTheEditorSwitchesToFocusMode(self, session: Session):
		# The page is read as it loads, the editor's paragraphs among it.
		openPage(session, EDITOR_PAGE, f"{EDITOR} {EDITOR_FIRST}", f"{EDITOR_LAST} out of edit")
		toTop(session)
		step(session, "ctrl+Home", "heading level 1 New chat")
		step(session, "e", f"{EDITOR} {EDITOR_FIRST}")
		# The editor takes the focus and says its name, its role and the line the caret is on.
		step(session, "Return", "Focus mode", f"{EDITOR} {EDITOR_FIRST}")

	def test_upAndDownReadEachLineOfTheEditor(self, session: Session):
		step(session, "ctrl+Home", EDITOR_FIRST)
		# Into a paragraph, across the line break inside it, into the empty paragraph, through the lines
		# Firefox wraps a long paragraph into, and back.
		for line in (*BROKEN, "blank", *WRAPPED, EDITOR_LAST):
			step(session, "Down", line)
		for line in (*reversed(WRAPPED), "blank", *reversed(BROKEN), EDITOR_FIRST):
			step(session, "Up", line)

	def test_charactersAcrossAParagraphBreak(self, session: Session):
		step(session, "ctrl+Home", EDITOR_FIRST)
		step(session, "Right", "l")
		step(session, "End", "blank")
		step(session, "Right", "S")
		step(session, "Left", "blank")
		step(session, "Home", "A")
		step(session, "ctrl+End", EDITOR_LAST)
		step(session, "Home", "L")
		step(session, "ctrl+Home", EDITOR_FIRST)

	def test_wordsAcrossAParagraphBreak(self, session: Session):
		step(session, "ctrl+Home", EDITOR_FIRST)
		# Firefox on Linux stops at the end of each word, and the word moved over is read, the last of a
		# paragraph too.
		step(session, "ctrl+Right", "Alpha")
		step(session, "ctrl+Right", "beta")
		step(session, "ctrl+Right", "gamma")
		step(session, "ctrl+Right", "Second")
		step(session, "ctrl+Left", "Second")
		step(session, "ctrl+Left", "gamma")

	def test_readCurrentLineAndSayAll(self, session: Session):
		step(session, "ctrl+End", EDITOR_LAST)
		step(session, "Insert+Up", EDITOR_LAST)
		step(session, "ctrl+Home", EDITOR_FIRST)
		mark = session.desktop.mark()
		session.desktop.press("Insert+Down")
		session.desktop.expect(f"{EDITOR_FIRST}…", since=mark, timeout=STEP_BOUND)
		time.sleep(STEP_BOUND)
		spoken = " ".join(session.desktop.spokenSince(mark))
		expected = " ".join((EDITOR_FIRST, *BROKEN, *WRAPPED, EDITOR_LAST))
		assert " ".join(spoken.split()) == expected, spoken

	def test_selectionIsReported(self, session: Session):
		step(session, "ctrl+Home", EDITOR_FIRST)
		step(session, "shift+Down", f"{EDITOR_FIRST} selected")
		step(session, "shift+Down", f"{BROKEN[0]}  selected")
		step(session, "shift+Up", f"{BROKEN[0]}  unselected")
		step(session, "shift+Right", "S selected")
		step(session, "shift+Left", "S unselected")
		step(session, "ctrl+Home", EDITOR_FIRST, f"{EDITOR_FIRST} unselected")

	def test_typingIntoNewParagraphsAndLines(self, session: Session):
		step(session, "ctrl+End", EDITOR_LAST)
		session.desktop.press("Return")
		time.sleep(SETTLE)
		typeEchoed(session, "on")
		session.desktop.press("shift+Return")
		time.sleep(SETTLE)
		typeEchoed(session, "it")
		step(session, "Up", "on")
		step(session, "Up", EDITOR_LAST)
		step(session, "Down", "on")
		step(session, "Down", "it")
		# An empty paragraph after it, which ProseMirror fills with its trailing break.
		session.desktop.press("Return")
		time.sleep(SETTLE)
		step(session, "Up", "it")
		step(session, "Down", "blank")

	def test_deleteSaysTheCharacterThatComesUnderTheCaret(self, session: Session):
		step(session, "ctrl+Home", EDITOR_FIRST)
		# As NVDA does in every field: the character now at the caret.
		step(session, "Delete", "l")
		step(session, "Insert+Up", EDITOR_FIRST[1:])

	def test_backspaceInAnEmptyParagraphSaysTheCharacterThatWent(self, session: Session):
		# As in the user's log of claude.ai's prompt field: one character typed into an empty paragraph,
		# which then said "blank".
		step(session, "ctrl+End", "blank")
		typeEchoed(session, "z")
		step(session, "BackSpace", "z")

	def test_backspaceInTheMiddleOfALineSaysTheCharacterThatWent(self, session: Session):
		step(session, "ctrl+End", "blank")
		step(session, "Up", "it")
		step(session, "Home", "i")
		step(session, "Right", "t")
		typeEchoed(session, "z")
		step(session, "BackSpace", "z")

	def test_tabIntoTheEditorReadsItsLine(self, session: Session):
		step(session, "Escape", "Browse mode")
		step(session, "b", "Send button")
		step(session, "shift+Tab", f"{EDITOR}…", "Focus mode")

	def test_nothingHiddenWasSpoken(self, session: Session):
		nothingHiddenWasSpoken(session)

	def test_exitIsClean(self, session: Session):
		exitCleanly(session)


class TestFirefoxStaleCaret:
	"""The comment box in Firefox, with its caret given one read late after each move; each line must
	still be read where the caret lands, the blank line between two lines included."""

	@pytest.fixture
	def session(self, staleFirefox: Session) -> Session:
		return staleFirefox

	def test_twoLinesAndABlankOneAreTyped(self, session: Session):
		openPage(session, COMMENT_PAGE, "main landmark heading level 1 A video")
		toTop(session)
		step(session, "ctrl+Home", "heading level 1 A video")
		step(session, "e", COMMENT_BOX)
		step(session, "Return", "Focus mode", f"{COMMENT_BOX} blank")
		typeEchoed(session, FIRST)
		session.desktop.press("Return", "Return")
		typeEchoed(session, SECOND)
		assert boxText() == EMBEDDED_OBJECT * 3

	def test_eachLineIsReadWhereTheCaretLands(self, session: Session):
		step(session, "ctrl+Home", FIRST)
		step(session, "Down", "blank")
		step(session, "Down", SECOND)
		step(session, "Up", "blank")
		step(session, "Up", FIRST)
		step(session, "Down", "blank")
		step(session, "Down", SECOND)

	def test_fromTheEndOfTheLastLine(self, session: Session):
		# Down on the last line goes to its end, and Up from there keeps that column: into the blank
		# line, then to the end of the first line, as in the user's report.
		step(session, "ctrl+End", SECOND)
		step(session, "Up", "blank")
		step(session, "Up", FIRST)
		step(session, "Down", "blank")
		step(session, "Down", SECOND)

	def test_charactersOnEitherSide(self, session: Session):
		step(session, "ctrl+End", SECOND)
		step(session, "Home", SECOND[0])
		step(session, "Right", SECOND[1])
		step(session, "ctrl+Home", FIRST)
		step(session, "Right", FIRST[1])
		step(session, "Insert+Up", FIRST)

	def test_aLongBoxIsReadWhereTheCaretLands(self, session: Session):
		# Each key asks the paragraphs nearest the one the caret left, and the first and the last, so that
		# the line the caret lands on is found in a few calls however long the box.
		openPage(session, LONG_COMMENT_PAGE, "main landmark heading level 1 A long comment")
		toTop(session)
		step(session, "ctrl+Home", "heading level 1 A long comment")
		step(session, "e", f"{COMMENT_BOX}…")
		step(session, "Return", "Focus mode")
		step(session, "ctrl+End", f"Line {LONG_LINES}")
		step(session, "Up", f"Line {LONG_LINES - 1}")
		step(session, "Up", f"Line {LONG_LINES - 2}")
		step(session, "Down", f"Line {LONG_LINES - 1}")
		step(session, "ctrl+Home", "Line 1")
		step(session, "Down", "Line 2")

	def test_nothingHiddenWasSpoken(self, session: Session):
		nothingHiddenWasSpoken(session)

	def test_exitIsClean(self, session: Session):
		exitCleanly(session)


class _ChromiumComposer:
	"""Chromium's chat composer, which TestChromium reads before its other pages: opened after them, the
	composer echoed the first letter typed into it and no more."""

	def test_theComposerIsInFocusModeWhenTheChannelOpens(self, session: Session):
		openPage(session, COMPOSER_PAGE, f"{COMPOSER}…", "Focus mode")

	def test_typingInTheComposerIsEchoedAndReadBack(self, session: Session):
		typeEchoed(session, "hello")
		step(session, "Left", "o")
		step(session, "Insert+Up", "hello")

	def test_shiftEnterStartsAParagraph(self, session: Session):
		session.desktop.press("End", "shift+Return")
		time.sleep(SETTLE)
		typeEchoed(session, "yo")
		step(session, "Up", "hello")
		step(session, "Down", "yo")
		step(session, "End", "blank")
		step(session, "shift+Home", "yo selected")
		step(session, "ctrl+Home", "hello")

	def test_anEmojiIsReadByItsName(self, session: Session):
		session.desktop.press("ctrl+End", "space", "ctrl+i", "space")
		time.sleep(SETTLE)
		typeEchoed(session, "ok")
		step(session, "Insert+Up", "yo smiling face ok")
		step(session, "ctrl+Left", "ok")
		step(session, "Left", "space")
		step(session, "Left", "smiling face")

	def test_enterSendsTheMessage(self, session: Session):
		session.desktop.press("ctrl+End", "Return")
		time.sleep(SETTLE)
		step(session, "Escape", "Browse mode")
		step(session, "shift+i", "Messages list with 2 items 2. You: hello yo ok")
		step(session, "e", f"form {COMPOSER}…")
		step(session, "Return", "Focus mode")


class TestChromium(_InEitherBrowser, _ChromiumComposer):
	@pytest.fixture
	def session(self, chromium: Session) -> Session:
		return chromium

	def test_longEditorRespondsWhileMovingAndEditing(self, session: Session):
		"""Focusing a long editor and moving one line used to block speech for several seconds each."""
		openPage(session, LONG_COMMENT_PAGE, "main landmark heading level 1 A long comment")
		toTop(session)
		step(session, "Tab", "Focus mode", timeout=2)
		step(session, "ctrl+End", f"Line {LONG_LINES}", timeout=1.5)
		step(session, "Up", f"Line {LONG_LINES - 1}", timeout=1.5)
		step(session, "shift+Home", f"Line {LONG_LINES - 1} selected", timeout=1.5)
		session.desktop.typeText("replaced")
		step(session, "Insert+Up", "replaced", timeout=1.5)
		step(session, "Down", f"Line {LONG_LINES}", timeout=1.5)
		step(session, "Up", "replaced", timeout=1.5)
		step(session, "Escape", "Browse mode", timeout=1.5)

	def test_nothingHiddenWasSpoken(self, session: Session):
		nothingHiddenWasSpoken(session)

	def test_exitIsClean(self, session: Session):
		exitCleanly(session)
