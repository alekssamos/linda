"""Code that harness.runChild runs ahead of a test's own: NVDA's import cycle entered as core.main
enters it, a placeholder focus and desktop, and braille started and stopped in core.main's order, which
test_inputAtRest.py and the tests that start what it starts share.
"""

#: Enters NVDA's import cycle where core.main does.
PRELUDE = """
import NVDAHelper  # noqa: F401
import languageHandler

# core.main sets the language before inputCore, which reads it to find the locale's gesture map.
languageHandler.setLanguage("en")
"""

#: A placeholder focus and desktop, as upstream's unit tests use, and the watchdog observer that
#: keyboardHandler.initialize receives from core.main.
OBJECTS = """
import globalVars
import watchdog
from NVDAObjects import NVDAObject


class Placeholder(NVDAObject):
	processID = None
	windowThreadID = 0

	def _isEqual(self, other):
		return False

	@staticmethod
	def objectFromPoint(x, y):
		return None


Observer = watchdog.WatchdogObserver


globalVars.focusObject = globalVars.desktopObject = Placeholder()
globalVars.focusAncestors = []

import speech

# Speech's state and the say all handler, which executing a gesture consults, without loading a
# synthesizer.
speech.speechInitialize()
speech.sayAllInitialize(speech.speak, speech.speakObject, speech.getTextInfoSpeech, speech.SpeakTextInfoState)
"""

#: Braille started, its handler left in handler.
BRAILLE_UP = """
import bdDetect
import braille
import braille.input
import brailleTables
import config
import hwIo
import inputCore
from linuxPlatform.ioThread import WaitableTimer

inputCore.initialize()
hwIo.initialize()
bdDetect.initialize()
brailleTables.initialize()
braille.input.initialize()
braille.initialize()
handler = braille.handler
"""

#: In core.main's order.
BRAILLE_DOWN = """
braille.input.terminate()
braille.terminate()
brailleTables.terminate()
bdDetect.terminate()
hwIo.terminate()
inputCore.terminate()
"""
