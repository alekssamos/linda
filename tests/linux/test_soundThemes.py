"""Sound themes, per-sound overrides, and user theme discovery.

LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_soundThemes.py
"""

import json
import struct
import textwrap
import wave
from pathlib import Path

import harness

WAVES = harness.SOURCE / "waves"
ONJ_WAVES = harness.SOURCE / "linuxPlatform" / "soundThemes" / "onj"


def _writeTestWav(path: Path, sampleValue: int, frames: int = 800, rate: int = 8000) -> Path:
	"""Write a small distinct mono 16-bit PCM WAV file for testing."""
	path.parent.mkdir(parents=True, exist_ok=True)
	with wave.open(str(path), "wb") as w:
		w.setnchannels(1)
		w.setsampwidth(2)
		w.setframerate(rate)
		w.writeframes(struct.pack(f"<{frames}h", *([sampleValue] * frames)))
	return path


def _captured(captureDir: Path) -> list[dict]:
	files = []
	for path in sorted(captureDir.iterdir()):
		with wave.open(str(path), "rb") as w:
			files.append(
				{
					"name": path.name,
					"channels": w.getnchannels(),
					"rate": w.getframerate(),
					"width": w.getsampwidth(),
					"frames": w.readframes(w.getnframes()),
				},
			)
	return files


def _readWavFrames(path: Path) -> bytes:
	with wave.open(str(path), "rb") as w:
		return w.readframes(w.getnframes())


def _runSoundChild(
	tmpPath: Path, code: str, *, captureDir: Path | None = None, configDir: Path | None = None
):
	cfgSetup = ""
	if configDir is not None:
		cfgSetup = f"""
		from NVDAState import WritePaths
		WritePaths.configDir = {str(configDir)!r}
		"""
	body = (
		textwrap.dedent(
			"""
			import os
			import sys
			import config
			"""
		)
		+ textwrap.dedent(cfgSetup)
		+ textwrap.dedent(
			"""
			config.initConfigPath()
			config.initialize()
			import NVDAHelper  # noqa: F401
			import globalVars
			import nvwave
			from linuxPlatform import soundThemes

			nvwave.initialize()
			"""
		)
		+ textwrap.dedent(code)
	)
	env = {
		"LINDA_AUDIO_SINK": None,
		"LINDA_AUDIO_CAPTURE_DIR": str(captureDir) if captureDir else "",
	}
	done = harness.runChild(tmpPath, "result = None\n" + body, env=env)
	done.assertClean()
	return done.value


def test_defaultThemeIsOnjWithLegacyFallback(tmp_path: Path):
	"""Onj is the default theme for the 5 sounds it ships, falling back to legacy for the other 11."""
	configDir = tmp_path / "config"
	configDir.mkdir()
	value = _runSoundChild(
		tmp_path,
		"""
		resolved = {
			event.id: soundThemes.resolveWaveFile(os.path.join(globalVars.appDir, "waves", event.fileName))
			for event in soundThemes.SOUND_EVENTS
		}
		backslashTextError = soundThemes.resolveWaveFile(r"waves\\textError.wav")
		external = soundThemes.resolveWaveFile("/tmp/third-party-addon-sound.wav")
		result = {
			"activeTheme": soundThemes.activeThemeId(),
			"eventCount": len(soundThemes.SOUND_EVENTS),
			"resolved": resolved,
			"backslashTextError": backslashTextError,
			"external": external,
		}
		""",
		configDir=configDir,
	)
	assert value["activeTheme"] == "onj"
	assert value["eventCount"] == 16
	onjIds = {"start", "exit", "error", "browseMode", "focusMode"}
	for soundId, path in value["resolved"].items():
		assert path is not None
		if soundId in onjIds:
			assert Path(path).parent == ONJ_WAVES, (soundId, path)
		else:
			assert Path(path).parent == WAVES, (soundId, path)
	assert Path(value["backslashTextError"]) == WAVES / "textError.wav"
	assert value["external"] == "/tmp/third-party-addon-sound.wav"


