"""Windows coming to the front under marco: each of a program's windows is named, a quick switch there and
back says only where it ends, and a native dialog in a secondary tree is a window of its own.

LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_windowTitles.py
"""

import subprocess
import textwrap
import time
from pathlib import Path

import desktopSession
import harness
import webSession
from desktopSession import PREFIX_MARK, DesktopSession

#: Seconds from starting NVDA to its being ready; a start under the rig takes about three.
STARTUP_BOUND = 60.0
#: Seconds with nothing new spoken after which NVDA is taken to have finished speaking.
QUIET = 1.0
#: Seconds Alt stays down after Tab, as a person's does: long enough for marco's switcher to name the
#: window chosen.
ALT_HELD = 0.15
#: Switches into each program and back.
SWITCHES = 3
GTK_TITLE = "Fixture window"
QT_TITLE = "Qt fixture window"
PRESS_ME = "Press me button Does nothing" + PREFIX_MARK
FIRST = "First window"
SECOND = "Second window"
ALPHA = "Alpha button Alt plus A"
GAMMA = "Gamma check box not checked Alt plus G"


def startNVDA(desktop: DesktopSession) -> harness.Launch:
	nvda = desktop.startNVDA(webSession.BROWSE_CONFIG)
	nvda.waitForLog("NVDA initialized", STARTUP_BOUND)
	return nvda


def waitForQuiet(desktop: DesktopSession, limit: float = 10) -> None:
	"""Wait until NVDA has said nothing new for QUIET seconds."""
	end = time.monotonic() + limit
	count = desktop.mark()
	last = time.monotonic()
	while time.monotonic() < end:
		time.sleep(0.05)
		now = desktop.mark()
		if now != count:
			count, last = now, time.monotonic()
		elif time.monotonic() - last >= QUIET:
			return


def altTab(tabs: int = 1, held: float = ALT_HELD) -> None:
	"""Hold Alt, press Tab tabs times, and let go of Alt held seconds after the last."""
	subprocess.run(["xdotool", "keydown", "alt"], check=True)
	try:
		for _ in range(tabs):
			time.sleep(0.05)
			subprocess.run(["xdotool", "key", "Tab"], check=True)
		time.sleep(held)
	finally:
		subprocess.run(["xdotool", "keyup", "alt"], check=True)


def switchTo(desktop: DesktopSession, title: str, focus: str) -> None:
	waitForQuiet(desktop)
	mark = desktop.mark()
	altTab()
	desktop.expect(title, focus, since=mark)
	waitForQuiet(desktop)


def quitClean(desktop: DesktopSession, nvda: harness.Launch) -> None:
	desktop.close()
	assert nvda.process.returncode == 0, nvda.describe()
	nvda.assertClean(logNames=("nvda.log",))


def test_twoWindowsOfOneProgram(desktop: DesktopSession):
	"""Each of a program's windows is named as the keyboard goes to it, by Alt+Tab or as the program
	brings it to the front."""
	app = desktop.startApp(desktop.fixture("twoWindows"), title=SECOND)
	assert app.stdout.readline() == "ready\n"

	def command(line: str) -> None:
		app.stdin.write(line + "\n")
		app.stdin.flush()
		assert app.stdout.readline() == f"done {line}\n"

	desktopSession.activate(SECOND)
	nvda = startNVDA(desktop)
	desktop.expect(SECOND, GAMMA, since=0, timeout=STARTUP_BOUND)
	waitForQuiet(desktop)
	mark = desktop.mark()
	command("first")
	desktopSession.activate(FIRST)
	desktop.expect(FIRST, ALPHA, since=mark)
	for _ in range(SWITCHES):
		switchTo(desktop, SECOND, GAMMA)
		switchTo(desktop, FIRST, ALPHA)
	waitForQuiet(desktop)
	mark = desktop.mark()
	command("second")
	desktopSession.activate(SECOND)
	desktop.expect(SECOND, GAMMA, since=mark)
	waitForQuiet(desktop)
	assert desktop.spokenSince(mark).count(SECOND) == 1, desktop.spokenSince(mark)
	quitClean(desktop, nvda)


def test_thereAndBackSaysOnlyWhereItEnds(desktop: DesktopSession):
	# A fixture asks for the keyboard as it says it is ready, so the second window is started after that,
	# or the first can take the keyboard back from it.
	qt = desktop.startApp(desktop.fixture("qtFixture"), title=QT_TITLE)
	assert qt.stdout.readline() == "ready\n"
	gtk = desktop.startApp(desktop.fixture("gtkFixture"), title=GTK_TITLE)
	assert gtk.stdout.readline() == "ready\n"
	desktopSession.activate(GTK_TITLE)
	nvda = startNVDA(desktop)
	desktop.expect(GTK_TITLE, PRESS_ME, since=0, timeout=STARTUP_BOUND)
	for there in (0.05, 0.15, 0.3):
		waitForQuiet(desktop)
		mark = desktop.mark()
		altTab()
		time.sleep(there)
		altTab()
		desktop.expect(GTK_TITLE, PRESS_ME, since=mark)
		waitForQuiet(desktop)
		spoken = desktop.spokenSince(mark)
		last = len(spoken) - 1 - spoken[::-1].index(GTK_TITLE)
		assert len(spoken) == last + 2 and spoken[last + 1].startswith(PRESS_ME[:-1]), spoken
		assert desktopSession.activeTopLevelNames() == [GTK_TITLE]
	quitClean(desktop, nvda)


