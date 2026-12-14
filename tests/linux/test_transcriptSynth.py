"""The test hooks that load the transcript synth, and synthesizer selection on Linux.

The selection tests bring speech up as core.main does, with the queue left alone, as nothing runs
NVDA's core loop here. Run under the rig:

	nix develop . -c tests/linux/rig python3 -m pytest tests/linux/test_transcriptSynth.py
"""

import textwrap
from pathlib import Path

import harness

HERE = Path(__file__).resolve().parent

#: Brings speech up as core.main does, with the transcript synth configured in place of auto.
SPEECH = """
import core
# core.main's first import after config; entering NVDA's import cycle anywhere else fails.
import NVDAHelper
from linuxPlatform import testHooks
testHooks.install()
import characterProcessing
import config
import languageHandler
import nvwave
import speech
import speechDictHandler
import synthDriverHandler

# As core.main does before speech; eSpeak chooses its first voice by the interface language.
languageHandler.setLanguage("en")
nvwave.initialize()
speechDictHandler.initialize()
characterProcessing.initialize()
config.conf["speech"]["synth"] = "transcript"
speech.initialize()
synth = synthDriverHandler.getSynth()
"""

END = """
synthDriverHandler.setSynth(None)
"""


def runSpeech(tmpPath: Path, code: str) -> harness.ChildResult:
	return harness.runChild(
		tmpPath,
		SPEECH + textwrap.dedent(code) + END,
		env={"LINDA_TEST_HOOKS_DIR": str(HERE), "LINDA_TRANSCRIPT_MODE": "immediate"},
	)


def test_testHooksDoNothingWhenUnset(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
		import os
		os.environ.pop("LINDA_TEST_HOOKS_DIR", None)
		import globalPlugins
		import synthDrivers
		before = (list(synthDrivers.__path__), list(globalPlugins.__path__))
		from linuxPlatform import testHooks
		added = testHooks.install()
		result = {"added": added, "unchanged": before == (synthDrivers.__path__, globalPlugins.__path__)}
		""",
		prepare="bootstrap",
	)
	done.assertClean()
	assert done.value == {"added": [], "unchanged": True}


def test_testHooksDoNothingInSecureMode(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
		import globalPlugins
		import globalVars
		import synthDrivers
		globalVars.appArgs.secure = True
		before = (list(synthDrivers.__path__), list(globalPlugins.__path__))
		from linuxPlatform import testHooks
		added = testHooks.install()
		result = {"added": added, "unchanged": before == (synthDrivers.__path__, globalPlugins.__path__)}
		""",
		prepare="bootstrap",
		env={"LINDA_TEST_HOOKS_DIR": str(HERE)},
	)
	done.assertClean()
	assert done.value == {"added": [], "unchanged": True}


def test_testHooksDoNothingOutsideACheckout(tmp_path: Path):
	installed = tmp_path / "installed" / "source"
	installed.mkdir(parents=True)
	done = harness.runChild(
		tmp_path,
		f"""
		import globalPlugins
		import synthDrivers
		before = (list(synthDrivers.__path__), list(globalPlugins.__path__))
		from linuxPlatform import testHooks
		fromCheckout = testHooks._isRunningFromCheckout()
		# Where an installed copy keeps source/, with no tests beside it.
		testHooks._sourceDir = {str(installed)!r}
		added = testHooks.install()
		result = {{
			"fromCheckout": fromCheckout,
			"added": added,
			"unchanged": before == (synthDrivers.__path__, globalPlugins.__path__),
		}}
		""",
		prepare="bootstrap",
		env={"LINDA_TEST_HOOKS_DIR": str(HERE)},
	)
	done.assertClean()
	assert done.value == {"fromCheckout": True, "added": [], "unchanged": True}


def test_setSynthLoadsTranscriptByName(tmp_path: Path):
	done = runSpeech(
		tmp_path,
		"""
		loaded = synthDriverHandler.setSynth("transcript")
		synth = synthDriverHandler.getSynth()
		synth.rate = 70
		result = {
			"loaded": loaded,
			"name": synth.name,
			"configured": config.conf["speech"]["synth"],
			"commands": sorted(c.__name__ for c in synth.supportedCommands),
			"notifications": len(synth.supportedNotifications),
			"settings": [s.id for s in synth.supportedSettings],
			"values": [synth.voice, synth.rate, synth.pitch, synth.volume],
			"listed": "transcript" in dict(synthDriverHandler.getSynthList()),
		}
		""",
	)
	done.assertClean()
	assert done.value == {
		"loaded": True,
		"name": "transcript",
		"configured": "transcript",
		"commands": [
			"BreakCommand",
			"CharacterModeCommand",
			"IndexCommand",
			"LangChangeCommand",
			"PhonemeCommand",
			"PitchCommand",
			"RateCommand",
			"VolumeCommand",
		],
		"notifications": 2,
		"settings": ["voice", "rate", "pitch", "volume"],
		"values": ["transcript", 70, 50, 50],
		"listed": True,
	}


