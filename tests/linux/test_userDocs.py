"""The user guide, the commands quick reference and the change log: built from NVDA's own Markdown with
NVDA's own converter, each page with Linda's notice at its top, and opened by the Help menu's three
items and by F1 in a dialog through the desktop's default browser, for which a stand-in xdg-open on
PATH writes down what it was asked to open.

The tests read the application's generated pages, and convert a translation's XLIFF as the build does.

	nix develop . -c tests/linux/rig --bind SCRATCH python3 -m pytest --basetemp=SCRATCH/NAME tests/linux/test_userDocs.py
"""

import os
import subprocess
import sys
import time
from pathlib import Path

import desktopSession
import harness
from desktopSession import DesktopSession

ROOT = harness.ROOT
USER_DOCS = Path(os.environ.get("LINDA_DOC_DIR", harness.SOURCE.parent / "user_docs"))
DOC_SOURCES = ROOT / "user_docs"
PAGES = ("userGuide.html", "keyCommands.html", "changes.html")
NOTICE = (
	'<body>\n<div id="lindaNotice" role="note"><p>'
	"This is NVDA's own documentation, and Linda follows it. "
	"Where it says the NVDA key, Linda calls that key the Linda key. "
	"What it says about Windows, the installer and Windows programs does not apply to Linda."
	"</p></div>\n<h1 "
)
SESSION_CONFIG = harness.HERE / "fixtures" / "sessionConfig" / "nvda.ini"
GTK = ("gtkFixture", "Fixture window")
AT_START = ("Fixture window", "Press me button Does nothing Alt plus P")


def buildArtifacts(*arguments: str) -> subprocess.CompletedProcess:
	return subprocess.run(
		[sys.executable, str(ROOT / "tools" / "build-artifacts"), *arguments],
		capture_output=True,
		text=True,
		check=False,
		timeout=600,
	)


def fakeXdgOpen(tmpPath: Path) -> tuple[dict[str, str], Path]:
	"""An environment whose xdg-open writes each argument it is given as a line of the file returned."""
	fakeBin = tmpPath / "bin"
	fakeBin.mkdir()
	opened = tmpPath / "opened"
	xdgOpen = fakeBin / "xdg-open"
	xdgOpen.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >> {opened}\n', encoding="utf-8")
	xdgOpen.chmod(0o755)
	env = {"PATH": f"{fakeBin}:{os.environ['PATH']}", "XDG_CACHE_HOME": str(tmpPath / "cache")}
	return env, opened


def openedLines(opened: Path, count: int, timeout: float = 30) -> list[str]:
	deadline = time.monotonic() + timeout
	lines: list[str] = []
	while time.monotonic() < deadline and len(lines) < count:
		time.sleep(0.05)
		if opened.exists():
			lines = opened.read_text(encoding="utf-8").splitlines()
	return lines


def redirectTarget(url: str) -> str:
	"""Where the context help redirect at the file URL url sends the browser."""
	assert url.startswith("file:///"), url
	text = Path(url.removeprefix("file://")).read_text(encoding="utf-8")
	start = text.index('content="0;url=') + len('content="0;url=')
	return text[start : text.index('"', start)]


def test_buildHasEveryLanguagesPagesWithTheNotice():
	harness.requireRig()
	for page in PAGES:
		text = (USER_DOCS / "en" / page).read_text(encoding="utf-8")
		assert NOTICE in text, page
		assert text.count('id="lindaNotice"') == 1, page
	# Every language with a user guide in either form has its pages.
	languages = [d.name for d in DOC_SOURCES.iterdir() if d.is_dir()]
	assert len(languages) > 50
	for language in languages:
		for docType, pages in (("userGuide", ("userGuide", "keyCommands")), ("changes", ("changes",))):
			if any((DOC_SOURCES / language / f"{docType}.{kind}").is_file() for kind in ("md", "xliff")):
				for page in pages:
					text = (USER_DOCS / language / f"{page}.html").read_text(encoding="utf-8")
					assert NOTICE in text, f"{language}/{page}.html"
	assert (
		(USER_DOCS / "pl" / "userGuide.html")
		.read_text(encoding="utf-8")
		.startswith('<!DOCTYPE html>\n<html lang="pl"')
	)


def test_xliffConversionIsUpstreamsOwn(tmp_path: Path):
	"""build-artifacts runs markdownTranslate's generateMarkdown with its unit lookups indexed; the
	Markdown is the same as markdownTranslate run as SCons runs it."""
	harness.requireRig()
	for docType in ("userGuide", "changes"):
		xliff = DOC_SOURCES / "pl" / f"{docType}.xliff"
		upstream = tmp_path / f"{docType}.upstream.md"
		indexed = tmp_path / f"{docType}.indexed.md"
		done = subprocess.run(
			[
				sys.executable,
				"source/markdownTranslate.py",
				"generateMarkdown",
				"-x",
				str(xliff),
				"-o",
				str(upstream),
			],
			cwd=ROOT,
			capture_output=True,
			text=True,
			check=False,
			timeout=300,
		)
		assert done.returncode == 0, done.stderr
		done = buildArtifacts("--xliff-to-markdown", str(xliff), str(indexed))
		assert done.returncode == 0, done.stderr
		assert indexed.read_bytes() == upstream.read_bytes(), docType


def test_helpMenuItemsAndF1OpenTheirPagesInTheBrowser(tmp_path: Path):
	"""From the keyboard, as a person would: each of the Help menu's three documentation items, then F1
	on the language list the settings dialog's General panel opens on, under the rig's desktop."""
	env, opened = fakeXdgOpen(tmp_path)
	with DesktopSession(tmp_path / "desktop") as desktop:
		app = desktop.startApp(desktop.fixture(GTK[0]), title=GTK[1])
		assert app.stdout.readline() == "ready\n"
		desktopSession.activate(GTK[1])
		nvda = desktop.startNVDA(SESSION_CONFIG, env=env)
		desktop.expect(*AT_START, since=0, timeout=60)
		expected = []
		for letter, page in (("u", "userGuide.html"), ("q", "keyCommands.html"), ("n", "changes.html")):
			mark = desktop.mark()
			desktop.press("Insert+n")
			desktop.expect("Preferences sub Menu P 1 of …", since=mark)
			mark = desktop.mark()
			desktop.press("h")
			desktop.expect("User Guide U 1 of …", since=mark)
			mark = desktop.mark()
			desktop.press(letter)
			desktop.expect(AT_START[0], since=mark)
			expected.append(page)
			lines = openedLines(opened, len(expected))
			assert [os.path.basename(line) for line in lines] == expected, lines
			assert os.path.realpath(lines[-1]) == str(USER_DOCS / "en" / page), lines

		mark = desktop.mark()
		desktop.press("Insert+control+g")
		desktop.expect(
			"Linda Settings: General (normal configuration) dialog",
			"Linda Language (requires restart): combo box …",
			since=mark,
			timeout=10,
		)
		desktop.press("F1")
		lines = openedLines(opened, 4)
		assert len(lines) == 4, lines
		target = redirectTarget(lines[3])
		assert target.startswith("file:///") and target.endswith(
			"/user_docs/en/userGuide.html#GeneralSettingsLanguage"
		)
		assert os.path.realpath(target.removeprefix("file://").split("#")[0]) == str(
			USER_DOCS / "en" / "userGuide.html"
		)
		mark = desktop.mark()
		desktop.press("Escape")
		desktop.expect(AT_START[0], since=mark)
		desktop.close()
	assert nvda.process.returncode == 0, nvda.describe()
	nvda.assertClean(logNames=("nvda.log",))
