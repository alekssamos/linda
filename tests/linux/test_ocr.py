"""OCR with Tesseract: NVDA+r reads the navigator object from the screen, and Enter on a recognized word
clicks it. Run under the rig:

	nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_ocr.py
"""

import queue
import threading
from collections.abc import Iterator
from pathlib import Path

import harness
import pytest
from desktopSession import DesktopSession
from test_keys import configText

STARTUP_TIMEOUT = 60.0
#: Seconds one recognition may take on a busy machine.
OCR_TIMEOUT = 30.0
TEXT = "Download the quarterly report"


@pytest.fixture
def desktop(tmp_path: Path) -> Iterator[DesktopSession]:
	with DesktopSession(tmp_path / "desktop") as session:
		yield session


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_recognizesAndActivates(desktop: DesktopSession, tmp_path: Path, theme: str):
	config = tmp_path / "nvda.ini"
	config.write_text(configText("desktop", 6) + "[mouse]\n\tenableMouseTracking = False\n")
	app = desktop.startApp(desktop.fixture("ocrWindow", theme), title="Recognition window")
	desktop.startNVDA(config)
	desktop.expect("Recognition window", since=0, timeout=STARTUP_TIMEOUT)
	mark = desktop.mark()
	desktop.press("Insert+r")
	desktop.expect("Recognizing", "Result document", since=mark, timeout=OCR_TIMEOUT)
	mark = desktop.mark()
	desktop.press("Insert+Up")
	desktop.expect(TEXT, since=mark)
	mark = desktop.mark()
	printed: queue.Queue[str] = queue.Queue()
	threading.Thread(target=lambda: [printed.put(line.strip()) for line in app.stdout], daemon=True).start()
	assert printed.get(timeout=10) == "ready"
	desktop.press("Return")
	assert printed.get(timeout=10) == "clicked"
	desktop.press("Escape")
	desktop.expect(f"{TEXT} button", since=mark)
	desktop.nvda.process.terminate()
	desktop.nvda.waitForExit(20)
	desktop.nvda.assertClean(logNames=("nvda.log",))