def test_synthListOnLinuxHasNoWindowsDriver(tmp_path: Path):
	done = runSpeech(
		tmp_path,
		"""
		names = [name for name, _description in synthDriverHandler.getSynthList()]
		loaded = {}
		for name in names:
			loaded[name] = [synthDriverHandler.setSynth(name), synthDriverHandler.getSynth().name]
		result = {"names": names, "loaded": loaded, "priority": synthDriverHandler.defaultSynthPriorityList}
		""",
	)
	# Everything offered loads, with nothing logged at ERROR on the way.
	done.assertClean()
	assert done.value["names"] == ["espeak", "transcript", "silence"]
	assert done.value["loaded"] == {
		"espeak": [True, "espeak"],
		"transcript": [True, "transcript"],
		"silence": [True, "silence"],
	}
	assert done.value["priority"] == ["espeak", "silence"]


def test_aDriverNamedLikeAWindowsOneIsListedWhenNotNVDAs(tmp_path: Path):
	addon = tmp_path / "addon" / "synthDrivers"
	addon.mkdir(parents=True)
	(addon / "sapi5.py").write_text(
		"from synthDrivers.silence import SynthDriver as Silence\n\n\n"
		"class SynthDriver(Silence):\n\tname = 'sapi5'\n\tdescription = 'Not Windows'\n",
		encoding="utf-8",
	)
	done = runSpeech(
		tmp_path,
		f"""
		import synthDrivers
		# Where Addon.addToPackagePath puts an add-on's drivers.
		synthDrivers.__path__.insert(0, {str(addon)!r})
		names = [name for name, _description in synthDriverHandler.getSynthList()]
		result = {{"names": names, "loaded": synthDriverHandler.setSynth("sapi5")}}
		""",
	)
	done.assertClean()
	assert done.value["names"] == ["espeak", "sapi5", "transcript", "silence"]
	assert done.value["loaded"] is True


#: Starts speech with the configuration's synth left on auto, saves the configuration, and reports
#: which synth auto chose and what was configured and saved.
AUTO = """
import core
import NVDAHelper
import characterProcessing
import config
import languageHandler
import speech
import speechDictHandler
import synthDriverHandler

languageHandler.setLanguage("en")
speechDictHandler.initialize()
characterProcessing.initialize()
configuredBefore = config.conf["speech"]["synth"]
speech.initialize()
synth = synthDriverHandler.getSynth().name
config.conf.save()
import os

import globalVars
from configobj import ConfigObj

saved = ConfigObj(os.path.join(globalVars.appArgs.configPath, "nvda.ini"), encoding="UTF-8")
result = {
	"configuredBefore": configuredBefore,
	"synth": synth,
	"configuredAfter": config.conf["speech"]["synth"],
	"savedSections": sorted(saved),
	"savedSynth": saved.get("speech", {}).get("synth"),
}
synthDriverHandler.setSynth(None)
"""


def test_autoChoosesEspeakAndSavesIt(tmp_path: Path):
	done = harness.runChild(tmp_path, AUTO)
	done.assertClean()
	# As upstream does with its first choice: a synth that auto loads, other than as a fallback,
	# becomes the configured one.
	assert done.value["configuredBefore"] == "auto"
	assert done.value["synth"] == "espeak"
	assert done.value["configuredAfter"] == "espeak"
	assert done.value["savedSynth"] == "espeak"


def test_autoFallsBackToSilenceWithoutEspeakAndStaysAuto(tmp_path: Path):
	done = harness.runChild(tmp_path, AUTO, env={"LINDA_ESPEAK_LIB": ""})
	# Silence as a fallback is not saved, so eSpeak takes over by itself once its library is there.
	assert done.value["configuredBefore"] == "auto"
	assert done.value["synth"] == "silence"
	assert done.value["configuredAfter"] == "auto"
	assert "schemaVersion" in done.value["savedSections"]
	assert done.value["savedSynth"] is None
	# The one error says why there is no voice, and no library was loaded on the way.
	done.assertClean(ignoring={"logErrors"})
	assert done.logErrors == ["ERROR: setSynth failed for espeak"]
