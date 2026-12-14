"""Which speech an echo of typing may cut: only echoes before it, however late it comes and whatever was
given to speak around it. Run under the rig:

	nix develop . -c tests/linux/rig python3 -m pytest tests/linux/test_typedEchoOrder.py

Speech is stood in for as NVDA's own extension points see it: what is given to speak notifies
pre_speech, as speech.speak does, and a cancel notifies speechCanceled, as speech.cancelSpeech does.
"""

from pathlib import Path

import harness

#: Enters NVDA's import cycle where core.main does, as test_inputAtRest does.
PRELUDE = """
import NVDAHelper  # noqa: F401
import languageHandler

languageHandler.setLanguage("en")
import speech  # noqa: E402
"""
#: Each step: "cancel", a key's interrupt or anything else that cancels speech; "say", a command's
#: speech, a message, a live region's or a notification, at whatever priority; "now", a message at a
#: higher priority; "echo", the echo of a typed character; "word", a character's echo that ends a word,
#: which says the word and the character; "deletion", what a deletion removed; "silent", an echo that
#: says nothing. The result is, for each case, for each echo, whether it cut speech first. Each case
#: starts as NVDA does, nothing given to speak since the last cancel but what came before any.
ORDER_CHILD = (
	PRELUDE
	+ r"""
from linuxPlatform.atspi import typedChars
from speech.extensions import pre_speech, speechCanceled
from speech.priorities import Spri
import types

import speech.sayAll

cuts = []
sayAll = [False]


def cancel():
	cuts.append(True)
	speechCanceled.notify()


speech.cancelSpeech = cancel
speech.sayAll.SayAllHandler = types.SimpleNamespace(isRunning=lambda: sayAll[0])


def say(*texts, priority=Spri.NORMAL):
	for text in texts:
		pre_speech.notify(speechSequence=[text], symbolLevel=None, priority=priority)


result = {}
for name, steps, interrupt, sayAll[0] in CASES:
	typedChars._echoSinceCancel, typedChars._otherSinceCancel = False, True
	result[name] = []
	for step in steps:
		if step == "cancel":
			speechCanceled.notify()
		elif step == "say":
			say("Fixture window")
		elif step == "now":
			say("Alert", priority=Spri.NOW)
		else:
			before = len(cuts)
			speak = {
				"echo": lambda: say("q"),
				"word": lambda: say("quick", "space"),
				"deletion": lambda: say("q"),
				"silent": lambda: None,
			}[step]
			typedChars._echo(step == "deletion" or interrupt, speak)
			result[name].append(len(cuts) > before)
"""
)

#: (name, steps, the interrupt for characters, say all running, whether each echo cuts speech first).
CASES = (
	# The fault the review found: the command's speech came before the late echoes.
	("commandBefore", ["cancel", "say", "echo", "echo"], True, False, [False, False]),
	# Between them, and after them, the command is not cut either; after it, the next echo neither.
	("commandBetween", ["cancel", "echo", "say", "echo"], True, False, [False, False]),
	("commandAfter", ["cancel", "echo", "echo", "say", "echo"], True, False, [False, True, False]),
	# A message at a higher priority, or a live region's, in a burst of typing.
	("messageNow", ["cancel", "echo", "now", "echo", "echo"], True, False, [False, False, False]),
	# Only echoes since the last cancel: each cuts the one before, the word's included.
	("echoesOnly", ["cancel", "echo", "echo", "word", "echo"], True, False, [False, True, True, True]),
	# A key's interrupt after the command: what comes after it is only echoes again.
	("interruptAfterCommand", ["say", "cancel", "echo", "echo"], True, False, [False, True]),
	# What a deletion removed cuts the echo before it, and is cut by the next.
	("deletionAmongEchoes", ["cancel", "echo", "deletion", "echo"], True, False, [False, True, True]),
	("deletionAfterCommand", ["cancel", "say", "deletion"], True, False, [False]),
	# An echo that said nothing, as a letter with only words echoed, is no reason to cut later.
	("silentEcho", ["cancel", "silent", "echo"], True, False, [False, False]),
	# Without the interrupt for characters only a deletion cuts.
	("noInterrupt", ["cancel", "echo", "echo", "deletion"], False, False, [False, False, True]),
	# Say all begun, with nothing yet given to speak, after echoes only.
	("sayAll", ["cancel", "echo", "echo"], True, True, [False, False]),
)


def test_anEchoCutsOnlyEchoesBeforeIt(tmp_path: Path):
	cases = [case[:4] for case in CASES]
	done = harness.runChild(tmp_path, f"CASES = {cases!r}\n" + ORDER_CHILD, timeout=60)
	assert done.error is None, f"{done.error}\n{done.stderr[-4000:]}"
	wrong = {
		name: {"cut": done.value[name], "expected": expected}
		for name, _steps, _interrupt, _sayAll, expected in CASES
		if done.value[name] != expected
	}
	assert not wrong, f"cases whose echoes cut speech other than expected: {wrong}"


RAISING_CHILD = (
	PRELUDE
	+ r"""
from linuxPlatform.atspi import typedChars


def broken():
	raise RuntimeError("the echo failed")


try:
	typedChars._echo(True, broken)
except RuntimeError:
	pass
result = {"echoing": typedChars._echoing}
"""
)


def test_anEchoThatRaisesIsOver(tmp_path: Path):
	done = harness.runChild(tmp_path, RAISING_CHILD, timeout=60)
	assert done.error is None, f"{done.error}\n{done.stderr[-4000:]}"
	assert done.value == {"echoing": False}