def test_nativeDialogInSecondaryTreeIsTopLevelAndShadowGroupingIsIgnored(tmp_path: Path):
	"""Native GTK dialogs under a secondary AT-SPI application (such as Electron's save dialog) count
	as top-level windows instead of being dropped with Firefox's shadow GTK frame/grouping."""
	code = textwrap.dedent(
		"""\
		import NVDAHelper  # noqa: F401
		from linuxPlatform.atspi import client as atspiClient
		from linuxPlatform.atspi import handler

		secApp = atspiClient.Node(":1.99", "/org/a11y/atspi/accessible/10", None)
		frame = atspiClient.Node(":1.99", "/org/a11y/atspi/accessible/11", None)
		grouping = atspiClient.Node(":1.99", "/org/a11y/atspi/accessible/12", None)
		dialog = atspiClient.Node(":1.99", "/org/a11y/atspi/accessible/20", None)
		button = atspiClient.Node(":1.99", "/org/a11y/atspi/accessible/21", None)
		alert = atspiClient.Node(":1.99", "/org/a11y/atspi/accessible/30", None)
		chooser = atspiClient.Node(":1.99", "/org/a11y/atspi/accessible/40", None)
		parents = {
			secApp.key: None,
			frame.key: secApp,
			grouping.key: frame,
			dialog.key: secApp,
			button.key: dialog,
			alert.key: secApp,
			chooser.key: secApp,
		}
		roles = {
			secApp.key: "application",
			frame.key: "frame",
			grouping.key: "grouping",
			dialog.key: "dialog",
			button.key: "push button",
			alert.key: "alert",
			chooser.key: "file chooser",
		}

		class FakeClient:
			def parent(self, node):
				return parents.get(node.key)

			def role(self, node):
				return roles[node.key]

			topLevel = atspiClient.Client.topLevel

		oldClient = atspiClient.client
		atspiClient.client = FakeClient()
		handler._underRoot.clear()
		handler._topLevels.clear()
		try:
			realClient = atspiClient.client
			result = {
				"shadowGrouping": handler._inShadowTree(grouping),
				"shadowFrame": handler._inShadowTree(frame),
				"topFrame": handler._isTopLevel(frame),
				"topOfGrouping": top.key if (top := handler._topLevelOf(grouping)) else None,
				"clientTopGrouping": top.key if (top := realClient.topLevel(grouping)) else None,
				"shadowDialog": handler._inShadowTree(dialog),
				"shadowButton": handler._inShadowTree(button),
				"shadowAlert": handler._inShadowTree(alert),
				"shadowChooser": handler._inShadowTree(chooser),
				"topDialog": handler._isTopLevel(dialog),
				"topAlert": handler._isTopLevel(alert),
				"topChooser": handler._isTopLevel(chooser),
				"topButton": handler._isTopLevel(button),
				"topOfButton": list(top.key) if (top := handler._topLevelOf(button)) else None,
				"clientTopButton": list(top.key) if (top := realClient.topLevel(button)) else None,
				"winDialog": (
					ev[0]
					if (ev := handler._asWindowEvent(("object:state-changed:active", dialog, 1, 0, None)))
					else None
				),
				"winFrame": handler._asWindowEvent(("object:state-changed:active", frame, 1, 0, None)),
			}
		finally:
			handler._underRoot.clear()
			handler._topLevels.clear()
			atspiClient.client = oldClient
		"""
	)
	done = harness.runChild(tmp_path, code, timeout=60)
	assert done.error is None, f"{done.error}\n{done.stderr[-4000:]}"
	v = done.value
	assert v["shadowGrouping"] is True
	assert v["shadowFrame"] is True
	assert v["topFrame"] is False
	assert v["topOfGrouping"] is None
	assert v["clientTopGrouping"] is None
	assert v["shadowDialog"] is False
	assert v["shadowButton"] is False
	assert v["shadowAlert"] is False
	assert v["shadowChooser"] is False
	assert v["topDialog"] is True
	assert v["topAlert"] is True
	assert v["topChooser"] is True
	assert v["topButton"] is False
	assert v["topOfButton"] == [":1.99", "/org/a11y/atspi/accessible/20"]
	assert v["clientTopButton"] == v["topOfButton"]
	assert v["winDialog"] == "window:activate"
	assert v["winFrame"] is None