def test_languagesAndTsv(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
		import languageHandler

		languageHandler.setLanguage("en")
		from linuxPlatform import tesseract

		assert "eng" in tesseract.getLanguages()
		pick = tesseract._getInitialLanguage
		assert pick("pt_BR", ["eng", "por"]) == "por"
		assert pick("zh_TW", ["chi_sim", "chi_tra", "eng"]) == "chi_tra"
		assert pick("xx", ["deu", "eng"]) == "eng"
		assert pick("xx", ["deu", "fra"]) == "deu"
		import NVDAHelper  # noqa: F401
		from contentRecog import tesseractOcr

		header = "level\\tpage\\tblock\\tpar\\tline\\tword\\tleft\\ttop\\twidth\\theight\\tconf\\ttext"
		rows = [
			"4\\t1\\t1\\t1\\t1\\t0\\t0\\t0\\t90\\t10\\t-1\\t",
			"5\\t1\\t1\\t1\\t1\\t1\\t0\\t0\\t40\\t10\\t96\\tone",
			"5\\t1\\t1\\t1\\t1\\t2\\t50\\t0\\t40\\t10\\t96\\ttwo",
			"5\\t1\\t1\\t1\\t2\\t1\\t0\\t20\\t40\\t10\\t96\\tthree",
			"5\\t1\\t1\\t1\\t2\\t2\\t50\\t20\\t40\\t10\\t96\\t ",
		]
		words = tesseractOcr._parseTsv("\\n".join([header, *rows]))
		assert [[word["text"] for word in line] for line in words] == [["one", "two"], ["three"]]
		""",
	)
	assert not done.problems(), done.problems()


#: A stand-in for tesseract: --list-langs prints what LANGUAGES holds, and any other run sleeps, as a
#: recognition that never ends does.
FAKE_TESSERACT = """#!/bin/sh
if [ "$1" = --list-langs ]; then
	echo 'List of available languages in "/fake" (N):'
	for lang in $LANGUAGES; do echo $lang; done
	echo x >> "$COUNT"
	exit 0
fi
exec sleep 30
"""
#: What a child of these tests starts with: the interpreter's own messages in the right language, and
#: the NVDA modules imported in an order that has no circular import.
CHILD = """
import languageHandler

languageHandler.setLanguage("en")
import NVDAHelper  # noqa: F401
import config
from contentRecog import tesseractOcr
from linuxPlatform import tesseract
"""


def fakeTesseract(directory: Path, languages: str) -> dict[str, str | None]:
	"""The environment that makes a child run a stand-in tesseract with these languages."""
	program = directory / "tesseract"
	program.write_text(FAKE_TESSERACT)
	program.chmod(0o755)
	return {
		"LINDA_TESSERACT": str(program),
		"LANGUAGES": languages,
		"COUNT": str(directory / "count"),
	}


def test_withoutTesseractOrItsLanguagesOcrSaysWhyAndWaitsForNoRestart(tmp_path: Path):
	env = fakeTesseract(tmp_path, "")
	done = harness.runChild(
		tmp_path,
		CHILD
		+ f"""
program = tesseract.findProgram()
assert program == {env["LINDA_TESSERACT"]!r}


def unavailable():
	try:
		tesseractOcr.TesseractOcr()
	except LookupError:
		return tesseract.getUnavailableReason()
	raise AssertionError("a recognizer was made without languages")


assert "no language data" in unavailable()
assert tesseract.getLanguages() == []

# A language installed later is found without a restart.
import os

os.environ["LANGUAGES"] = "eng deu"
assert tesseract.getLanguages() == ["deu", "eng"]
assert tesseract.getUnavailableReason() is None

# A program that is no program is as good as none.
os.environ["LINDA_TESSERACT"] = {str(tmp_path / "missing")!r}
tesseract._languages = None
assert tesseract.findProgram() is None
assert tesseract.getLanguages() == []
assert "not installed" in unavailable()
""",
		env=env,
	)
	assert not done.problems(), done.problems()


def test_theLanguageListIsAskedOnceAndNothingIsSaved(tmp_path: Path):
	env = fakeTesseract(tmp_path, "deu eng")
	done = harness.runChild(
		tmp_path,
		CHILD
		+ f"""
from pathlib import Path

count = Path({env["COUNT"]!r})
for _ in range(5):
	assert tesseract.getConfigLanguage() == "eng"
	tesseractOcr.TesseractOcr()
assert len(count.read_text().split()) == 1, count.read_text()
# What was chosen as a default is not saved as the person's choice.
assert config.conf["tesseractOcr"]["language"] == ""

config.conf["tesseractOcr"]["language"] = "deu"
assert tesseract.getConfigLanguage() == "deu"
config.conf["tesseractOcr"]["language"] = "fra"
assert tesseract.getConfigLanguage() == "eng"
assert len(count.read_text().split()) == 1
tesseract.getLanguages(refresh=True)
assert len(count.read_text().split()) == 2
""",
		env=env,
	)
	assert not done.problems(), done.problems()


def test_aRecognitionThatTakesTooLongIsReportedAndOneThatIsCancelledIsNot(tmp_path: Path):
	env = fakeTesseract(tmp_path, "eng")
	done = harness.runChild(
		tmp_path,
		CHILD
		+ """
import ctypes
import threading
import time

from contentRecog import RecogImageInfo
from linuxPlatform.screenBitmap import PixelQuad

pixels = ((PixelQuad * 10) * 10)()
info = RecogImageInfo(0, 0, 10, 10, 1)


def run(recognizer):
	results = []
	arrived = threading.Event()
	recognizer.recognize(pixels, info, lambda result: (results.append(result), arrived.set()))
	return results, arrived


# Retain the process handle after the recognizer releases it in its finally block.
import subprocess
from unittest.mock import patch

started = []
popen = subprocess.Popen


def rememberProcess(*args, **kwargs):
	process = popen(*args, **kwargs)
	started.append(process)
	return process


tesseract.TIMEOUT = 1
recognizer = tesseractOcr.TesseractOcr("eng")
with patch.object(subprocess, "Popen", rememberProcess):
	results, arrived = run(recognizer)
	assert arrived.wait(15), "a recognition past its time was never reported"
assert isinstance(results[0], Exception), results
assert started and started[-1].poll() is not None, "the program was left running"
assert recognizer._process is None, "the recognizer retained a finished process"

tesseract.TIMEOUT = 60
recognizer = tesseractOcr.TesseractOcr("eng")
results, arrived = run(recognizer)
deadline = time.monotonic() + 15
while recognizer._process is None and time.monotonic() < deadline:
	time.sleep(0.05)
assert recognizer._process is not None, "the program was never started"
process = recognizer._process
recognizer.cancel()
assert not arrived.wait(2), results
assert process.poll() is not None, "a cancelled recognition's program was left running"
""",
		env=env,
	)
	assert not done.problems(), done.problems()


def test_captureUsesOnlyTheVisiblePartOfTheNavigatorObject(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		CHILD
		+ """
from types import SimpleNamespace
from unittest.mock import patch
from contentRecog import recogUi
from locationHelper import RectLTWH

nav = SimpleNamespace(location=RectLTWH(-30, 60, 12000, 80000))
desktop = SimpleNamespace(location=RectLTWH(0, 0, 1920, 1080))
recognizer = tesseractOcr.TesseractOcr("eng")
with (
	patch.object(recogUi.api, "getNavigatorObject", return_value=nav),
	patch.object(recogUi.api, "getDesktopObject", return_value=desktop),
	patch.object(recogUi.ui, "message") as message,
	patch.object(recogUi, "_activeRecog", None),
	patch.object(recogUi, "RefreshableRecogResultNVDAObject") as result,
):
	recogUi.recognizeNavigatorObject(recognizer)
	info = result.call_args.kwargs["imageInfo"]
	assert (info.screenLeft, info.screenTop, info.screenWidth, info.screenHeight) == (0, 60, 1920, 1020)
	assert (info.convertXToScreen(0), info.convertYToScreen(0)) == (0, 60)
	nav.location = RectLTWH(1921, 0, 50, 50)
	recogUi.recognizeNavigatorObject(recognizer)
	message.assert_called_with("Content is not visible")
	result.assert_called_once()
""",
	)
	assert not done.problems(), done.problems()


def test_anImageForRecognitionHasNoMorePixelsThanTheCap(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		CHILD
		+ """
recognizer = tesseractOcr.TesseractOcr("eng")
assert recognizer.getResizeFactor(0, 0) == 1
assert recognizer.getResizeFactor(200, 100) == 3
assert recognizer.getResizeFactor(1000, 1000) == 2
for width, height in ((1000, 1000), (1920, 1080), (3840, 2160), (7680, 4320), (5000, 40), (200, 100)):
	info = RecogImageInfo.createFromRecognizer(0, 0, width, height, recognizer)
	assert info.recogWidth * info.recogHeight <= tesseractOcr.MAX_PIXELS, (width, height)
assert recognizer.getResizeFactor(7680, 4320) < 1
""".replace("RecogImageInfo.", "contentRecog.RecogImageInfo.").replace(
			"recognizer = tesseractOcr",
			"import contentRecog\n\nrecognizer = tesseractOcr",
			1,
		),
	)
	assert not done.problems(), done.problems()


WAYLAND_CHILD = (
	CHILD
	+ """
import globalCommands
import platformFeatures
import ui
from gui import settingsDialogs
from platformFeatures import Feature

spoken = []
ui.message = lambda text, *args, **kwargs: spoken.append(text)
"""
)


def test_ocrIsOfferedOnWaylandWithoutRequiringTesseract(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		WAYLAND_CHILD
		+ """
assert platformFeatures.isSupported(Feature.CONTENT_RECOGNITION)
assert settingsDialogs.TesseractOcrPanel in settingsDialogs.NVDASettingsDialog.categoryClasses
commands = globalCommands.GlobalCommands
assert commands._GlobalCommands__gestures["kb:NVDA+r"] == "recognizeWithTesseractOcr"
assert commands._GlobalCommands__gestures["kb:NVDA+shift+r"] == "recognizeWaylandForeground"
assert commands._GlobalCommands__gestures["kb:NVDA+control+shift+r"] == "recognizeWaylandDesktop"

from linuxPlatform import tesseract

commands.script_recognizeWithTesseractOcr(None, None)
commands.script_recognizeWaylandDesktop(None, None)
assert spoken == [tesseract.getUnavailableReason()] * 2, spoken
""",
		env={
			"LINDA_SESSION_TYPE": "wayland",
			"LINDA_TESSERACT": str(tmp_path / "missing"),
		},
	)
	assert not done.problems(), done.problems()


def test_theSettingsCategoryIsThereOnX11WhetherOrNotTesseractIs(tmp_path: Path):
	for name, program in (("without", str(tmp_path / "missing")), ("with", None)):
		(tmp_path / name).mkdir()
		done = harness.runChild(
			tmp_path / name,
			WAYLAND_CHILD
			+ """
assert platformFeatures.isSupported(Feature.CONTENT_RECOGNITION)
assert settingsDialogs.TesseractOcrPanel in settingsDialogs.NVDASettingsDialog.categoryClasses
""",
			env={"LINDA_SESSION_TYPE": "x11", "LINDA_TESSERACT": program},
		)
		assert not done.problems(), done.problems()


def test_readingTheScreenForOcrDoesNotHoldUpThePointer(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
import threading

from linuxPlatform import pointer, screenBitmap

pixels = []
reader = threading.Thread(
	target=lambda: pixels.append(screenBitmap.ScreenBitmap(40, 30).capturePixels(-10, -10, 40, 30)),
)
# The pointer's connection is in use, as it is while a mouse event is being sent or its object found.
with pointer._lock:
	reader.start()
	reader.join(15)
	assert not reader.is_alive(), "reading the screen waited for the pointer"
assert len(pixels[0]) == 30 and len(pixels[0][0]) == 40
# What is past the screen's edge is black.
assert pixels[0][0][0].rgbRed == pixels[0][0][0].rgbGreen == pixels[0][0][0].rgbBlue == 0
""",
	)
	assert not done.problems(), done.problems()