def test_themeSelectionOverridesCustomFileMuteAndUserThemePlayback(tmp_path: Path):
	"""Switching themes, per-sound theme/custom/off overrides, missing custom fallback, and user theme
	discovery (including theme.json and case-insensitive filenames) all reach the audio sink."""
	configDir = tmp_path / "config"
	userThemeDir = configDir / "soundThemes" / "myPack"
	userThemeDir.mkdir(parents=True)
	(userThemeDir / "theme.json").write_text(
		json.dumps({"name": "My Pack", "fallback": "onj"}),
		encoding="utf-8",
	)
	userBrowse = _writeTestWav(userThemeDir / "BrowseMode.wav", sampleValue=1200)
	customError = _writeTestWav(tmp_path / "customError.wav", sampleValue=-900)
	missingFile = tmp_path / "doesNotExist.wav"
	captureDir = tmp_path / "capture"
	captureDir.mkdir()

	value = _runSoundChild(
		tmp_path,
		f"""
		themes = [(t.id, t.name, t.builtIn) for t in soundThemes.availableThemes()]
		# 1. Default Onj plays Onj start.wav
		nvwave.playWaveFile(os.path.join(globalVars.appDir, "waves", "start.wav"), asynchronous=False)
		# 2. Switch to Legacy -> plays legacy start.wav
		config.conf["soundThemes"]["theme"] = "legacy"
		nvwave.playWaveFile(os.path.join(globalVars.appDir, "waves", "start.wav"), asynchronous=False)
		# 3. Switch to user theme myPack -> BrowseMode.wav (case-insensitive) plays custom user wav,
		#    focusMode.wav falls back to Onj, textError.wav falls back to Legacy.
		config.conf["soundThemes"]["theme"] = "myPack"
		nvwave.playWaveFile(os.path.join(globalVars.appDir, "waves", "browseMode.wav"), asynchronous=False)
		nvwave.playWaveFile(os.path.join(globalVars.appDir, "waves", "focusMode.wav"), asynchronous=False)
		nvwave.playWaveFile(r"waves\\textError.wav", asynchronous=False)
		# 4. Per-sound overrides: off (plays nothing), theme:legacy, custom file, missing custom fallback.
		config.conf["soundThemes"]["sounds"]["exit"] = "off"
		nvwave.playWaveFile(os.path.join(globalVars.appDir, "waves", "exit.wav"), asynchronous=False)
		config.conf["soundThemes"]["sounds"]["browseMode"] = "theme:legacy"
		nvwave.playWaveFile(os.path.join(globalVars.appDir, "waves", "browseMode.wav"), asynchronous=False)
		config.conf["soundThemes"]["sounds"]["error"] = "file:" + {str(customError)!r}
		nvwave.playWaveFile(os.path.join(globalVars.appDir, "waves", "error.wav"), asynchronous=False)
		config.conf["soundThemes"]["sounds"]["start"] = "file:" + {str(missingFile)!r}
		nvwave.playWaveFile(os.path.join(globalVars.appDir, "waves", "start.wav"), asynchronous=False)
		result = {{"themes": themes}}
		""",
		captureDir=captureDir,
		configDir=configDir,
	)

	assert value["themes"] == [
		["onj", "Onj", True],
		["legacy", "Legacy", True],
		["myPack", "My Pack", False],
	]
	files = _captured(captureDir)
	expectedSources = [
		ONJ_WAVES / "start.wav",
		WAVES / "start.wav",
		userBrowse,
		ONJ_WAVES / "focusMode.wav",
		WAVES / "textError.wav",
		# exit.wav was muted -> nothing captured here
		WAVES / "browseMode.wav",
		customError,
		# missing custom start.wav fell back to myPack -> fallback onj -> Onj start.wav
		ONJ_WAVES / "start.wav",
	]
	assert len(files) == len(expectedSources), [f["name"] for f in files]
	for got, expectedPath in zip(files, expectedSources):
		assert got["frames"] == _readWavFrames(expectedPath), expectedPath.name
