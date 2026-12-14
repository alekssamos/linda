"""Paths, saved configuration, language, the command line and the operating system's answers on Linux.

nix develop . -c tests/linux/rig python -m pytest tests/linux/test_osServices.py
"""

import logging
import os
import stat
import subprocess
import textwrap
from pathlib import Path

import harness

#: The steps of core.main that the tests take one at a time, on top of what nvda.pyw establishes
#: before it, which runChild's appDir level sets up.
PRELUDE = """
import os

import globalVars


def startConfig():
	# core.main's own steps, from finding the configuration directory to loading it.
	import config
	from NVDAState import WritePaths

	if not WritePaths.configDir:
		WritePaths.configDir = config.getUserDefaultConfigPath()
	config.initConfigPath()
	config.initialize()
	return config


def startCore():
	# NVDA's modules import each other in one big cycle, which resolves only when entered where
	# core.main enters it.
	config = startConfig()
	import NVDAHelper  # noqa: F401

	return config
"""

#: The rig's environment holds LANG=C.UTF-8 and no other locale variable. A test that gives a child
#: its own locale clears all of them first, so that only the variables it names decide.
NO_LOCALE = {name: "" for name in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LC_MEASUREMENT", "LC_TIME", "LANG")}


def run(tmpPath: Path, body: str, env: dict[str, str] | None = None) -> harness.ChildResult:
	"""Run body after PRELUDE, keeping every record logged at WARNING or above in logRecords."""
	return harness.runChild(
		tmpPath,
		PRELUDE + textwrap.dedent(body),
		prepare="appDir",
		env=env,
		recordLevel=logging.WARNING,
	)


def xdgEnv(tmpPath: Path) -> dict[str, str]:
	return {"XDG_CONFIG_HOME": str(tmpPath / "xdgConfig"), "XDG_CONFIG_DIRS": str(tmpPath / "xdgSystem")}


def test_firstRunCreatesConfigurationUnderXdgConfigHome(tmp_path):
	done = run(
		tmp_path,
		"""
		config = startConfig()
		from NVDAState import WritePaths

		with open(WritePaths.nvdaConfigFile, encoding="utf-8") as f:
			nvdaIni = f.read()
		result = {
			"configDir": WritePaths.configDir,
			"entries": sorted(os.listdir(WritePaths.configDir)),
			"nvdaIni": nvdaIni,
			"baseConfigError": config.conf.baseConfigError,
		}
		""",
		env=xdgEnv(tmp_path),
	)
	done.assertClean()
	assert done.value["configDir"] == str(tmp_path / "xdgConfig" / "linda")
	assert done.value["entries"] == ["addons", "nvda.ini", "profiles", "speechDicts"]
	assert done.value["nvdaIni"].startswith("schemaVersion = 25")
	assert done.value["baseConfigError"] is False


def test_defaultConfigurationIgnoresARelativeXdgConfigHome(tmp_path):
	done = run(
		tmp_path,
		"""
		import config

		result = config.getUserDefaultConfigPath()
		""",
		# The specification makes a relative path invalid, so ~/.config is used instead.
		env={"XDG_CONFIG_HOME": "relative/config"},
	)
	done.assertClean()
	assert done.value == os.path.join(os.path.expanduser("~"), ".config", "linda")
	assert not done.value.startswith(str(harness.SOURCE))


def test_formerNamesDirectoriesAreAdoptedOnlyWhereTheCurrentOnesAreMissing(tmp_path):
	configHome = tmp_path / "xdgConfig"
	stateHome = tmp_path / "xdgState"
	(configHome / "basedreader").mkdir(parents=True)
	(configHome / "basedreader" / "nvda.ini").write_text("schemaVersion = 25\n", encoding="utf-8")
	(stateHome / "basedreader").mkdir(parents=True)
	(stateHome / "linda").mkdir()
	done = run(
		tmp_path,
		"""
		from linuxPlatform import xdg

		before = xdg.readableUserConfigDir()
		failures = xdg.adoptFormerDirectories()
		result = {"before": before, "after": xdg.readableUserConfigDir(), "failures": failures}
		""",
		env={"XDG_CONFIG_HOME": str(configHome), "XDG_STATE_HOME": str(stateHome)},
	)
	done.assertClean()
	assert done.value == {
		"before": str(configHome / "basedreader"),
		"after": str(configHome / "linda"),
		"failures": [],
	}
	assert sorted(os.listdir(configHome)) == ["basedreader", "linda"]
	# What a copy from before the rename reads and writes is the same directory.
	assert os.readlink(configHome / "basedreader") == "linda"
	assert (configHome / "linda" / "nvda.ini").read_text(encoding="utf-8") == "schemaVersion = 25\n"
	# Something already started under the current name there, so the former directory stays as it is.
	assert sorted(os.listdir(stateHome)) == ["basedreader", "linda"]


def test_changedSettingSurvivesSaveAndReload(tmp_path):
	env = xdgEnv(tmp_path)
	saved = run(
		tmp_path,
		"""
		config = startConfig()
		config.conf["keyboard"]["speakTypedWords"] = 2
		config.conf["speech"]["symbolLevel"] = 300
		config.conf.save()
		from NVDAState import WritePaths

		result = sorted(os.listdir(WritePaths.configDir))
		""",
		env=env,
	)
	saved.assertClean()
	assert not [name for name in saved.value if name.endswith(".tmp")], saved.value
	reloaded = run(
		tmp_path,
		"""
		config = startConfig()
		result = {
			"speakTypedWords": config.conf["keyboard"]["speakTypedWords"],
			"symbolLevel": config.conf["speech"]["symbolLevel"],
			"baseConfigError": config.conf.baseConfigError,
		}
		""",
		env=env,
	)
	reloaded.assertClean()
	assert reloaded.value == {"speakTypedWords": 2, "symbolLevel": 300, "baseConfigError": False}


def test_faultTolerantFileReplacesWholeOrNotAtAll(tmp_path):
	target = tmp_path / "nvda.ini"
	target.write_text("original\n", encoding="utf-8")
	done = run(
		tmp_path,
		f"""
		import stat
		from fileUtils import FaultTolerantFile

		target = {str(target)!r}
		synced = []
		realFsync = os.fsync


		def fsync(fd):
			fd = fd if isinstance(fd, int) else fd.fileno()
			synced.append("directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
			realFsync(fd)


		os.fsync = fsync
		try:
			with FaultTolerantFile(target) as f:
				f.write(b"half a fil")
				raise RuntimeError("interrupted by the test")
		except RuntimeError:
			pass
		with open(target, encoding="utf-8") as f:
			afterFailure = f.read()
		synced.clear()
		with FaultTolerantFile(target) as f:
			f.write(b"replacement\\n")
		with open(target, encoding="utf-8") as f:
			afterSuccess = f.read()
		result = {{"afterFailure": afterFailure, "afterSuccess": afterSuccess, "synced": synced}}
		""",
	)
	done.assertClean()
	assert done.value["afterFailure"] == "original\n"
	assert done.value["afterSuccess"] == "replacement\n"
	# The new content is on disk before it takes the old file's name, and the name is on disk after.
	assert done.value["synced"] == ["file", "directory"]
	assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_savingThroughALinkKeepsTheLink(tmp_path):
	configDir = tmp_path / "config"
	dotfiles = tmp_path / "dotfiles"
	readOnly = tmp_path / "readOnly"
	for directory in (configDir, dotfiles, readOnly):
		directory.mkdir()
	(dotfiles / "nvda.ini").write_text("original\n", encoding="utf-8")
	(configDir / "nvda.ini").symlink_to(dotfiles / "nvda.ini")
	(readOnly / "profile.ini").write_text("original\n", encoding="utf-8")
	(configDir / "profile.ini").symlink_to(readOnly / "profile.ini")
	readOnly.chmod(0o555)
	try:
		done = run(
			tmp_path,
			f"""
			from fileUtils import FaultTolerantFile

			with FaultTolerantFile({str(configDir / "nvda.ini")!r}) as f:
				f.write(b"replacement\\n")
			try:
				with FaultTolerantFile({str(configDir / "profile.ini")!r}) as f:
					f.write(b"replacement\\n")
				intoReadOnly = "saved"
			except PermissionError:
				intoReadOnly = "PermissionError"
			result = {{"intoReadOnly": intoReadOnly, "left": sorted(os.listdir({str(configDir)!r}))}}
			""",
		)
	finally:
		readOnly.chmod(0o755)
	done.assertClean()
	assert (configDir / "nvda.ini").is_symlink()
	assert (dotfiles / "nvda.ini").read_text(encoding="utf-8") == "replacement\n"
	# A link into a directory NVDA may not write fails as a read-only file does, and leaves no debris.
	assert done.value == {"intoReadOnly": "PermissionError", "left": ["nvda.ini", "profile.ini"]}
	assert (configDir / "profile.ini").is_symlink()
	assert (readOnly / "profile.ini").read_text(encoding="utf-8") == "original\n"


def test_saveSurvivesAFileSystemThatCannotSyncDirectories(tmp_path):
	target = tmp_path / "nvda.ini"
	target.write_text("original\n", encoding="utf-8")
	done = run(
		tmp_path,
		f"""
		import errno
		import stat
		from fileUtils import FaultTolerantFile

		realFsync = os.fsync


		def fsync(fd):
			fd = fd if isinstance(fd, int) else fd.fileno()
			if stat.S_ISDIR(os.fstat(fd).st_mode):
				raise OSError(errno.EINVAL, "Invalid argument")
			realFsync(fd)


		os.fsync = fsync
		with FaultTolerantFile({str(target)!r}) as f:
			f.write(b"replacement\\n")
		""",
	)
	done.assertClean()
	assert target.read_text(encoding="utf-8") == "replacement\n"


def test_messagesNameLindaInEveryLanguage(tmp_path):
	done = run(
		tmp_path,
		"""
		import languageHandler
		from linuxPlatform import branding

		PROFILE = "Can't change the active profile while an NVDA dialog is open"
		languageHandler.setLanguage("en")
		english = {
			"plain": _("Exit NVDA"),
			"words": _("NVDA+n opens the NVDA menu with NVDA's settings, not nvda.ini or NVDAObjects"),
			"articles": _(PROFILE + ". An NVDA key"),
			"aboutNVAccess": _("NVDA is developed by NV Access"),
			"aboutItsSite": _("NVDA is at https://www.nvaccess.org/"),
			"plural": ngettext("an NVDA copy", "{n} NVDA copies", 1),
			"context": pgettext("keyLabel", "NVDA"),
			"pluralContext": npgettext("context", "an NVDA copy", "{n} NVDA copies", 2),
			"untouched": branding.upstreamGettext("Copyright (C) {years} NVDA Contributors"),
		}
		languageHandler.setLanguage("pl")
		polish = {
			"exit": _("Exit NVDA"),
			"profile": _(PROFILE),
			"untouched": branding.upstreamGettext("Copyright (C) {years} NVDA Contributors"),
		}
		import versionInfo

		result = {
			"english": english,
			"polish": polish,
			"installed": type(languageHandler.installedTranslation()).__name__,
			"name": versionInfo.name,
			"longName": versionInfo.longName,
			"copyright": versionInfo.copyright,
			"about": versionInfo.aboutMessage,
		}
		""",
	)
	done.assertClean()
	assert done.value["english"] == {
		"plain": "Exit Linda",
		"words": "Linda+n opens the Linda menu with Linda's settings, not nvda.ini or NVDAObjects",
		"articles": "Can't change the active profile while a Linda dialog is open. A Linda key",
		"aboutNVAccess": "NVDA is developed by NV Access",
		"aboutItsSite": "NVDA is at https://www.nvaccess.org/",
		"plural": "a Linda copy",
		"context": "Linda",
		"pluralContext": "{n} Linda copies",
		"untouched": "Copyright (C) {years} NVDA Contributors",
	}
	assert done.value["polish"] == {
		"exit": "Zakończ Linda",
		"profile": "Nie można zmienić aktualnie używanego profilu konfiguracyjnego, gdy jest otwarte okno "
		"dialogowe Linda",
		"untouched": "Copyright (C) {years} Współautorzy NVDA",
	}
	assert done.value["installed"] == "RenamingTranslations"
	assert done.value["name"] == "Linda"
	assert done.value["longName"] == "Linda Is Non-visual Desktop Access"
	assert done.value["copyright"].startswith("Copyright (C) 2006-")
	assert done.value["copyright"].endswith(" Współautorzy NVDA")
	about = done.value["about"]
	assert about.startswith("Linda Is Non-visual Desktop Access (Linda)\nVersion: ")
	assert "based on NVDA " in about
	assert "not affiliated with or endorsed by NV Access" in about
	assert "GNU General Public License (Version 2 or later)" in about
	assert done.value["copyright"] in about
	assert "developed by NV Access" not in about


def test_interfaceLanguageFollowsPosixPrecedence(tmp_path):
	# Each case: the environment, what getWindowsLanguage reports, and the interface language that
	# setLanguage("Windows") then settles on.
	cases = [
		# A language is reported with its region, as Windows reports it, and its catalogue is found.
		({"LANG": "de_AT.UTF-8"}, "de_AT", "de_AT"),
		({"LANG": "pt_BR.UTF-8"}, "pt_BR", "pt_BR"),
		({"LANG": "en_GB.UTF-8"}, "en_GB", "en"),
		({"LANG": "sr_RS.UTF-8@latin"}, "sr_RS", "sr_RS"),
		({"LANG": "pl"}, "pl", "pl"),
		({"LANG": "en_GB.UTF-8", "LC_MESSAGES": "pl_PL.UTF-8"}, "pl_PL", "pl_PL"),
		({"LANG": "de_DE.UTF-8", "LC_ALL": "fr_FR.UTF-8", "LC_MESSAGES": "pl_PL.UTF-8"}, "fr_FR", "fr_FR"),
		({"LANG": "pl_PL.UTF-8", "LC_MESSAGES": "C"}, "en", "en"),
		# LANGUAGE is a list; an entry with no catalogue gives way to the next.
		({"LANG": "en_GB.UTF-8", "LANGUAGE": "eo:pt_BR:pl"}, "pt_BR", "pt_BR"),
		# A language listed alone finds a catalogue NVDA has only for a region: the language's usual
		# region where glibc's aliases name one, or the first by name.
		({"LANG": "en_US.UTF-8", "LANGUAGE": "nb"}, "nb_NO", "nb_NO"),
		({"LANG": "en_US.UTF-8", "LANGUAGE": "pt:pl"}, "pt_PT", "pt_PT"),
		({"LANG": "en_US.UTF-8", "LANGUAGE": "zh:pl"}, "zh_CN", "zh_CN"),
		({"LANG": "polish"}, "pl_PL", "pl_PL"),
		# glibc ignores LANGUAGE under the C locale, and so does NVDA.
		({"LANG": "C.UTF-8", "LANGUAGE": "pl"}, "en", "en"),
		({"LANG": "pl_PL.UTF-8", "LC_ALL": "C", "LANGUAGE": "de"}, "en", "en"),
		({}, "en", "en"),
		# A language NVDA has no translation for is still the user's language, as on Windows, and only the
		# interface falls back: to English, or to the language's usual region where gettext's own aliases
		# find one, as they do on Windows.
		({"LANG": "zh_SG.UTF-8"}, "zh_SG", "zh"),
		({"LANG": "xx_YY.UTF-8"}, "xx_YY", "en"),
	]
	done = run(
		tmp_path,
		f"""
		import languageHandler

		result = []
		for env, _reported, _interface in {cases!r}:
			for name in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
				os.environ.pop(name, None)
			os.environ.update(env)
			reported = languageHandler.getWindowsLanguage()
			languageHandler.setLanguage("Windows")
			result.append([env, reported, languageHandler.getLanguage()])
		""",
	)
	done.assertClean()
	assert done.value == [[env, reported, interface] for env, reported, interface in cases]


def test_localeFallsBackToCUtf8(tmp_path):
	done = run(
		tmp_path,
		"""
		import locale
		import languageHandler

		results = {}
		for language in ("sq", "en", "pl", "pt_BR", "tlh", "pl_XX"):
			languageHandler.setLocale(language)
			results[language] = locale.setlocale(locale.LC_ALL)
		result = results
		""",
		env={**NO_LOCALE, "LANG": "en_GB.UTF-8"},
	)
	done.assertClean()
	# The dev shell's locale archive holds every locale glibc has, so each that exists is found.
	assert done.value == {
		# The user's own locale is used for their own language.
		"en": "en_GB.UTF-8",
		# A language alone gets its usual region.
		"sq": "sq_AL.UTF-8",
		"pl": "pl_PL.UTF-8",
		"pt_BR": "pt_BR.UTF-8",
		# glibc has no Klingon, and no Polish for a region that does not exist.
		"tlh": "C.UTF-8",
		"pl_XX": "C.UTF-8",
	}


def test_everyListedLanguageIsDescribed(tmp_path):
	done = run(
		tmp_path,
		"""
		import languageHandler

		languageHandler.setLanguage("en")
		result = {
			"languages": languageHandler.getAvailableLanguages(presentational=True),
			"polish": languageHandler.getLanguageDescription("pl"),
			"northernKurdish": languageHandler.getLanguageDescription("kmr"),
			"unknown": languageHandler.getLanguageDescription("xx"),
			"lcidName": languageHandler.windowsLCIDToLocaleName(0x0415),
			"centralKurdish": languageHandler.windowsLCIDToLocaleName(0x0492),
			"lcid": languageHandler.localeNameToWindowsLCID("pl_PL"),
		}
		""",
		env={**NO_LOCALE, "LANG": "en_GB.UTF-8"},
	)
	done.assertClean()
	languages = dict(done.value["languages"])
	assert len(languages) > 50, languages
	assert languages.pop("Windows") == "User default"
	undescribed = [code for code, label in languages.items() if label == code]
	assert not undescribed
	assert languages["pl"] == "Polish, pl"
	assert languages["pt_BR"] == "Portuguese (Brazil), pt_BR"
	assert done.value["polish"] == "Polish"
	# NVDA's translators' own name wins over ICU's plain "Kurdish".
	assert done.value["northernKurdish"] == "Northern Kurdish"
	assert done.value["unknown"] is None
	assert done.value["lcidName"] == "pl_PL"
	assert done.value["centralKurdish"] == "ckb"
	assert done.value["lcid"] == 0


def test_loginScreenIsTheSecureDesktop(tmp_path):
	done = run(
		tmp_path,
		"""
		startCore()
		from utils.security import isRunningOnSecureDesktop
		from winAPI.sessionTracking import isLockScreenModeActive

		result = [isRunningOnSecureDesktop(), isLockScreenModeActive()]
		""",
		env={**xdgEnv(tmp_path), "XDG_SESSION_CLASS": "greeter"},
	)
	done.assertClean()
	assert done.value == [True, False]


def test_execAndPumpWaitsForItsWork(tmp_path):
	done = run(
		tmp_path,
		"""
		import threading
		import time
		import systemUtils

		finished = threading.Event()


		def work(a, b=0):
			time.sleep(0.3)
			finished.set()
			return a + b


		pump = systemUtils.ExecAndPump(work, 40, b=2)
		finishedOnReturn = finished.is_set()


		def fail():
			time.sleep(0.1)
			raise ValueError("the work failed")


		try:
			systemUtils.ExecAndPump(fail)
			raised = None
		except ValueError as e:
			raised = str(e)
		result = {"funcRes": pump.funcRes, "finishedOnReturn": finishedOnReturn, "raised": raised}
		""",
	)
	done.assertClean()
	assert done.value == {"funcRes": 42, "finishedOnReturn": True, "raised": "the work failed"}


def test_configurationDirectoryOpensInTheDesktopsFileManager(tmp_path):
	# A stand-in for xdg-open that only records what it was asked to open.
	fakeBin = tmp_path / "bin"
	fakeBin.mkdir()
	opened = tmp_path / "opened"
	xdgOpen = fakeBin / "xdg-open"
	xdgOpen.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >> {opened}\n', encoding="utf-8")
	xdgOpen.chmod(0o755)
	configDir = tmp_path / "config"
	done = run(
		tmp_path,
		f"""
		import time
		import systemUtils
		from NVDAState import WritePaths

		WritePaths.configDir = {str(configDir)!r}
		systemUtils.openUserConfigurationDirectory()
		systemUtils.openDefaultConfigurationDirectory()
		deadline = time.monotonic() + 10
		lines = []
		while time.monotonic() < deadline and len(lines) < 2:
			time.sleep(0.05)
			if os.path.exists({str(opened)!r}):
				with open({str(opened)!r}, encoding="utf-8") as f:
					lines = f.read().splitlines()
		result = lines
		""",
		env={**xdgEnv(tmp_path), "PATH": f"{fakeBin}:{os.environ['PATH']}"},
	)
	done.assertClean()
	# Neither call waits for xdg-open, so the two may record in either order.
	assert sorted(done.value) == sorted([str(configDir), str(tmp_path / "xdgConfig" / "linda")])
	# Opening the default directory creates it first, as upstream does.
	assert (tmp_path / "xdgConfig" / "linda" / "profiles").is_dir()


def test_measurementSystemFollowsTheMeasurementLocale(tmp_path):
	# Each case: the environment, and whether NVDA reports measurements in imperial units.
	cases = [
		({"LANG": "en_US.UTF-8"}, True),
		({"LANG": "en_GB.UTF-8"}, False),
		({"LANG": "en_GB.UTF-8", "LC_MEASUREMENT": "en_US.UTF-8"}, True),
		({"LANG": "en_US.UTF-8", "LC_MEASUREMENT": "pl_PL.UTF-8"}, False),
		({"LC_ALL": "en_US.UTF-8", "LC_MEASUREMENT": "en_GB.UTF-8"}, True),
		# A locale glibc does not have measures as the C locale does, in metric.
		({"LANG": "tlh_XX.UTF-8"}, False),
		({}, False),
	]
	done = run(
		tmp_path,
		f"""
		import languageHandler

		# NVDA sets the process's locale to its interface language; the user's units must not follow it.
		languageHandler.setLocale("pl")
		result = []
		for env, _imperial in {cases!r}:
			for name in ("LC_ALL", "LC_MEASUREMENT", "LANG"):
				os.environ.pop(name, None)
			os.environ.update(env)
			result.append([env, languageHandler.useImperialMeasurements()])
		""",
		env=NO_LOCALE,
	)
	done.assertClean()
	assert done.value == [[env, imperial] for env, imperial in cases]


#: Asks winKernel for a time without seconds, the same with them, and a long date, for a fixed
#: moment, under each environment in the name cases, after NVDA has set the process's locale to Polish.
TIME_AND_DATE = """
import datetime
import time

import languageHandler
import winKernel

# NVDA sets the process's locale to its interface language; the user's clock must not follow it.
languageHandler.setLocale("pl")
when = datetime.datetime(2026, 11, 17, 17, 3, 9)
result = {"cases": []}
for env in cases:
	for name in ("LC_ALL", "LC_TIME", "LANG"):
		os.environ.pop(name, None)
	os.environ.update(env)
	result["cases"].append(
		[
			winKernel.GetTimeFormatEx(winKernel.LOCALE_NAME_USER_DEFAULT, winKernel.TIME_NOSECONDS, when, None),
			winKernel.GetTimeFormatEx(winKernel.LOCALE_NAME_USER_DEFAULT, None, when, None),
			winKernel.GetDateFormatEx(winKernel.LOCALE_NAME_USER_DEFAULT, winKernel.DATE_LONGDATE, when, None),
		],
	)
"""


def test_timeAndDateFollowTheTimeLocale(tmp_path):
	# Each case: the environment, then the time without seconds, the time with them and the long date.
	cases = [
		({"LANG": "en_GB.UTF-8"}, ["17:03", "17:03:09", "Tuesday, 17 November 2026"]),
		({"LANG": "en_US.UTF-8"}, ["5:03 PM", "5:03:09 PM", "Tuesday, November 17, 2026"]),
		({"LANG": "pl_PL.UTF-8"}, ["17:03", "17:03:09", "wtorek, 17 listopada 2026"]),
		(
			{"LANG": "en_US.UTF-8", "LC_TIME": "pl_PL.UTF-8"},
			["17:03", "17:03:09", "wtorek, 17 listopada 2026"],
		),
		(
			{"LC_ALL": "en_GB.UTF-8", "LC_TIME": "en_US.UTF-8"},
			["17:03", "17:03:09", "Tuesday, 17 November 2026"],
		),
		# The C locale names no language, and ICU writes for it as for American English.
		({}, ["5:03 PM", "5:03:09 PM", "Tuesday, November 17, 2026"]),
	]
	done = run(
		tmp_path,
		f"cases = {[env for env, _written in cases]!r}"
		+ TIME_AND_DATE
		+ """
os.environ["LANG"] = "en_GB.UTF-8"


def now():
	return time.strftime("%H:%M")


# The time on the clock when none is given: the minute may turn between the two readings.
before = now()
result["now"] = winKernel.GetTimeFormatEx(None, winKernel.TIME_NOSECONDS, None, None) in (before, now())
result["shortDate"] = winKernel.GetDateFormatEx(None, 0, when, None)
result["named"] = winKernel.GetDateFormatEx("pl-PL", winKernel.DATE_LONGDATE, when, None)
try:
	winKernel.GetDateFormatEx(None, 0, when, "yyyy")
except NotImplementedError as e:
	result["picture"] = type(e).__name__
""",
		env=NO_LOCALE,
	)
	done.assertClean(ignoring={"noLinuxImplementation"})
	value = done.value
	assert value["cases"] == [written for _env, written in cases]
	assert value["now"] is True
	assert value["shortDate"] == "17/11/2026"
	assert value["named"] == "wtorek, 17 listopada 2026"
	# Windows' format pictures are read by nothing that runs on Linux.
	assert value["picture"] == "NoLinuxImplementation"
	assert done.noLinuxImplementation == ["winKernel.GetDateFormatEx with a format picture"]


def test_addonStoreOpensLinksWithTheDefaultApplication(tmp_path):
	fakeBin = tmp_path / "bin"
	fakeBin.mkdir()
	opened = tmp_path / "opened"
	xdgOpen = fakeBin / "xdg-open"
	xdgOpen.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >> {opened}\n', encoding="utf-8")
	xdgOpen.chmod(0o755)
	done = run(
		tmp_path,
		f"""
		import pathlib
		import time

		startCore()
		from gui.addonStoreGui.viewModels import store


		def openedSoFar(count):
			deadline = time.monotonic() + 30
			lines = []
			while time.monotonic() < deadline and len(lines) < count:
				time.sleep(0.05)
				if os.path.exists({str(opened)!r}):
					with open({str(opened)!r}, encoding="utf-8") as f:
						lines = f.read().splitlines()
			return lines


		store.startfile("https://example.org/addon")
		openedSoFar(1)
		store.startfile(pathlib.Path("/somewhere/readme.txt"))
		try:
			store.startfile("/somewhere/readme.txt", "print")
			printed = "returned"
		except NotImplementedError as e:
			printed = str(e)
		result = {{"opened": openedSoFar(2), "printed": printed}}
		""",
		env={**xdgEnv(tmp_path), "PATH": f"{fakeBin}:{os.environ['PATH']}"},
	)
	done.assertClean(ignoring={"noLinuxImplementation"})
	assert done.value == {
		"opened": ["https://example.org/addon", "/somewhere/readme.txt"],
		"printed": "startfile(operation='print') has no Linux implementation",
	}
	assert done.noLinuxImplementation == ["startfile(operation='print')"]


def test_xdgDirectoriesFollowTheSpecification(tmp_path):
	done = run(
		tmp_path,
		"""
		from linuxPlatform import xdg

		result = {}
		os.environ["XDG_CONFIG_DIRS"] = "relative/xdg:/etc/one::/etc/two"
		result["configDirs"] = xdg.configDirs()
		os.environ["XDG_CONFIG_DIRS"] = "relative/xdg"
		result["onlyRelative"] = xdg.configDirs()
		os.environ["XDG_STATE_HOME"] = "relative/state"
		result["stateHome"] = xdg.stateHome()
		result["userStateDir"] = xdg.userStateDir()
		""",
	)
	done.assertClean()
	home = os.path.expanduser("~")
	assert done.value == {
		# The specification says relative entries are invalid and must be ignored.
		"configDirs": ["/etc/one", "/etc/two"],
		"onlyRelative": ["/etc/xdg"],
		"stateHome": os.path.join(home, ".local", "state"),
		"userStateDir": os.path.join(home, ".local", "state", "linda"),
	}


def test_cachesLiveInTheXdgCacheDirectoryUnlessTheConfigurationWasChosen(tmp_path):
	chosen = tmp_path / "chosen"
	done = run(
		tmp_path,
		f"""
		import config
		from NVDAState import WritePaths


		def paths():
			return [
				WritePaths.addonStoreDir,
				WritePaths.addonStoreDownloadDir,
				WritePaths.addonsDir,
				WritePaths.guiStateFile,
			]


		WritePaths.configDir = config.getUserDefaultConfigPath()
		result = {{"default": paths()}}
		WritePaths.configDir = {str(chosen)!r}
		result["chosen"] = paths()
		os.environ["XDG_CACHE_HOME"] = "relative/cache"
		WritePaths.configDir = config.getUserDefaultConfigPath()
		result["relativeCacheHome"] = WritePaths.addonStoreDir
		""",
		env={**xdgEnv(tmp_path), "XDG_CACHE_HOME": str(tmp_path / "xdgCache")},
	)
	done.assertClean()
	config = tmp_path / "xdgConfig" / "linda"
	cache = tmp_path / "xdgCache" / "linda"
	assert done.value == {
		"default": [
			str(cache / "addonStore"),
			str(cache / "addonStore" / "_dl"),
			str(config / "addons"),
			str(config / "guiState.ini"),
		],
		# A configuration directory given with -c stays self-contained.
		"chosen": [
			str(chosen / "addonStore"),
			str(chosen / "addonStore" / "_dl"),
			str(chosen / "addons"),
			str(chosen / "guiState.ini"),
		],
		"relativeCacheHome": os.path.join(os.path.expanduser("~"), ".cache", "linda", "addonStore"),
	}


def test_cachesLeftInTheConfigurationMoveOnlyWhereTheCacheHasNone(tmp_path):
	config = tmp_path / "xdgConfig" / "linda"
	cache = tmp_path / "xdgCache" / "linda"
	(config / "addonStore" / "_dl").mkdir(parents=True)
	(config / "addonStore" / "_cachedSettings.json").write_text('{"showWarning": false}', encoding="utf-8")
	(config / "updateCheckState.pickle").write_bytes(b"old state")
	cache.mkdir(parents=True)
	(cache / "updateCheckState.pickle").write_bytes(b"new state")
	done = run(
		tmp_path,
		"""
		from linuxPlatform import xdg

		result = [xdg.moveCachesOutOfConfigDir(), xdg.moveCachesOutOfConfigDir()]
		""",
		env={**xdgEnv(tmp_path), "XDG_CACHE_HOME": str(tmp_path / "xdgCache")},
	)
	done.assertClean()
	assert done.value == [[], []]
	settings = cache / "addonStore" / "_cachedSettings.json"
	assert settings.read_text(encoding="utf-8") == '{"showWarning": false}'
	assert (cache / "addonStore" / "_dl").is_dir()
	assert not (config / "addonStore").exists()
	# The cache already had its own, so nothing is moved over it and nothing of the user's is deleted.
	assert (cache / "updateCheckState.pickle").read_bytes() == b"new state"
	assert (config / "updateCheckState.pickle").read_bytes() == b"old state"


#: Loads a copy of linuxPlatform.launcher installed under the prefix given as the first argument, as
#: an installed copy's is, PREFIX/share/linda/source/linuxPlatform/launcher.py, with the launcher at
#: PREFIX/bin/linda unless the second argument is False. Leaves the module in the name launcher.
INSTALLED_LAUNCHER = """
import importlib.util
import shutil
import stat


def installedLauncher(prefix, withLauncher=True):
	package = os.path.join(prefix, "share", "linda", "source", "linuxPlatform")
	os.makedirs(package)
	shutil.copy(os.path.join(harness.SOURCE, "linuxPlatform", "launcher.py"), package)
	if withLauncher:
		os.makedirs(os.path.join(prefix, "bin"))
		path = os.path.join(prefix, "bin", "linda")
		with open(path, "w") as f:
			f.write("#!/bin/sh\\n")
		os.chmod(path, stat.S_IRWXU)
	spec = importlib.util.spec_from_file_location("installedLauncher", os.path.join(package, "launcher.py"))
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	from types import SimpleNamespace

	module.installSettings = SimpleNamespace(
		getInstalled=lambda name: os.path.join(prefix, "bin") if name == "LINDA_BINDIR" else None,
	)
	return module


def lastingOrWhy(launcher):
	try:
		return launcher.lastingCommand()
	except launcher.NoLastingCommand as e:
		return f"refused: {e}"
"""


def test_lastingCommandIsTheLauncherOnPathOrAnInstalledOneOutsideTheStore(tmp_path):
	done = run(
		tmp_path,
		INSTALLED_LAUNCHER
		+ textwrap.dedent(f"""
		root = {str(tmp_path)!r}
		from linuxPlatform import launcher as treeLauncher

		result = {{"sourceTree": lastingOrWhy(treeLauncher)}}
		usr = installedLauncher(os.path.join(root, "usr"))
		os.environ["PATH"] = "/nonexistent"
		result["notOnPath"] = lastingOrWhy(usr)
		# A profile's bin directory links to the store path that its current generation installed.
		profileBin = os.path.join(root, "profile", "bin")
		os.makedirs(profileBin)
		os.symlink(os.path.join(root, "usr", "bin", "linda"), os.path.join(profileBin, "linda"))
		os.environ["PATH"] = "/nonexistent:" + profileBin
		result["onPath"] = lastingOrWhy(usr)
		# Run from the store as nix run runs it, while the profile holds another copy.
		store = installedLauncher(os.path.join(root, "store", "abc-linda"))
		store._NIX_STORE = os.path.join(root, "store") + "/"
		result["storeWithAnotherOnPath"] = lastingOrWhy(store)
		os.symlink(os.path.join(root, "store", "abc-linda", "bin", "linda"), os.path.join(root, "linda"))
		os.environ["PATH"] = root
		result["storeOnPath"] = lastingOrWhy(store)
		"""),
	)
	done.assertClean()
	assert done.value == {
		"sourceTree": "refused: this copy runs from a source tree rather than from an installed launcher,"
		" so there is no command that would start it again",
		"notOnPath": str(tmp_path / "usr" / "bin" / "linda"),
		"onPath": str(tmp_path / "profile" / "bin" / "linda"),
		"storeWithAnotherOnPath": "refused: this copy was started straight from the Nix store, as nix run"
		" starts it, and its path there stops working once it is updated;"
		" install it with nix profile install first",
		"storeOnPath": str(tmp_path / "linda"),
	}


def test_startAfterSignInWritesTheUsersAutostartEntry(tmp_path):
	user = tmp_path / "xdgConfig" / "autostart"
	system = tmp_path / "xdgSystem" / "autostart"
	system.mkdir(parents=True)
	(system / "linda.desktop").write_text(
		"[Desktop Entry]\nType=Application\nName=Linda\nExec=linda\n", encoding="utf-8"
	)
	done = run(
		tmp_path,
		INSTALLED_LAUNCHER
		+ textwrap.dedent(f"""
		import builtins

		builtins._ = lambda text: text
		startCore()
		import easeOfAccess
		from gui.message import MessageDialog
		from linuxPlatform import launcher

		told = []
		MessageDialog.alert = lambda message, caption: told.append([message, caption])
		installed = installedLauncher(os.path.join({str(tmp_path)!r}, "with space"))
		os.environ["PATH"] = "/nonexistent"
		launcher.lastingCommand = installed.lastingCommand
		context = easeOfAccess.AutoStartContext.AFTER_LOGON
		path = os.path.join({str(user)!r}, "linda.desktop")


		def entry():
			with open(path, encoding="utf-8") as f:
				return f.read()


		result = {{"before": easeOfAccess.willAutoStart(context)}}
		easeOfAccess.setAutoStart(context, False)
		result["off"] = [easeOfAccess.willAutoStart(context), entry()]
		easeOfAccess.setAutoStart(context, True)
		result["on"] = [easeOfAccess.willAutoStart(context), entry()]
		import config

		config.setStartAfterLogon(False)
		result["offAgain"] = easeOfAccess.willAutoStart(context)


		def noLastingCommand():
			raise launcher.NoLastingCommand("it cannot")


		launcher.lastingCommand = noLastingCommand
		config.setStartAfterLogon(True)
		result["refused"] = [easeOfAccess.willAutoStart(context), told]
		"""),
		env=xdgEnv(tmp_path),
	)
	done.assertClean()
	quotedExec = '"' + str(tmp_path / "with space" / "bin" / "linda") + '"'
	assert done.value == {
		"before": True,
		# Hidden, which also overrides the system directory's entry.
		"off": [False, "[Desktop Entry]\nType=Application\nName=Linda\nExec=linda\nHidden=true\n"],
		"on": [
			True,
			f"[Desktop Entry]\nType=Application\nName=Linda\nExec={quotedExec}\nX-MATE-Autostart-Phase=Initialization\n",
		],
		"offAgain": False,
		"refused": [
			False,
			[["Linda cannot start after you sign in, because it cannot.", "Start after sign-in"]],
		],
	}
	assert sorted(os.listdir(user)) == ["linda.desktop"]


#: MATE's schema for its choice of screen reader, as mate-desktop 1.28 installs it.
MATE_AT_VISUAL_SCHEMA = """\
<schemalist>
  <schema id="org.mate.applications-at-visual" path="/org/mate/desktop/applications/at/visual/">
    <key name="exec" type="s">
      <default>'orca'</default>
    </key>
    <key name="startup" type="b">
      <default>false</default>
    </key>
  </schema>
</schemalist>
"""


def gsettingsEnv(tmpPath: Path, withMateSchema: bool = True) -> dict[str, str]:
	"""A GSettings of the test's own, kept in a key file under tmpPath, whose only schema is a stand-in
	for MATE's, or none."""
	data = tmpPath / "xdgData"
	schemas = data / "glib-2.0" / "schemas"
	schemas.mkdir(parents=True)
	if withMateSchema:
		(schemas / "org.mate.applications-at-visual.gschema.xml").write_text(
			MATE_AT_VISUAL_SCHEMA, encoding="utf-8"
		)
		subprocess.run(["glib-compile-schemas", str(schemas)], check=True)
	return {
		**xdgEnv(tmpPath),
		"XDG_DATA_DIRS": str(data),
		"GSETTINGS_SCHEMA_DIR": None,
		"GSETTINGS_BACKEND": "keyfile",
		"XDG_CURRENT_DESKTOP": "MATE",
	}


def savedMateSettings(tmpPath: Path) -> str:
	path = tmpPath / "xdgConfig" / "glib-2.0" / "settings" / "keyfile"
	return path.read_text(encoding="utf-8") if path.exists() else ""


def test_registeringWithTheDesktopNamesLindaAndStartsItFromItsOwnEntry(tmp_path):
	done = run(
		tmp_path,
		"""
		from gi.repository import Gio
		from linuxPlatform import desktopRegistration, launcher, xdg

		launcher.lastingCommand = lambda: "/opt/my linda/bin/linda"
		settings = Gio.Settings.new(desktopRegistration.SCHEMA)
		path = xdg.autostartEntryPath(xdg.autostartEntryName)


		def state():
			try:
				with open(path, encoding="utf-8") as f:
					entry = f.read()
			except FileNotFoundError:
				entry = None
			return [settings.get_string("exec"), settings.get_boolean("startup"), entry]


		def again(action):
			try:
				return action()
			except desktopRegistration._Unchanged as e:
				return f"unchanged: {e}"


		result = {"before": state(), "register": desktopRegistration.register(), "registered": state()}
		result["again"] = again(desktopRegistration.register)
		result["unregister"] = desktopRegistration.unregister()
		result["unregistered"] = state()
		result["unregisterAgain"] = again(desktopRegistration.unregister)
		# As MATE's own settings leave it with Orca chosen to start at sign-in.
		settings.set_boolean("startup", True)
		result["fromMatesStart"] = desktopRegistration.register()
		result["fromMatesStartState"] = state()[:2]
		""",
		env=gsettingsEnv(tmp_path),
	)
	done.assertClean()
	entry = tmp_path / "xdgConfig" / "autostart" / "linda.desktop"
	enabled = (
		'[Desktop Entry]\nType=Application\nName=Linda\nExec="/opt/my linda/bin/linda"\n'
		"X-MATE-Autostart-Phase=Initialization\n"
	)
	assert done.value == {
		"before": ["orca", False, None],
		"register": "MATE's screen reader is now linda in place of orca. Linda now starts when you sign in,"
		f" before the rest of the desktop, from {entry}.",
		# MATE knows Linda by its application entry and never starts it itself, as Linda's own entry does.
		"registered": ["linda", False, enabled],
		"again": "unchanged: MATE's screen reader is already linda, and Linda already starts when you sign"
		f" in, from {entry}",
		"unregister": "MATE's screen reader is back to its default, orca, in place of linda. Linda no longer"
		f" starts when you sign in, as {entry} is turned off.",
		"unregistered": [
			"orca",
			False,
			"[Desktop Entry]\nType=Application\nName=Linda\nExec=linda\nHidden=true\n",
		],
		"unregisterAgain": "unchanged: MATE's screen reader is already its default, orca, and Linda does not"
		" start when you sign in",
		"fromMatesStart": "MATE's screen reader is now linda in place of orca. MATE no longer starts its"
		" screen reader itself when you sign in, so that only one copy of Linda starts. Linda now starts"
		f" when you sign in, before the rest of the desktop, from {entry}.",
		"fromMatesStartState": ["linda", False],
	}
	# Reset, not written over with the defaults, once unregistered, so a later change of default reaches
	# the user; the last registration set them again.
	assert "exec='linda'" in savedMateSettings(tmp_path) and "startup=false" in savedMateSettings(tmp_path)


def test_desktopEntryExecQuotesAsTheSpecificationSays(tmp_path):
	done = run(
		tmp_path,
		"""
		from linuxPlatform import xdg

		result = [
			xdg.desktopEntryExec(argument)
			for argument in ("/usr/bin/linda", "/opt/my linda/bin/linda", '/a"b$c`d\\\\e', "/100%/linda")
		]
		""",
	)
	done.assertClean()
	assert done.value == [
		"/usr/bin/linda",
		'"/opt/my linda/bin/linda"',
		'"/a\\\\"b\\\\$c\\\\`d\\\\\\\\e"',
		"/100%%/linda",
	]