def test_waylandRecognitionConstructionAndCancellation(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		CHILD
		+ """
from unittest.mock import Mock, patch
from contentRecog import recogUi
from linuxPlatform import portalScreenCast, sessionLock

recognizer = Mock()
result = Mock()
spoken = []


def construct(*, recognizer, capture, validateTarget, desktop=False):
	assert recognizer is expectedRecognizer
	assert capture is portalScreenCast.captureDesktop
	assert validateTarget()
	assert desktop
	return result


expectedRecognizer = recognizer

with (
	patch.object(sessionLock, "isLocked", return_value=False),
	patch.object(recogUi.api, "getFocusObject", return_value=None),
	patch.object(recogUi.ui, "message", side_effect=spoken.append),
	patch.object(recogUi, "_activeRecog", None),
	patch.object(recogUi, "WaylandRecogResult", side_effect=construct) as factory,
):
	recogUi.recognizeWayland(recognizer, desktop=True)
	factory.assert_called_once()
	result.start.assert_called_once()
	assert recogUi._activeRecog is result
	assert spoken == ["Recognizing"], spoken

	recogUi.recognizeWayland(recognizer, desktop=True)
	result.cancel.assert_called_once()
	assert recogUi._activeRecog is None
	factory.assert_called_once()
	assert spoken[-1] == "Recognition cancelled", spoken
""",
		env={"LINDA_SESSION_TYPE": "wayland"},
	)
	assert not done.problems(), done.problems()


def test_waylandPortalWithNoFrameReportsCaptureFailure(tmp_path: Path):
	"""A portal can approve the request but never deliver a frame on a still desktop."""
	done = harness.runChild(
		tmp_path,
		CHILD
		+ """
import os
from unittest.mock import Mock, patch
from contentRecog import recogUi
from linuxPlatform import portalScreenCast as portal

session = portal.ScreenCastSession()
session.session = "/test/session"
session.streams = [(1, {})]
session.bus = Mock()
reply, descriptors = Mock(), Mock()
reply.unpack.return_value = (0,)
descriptors.get.return_value = os.open(os.devnull, os.O_RDONLY)
session.bus.call_with_unix_fd_list_sync.return_value = (reply, descriptors)
gst = Mock(MSECOND=1_000_000)
pipeline = gst.parse_launch.return_value
sink = pipeline.get_by_name.return_value
sink.emit.return_value = None
result = Mock()
result._targetIsCurrent.return_value = True
with (
	patch.object(portal.sessionLock, "isLocked", return_value=False),
	patch.object(portal, "_loadGStreamer", return_value=(gst, Mock())),
	patch.object(portal, "time") as clock,
	patch.object(recogUi, "_activeRecog", result),
	patch.object(recogUi.ui, "message") as message,
):
	clock.monotonic.side_effect = [0, 0, 11]
	try:
		session.capture()
	except RuntimeError as error:
		recogUi.WaylandRecogResult._deliverResult(result, error)
	else:
		raise AssertionError("A capture without a frame succeeded")
	sink.emit.assert_called_once()
	pipeline.set_state.assert_called_with(gst.State.NULL)
	message.assert_called_once_with("The screen sharing portal did not send an image. Try again.")
	assert recogUi._activeRecog is None
	result._onFirstResult.assert_not_called()
""",
		env={"LINDA_SESSION_TYPE": "wayland"},
	)
	assert not done.problems(), done.problems()
