"""The Meson build as a distribution would run it: configured with prefix /usr, built, installed into a
DESTDIR, and the installed copy started from there.

The build takes its CLDR data, eSpeak NG, ICU, openevv and the external MathCATForC runtime from the
dev shell. The rig has no compiler environment, so prebuilt_libraries supplies Linda's three native
libraries and key capture helper. The catalogues, CLDR dictionaries and braille tables are built here.
The start unsets every LINDA_ variable the installation fixes, so the installed copy finds its
dependencies through linuxPlatform.installPaths. Redirect only the staged paths under /usr to
DESTDIR. The installed reader speaks through eSpeak NG on the PipeWire fixture.

Run inside the development shell with a compiled build. Meson supplies the reference documentation.
Add LINDA_RIG_COMPOSITOR=sway for the Wayland greeter test.

	scratch=$(mktemp -d)
	meson devenv -C build --workdir "$PWD" tests/linux/rig --bind "$scratch" \
		python3 -m pytest --basetemp="$scratch/install" tests/linux/test_mesonInstall.py
"""

import json
import os
import re
import runpy
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

import harness
import pytest
from pipewireFixture import PipewireFixture

ROOT = harness.ROOT
PREFIX = "/usr"
#: What the build's options take from the dev shell.
OPTIONS = {
	"cldr_data": "LINDA_NVDA_CLDR_DIR",
	"cldr_annotations": "LINDA_CLDR_ANNOTATIONS_DIR",
	"louis_tables": "LINDA_LOUIS_TABLES_DIR",
	"mathcat_library": "LINDA_MATHCAT_LIB",
	"mathcat_data": "LINDA_MATHCAT_DIR",
	"espeak_library": "LINDA_ESPEAK_LIB",
	"espeak_data": "LINDA_ESPEAK_DATA_DIR",
	"icu_lib_dir": "LINDA_ICU_LIB_DIR",
	"openevv_driver": "LINDA_OPENEVV_DRIVER_DIR",
}
#: Each library, by the variable the dev shell names it with.
LIBRARIES = {
	"libnvdaVbuf.so": "LINDA_VBUF_LIB",
	"libpwsink.so": "LINDA_PWSINK_LIB",
	"libbre_vbuf.so": "LINDA_VBUF_ENGINE",
}
#: The key capture helper, which the same build makes and installs beside the PipeWire sink.
HELPERS = ("linda-keyd",)
#: Seconds for a whole build; it takes about twenty.
BUILD_BOUND = 600
STARTUP_BOUND = 60.0
SHUTDOWN_BOUND = 20.0


def meson(
	*arguments: str, env: dict[str, str] | None = None, timeout: float = BUILD_BOUND
) -> subprocess.CompletedProcess:
	return subprocess.run(
		["meson", *arguments],
		capture_output=True,
		text=True,
		check=False,
		timeout=timeout,
		env={**os.environ, **(env or {})},
	)


def builtFiles() -> dict[str, Path]:
	"""What the build with program=false made, as the dev shell has it, by name."""
	files = {name: Path(os.environ[variable]) for name, variable in LIBRARIES.items()}
	files["linda-keyd"] = Path(os.environ["LINDA_TEST_KEYD"])
	return files


def options(work: Path, *leftOut: str) -> list[str]:
	"""The build's options as the dev shell gives them, but those named in leftOut."""
	libraries = work / "libraries"
	if not libraries.is_dir():
		libraries.mkdir()
		for name, path in builtFiles().items():
			(libraries / name).symlink_to(path)
	given = [
		f"-D{name}={value}"
		for name, variable in OPTIONS.items()
		if name not in leftOut
		and (value := os.environ.get(variable))
		and (name != "espeak_library" or os.path.isabs(value))
	]
	# As a distribution names its interpreter, which the installed command then runs.
	return [f"-Dprebuilt_libraries={libraries}", f"-Dpython={sys.executable}", *given]


@dataclass
class Installed:
	build: Path
	destDir: Path
	libDir: str

	def path(self, installed: str) -> Path:
		"""Where a path the installation names is in the DESTDIR."""
		return self.destDir / installed.lstrip("/")

	@property
	def appDir(self) -> Path:
		return self.path(f"{PREFIX}/share/linda")

	def installPaths(self) -> dict[str, str]:
		text = (self.appDir / "linuxPlatform" / "installPaths.py").read_text(encoding="utf-8")
		namespace: dict = {}
		# The module Meson wrote a moment ago from linux/installPaths.py.in.
		exec(compile(text, "installPaths.py", "exec"), namespace)  # noqa: S102
		return namespace["values"]


@pytest.fixture(scope="module")
def installed(tmp_path_factory: pytest.TempPathFactory) -> Installed:
	harness.requireRig()
	work = tmp_path_factory.mktemp("meson")
	build = work / "build"
	destDir = work / "dest"
	steps = [
		("setup", str(build), str(ROOT), f"--prefix={PREFIX}", *options(work)),
		("compile", "-C", str(build)),
		("install", "-C", str(build), "--destdir", str(destDir)),
	]
	for step in steps:
		done = meson(*step)
		assert done.returncode == 0, f"meson {step[0]} failed:\n{done.stdout[-6000:]}\n{done.stderr[-6000:]}"
	introspected = json.loads(meson("introspect", "--buildoptions", str(build)).stdout)
	libDir = next(option["value"] for option in introspected if option["name"] == "libdir")
	return Installed(build, destDir, f"{PREFIX}/{libDir}")


def test_releaseArchiveVersion(installed: Installed):
	"""Meson names the release tarball from the numeric version, including a zero minor component."""
	version = runpy.run_path(str(ROOT / "source" / "buildVersion.py"))
	project = json.loads(meson("introspect", "--projectinfo", str(installed.build)).stdout)
	assert project["version"] == "{version_year}.{version_major}.{version_minor}".format_map(version)


def test_installsTheLayoutAndNothingElse(installed: Installed):
	"""Every file outside the Python tree, by name, and the Python tree with what the build made."""
	expected = {
		f"{PREFIX}/bin/linda",
		f"{PREFIX}/share/licenses/linda/copying.txt",
		f"{PREFIX}/share/applications/linda.desktop",
		f"{PREFIX}/share/mime/packages/linda-mime.xml",
		f"{PREFIX}/share/metainfo/io.github.mudb0y.linda.metainfo.xml",
		f"{PREFIX}/share/man/man1/linda.1",
		f"{PREFIX}/share/man/man1/linda-say.1",
		f"{PREFIX}/lib/linda-gdm/launch.py",
		f"{PREFIX}/lib/linda-gdm/lightdm/50-linda.conf",
		f"{PREFIX}/lib/linda-gdm/lightdm/linda-lightdm",
		f"{PREFIX}/lib/linda-gdm/linda-set-gdm-autostart",
		f"{PREFIX}/lib/systemd/user/linda-gdm.service",
		f"{PREFIX}/lib/systemd/user/linda-plasma.service",
		f"{PREFIX}/lib/systemd/user/linda-plasma-orca.service",
		f"{PREFIX}/lib/systemd/user/plasma-login-wayland.target.d/50-linda.conf",
		f"{PREFIX}/lib/systemd/user/gnome-session@gnome-login.target.d/50-linda.conf",
		f"{PREFIX}/share/gdm/greeter/autostart/linda-gdm.desktop",
		f"{PREFIX}/share/polkit-1/actions/io.github.mudb0y.linda.gdm.policy",
		*(f"{installed.libDir}/linda/{name}" for name in LIBRARIES),
		f"{PREFIX}/libexec/linda/linda-keyd",
	}
	found = set()
	appDir = installed.appDir
	for directory, names, files in os.walk(installed.destDir):
		if Path(directory) == appDir.parent:
			names.remove("linda")
			names.remove("locale")
		if Path(directory) == appDir.parent / "doc":
			names.remove("linda")
		found.update("/" + str((Path(directory) / name).relative_to(installed.destDir)) for name in files)
	assert found == expected
	for language in ("pl", "sq"):
		assert installed.path(f"{PREFIX}/share/locale/{language}/LC_MESSAGES/linda.mo").is_file()
	assert os.access(installed.path(f"{PREFIX}/bin/linda"), os.X_OK)
	for name, built in builtFiles().items():
		directory = f"{PREFIX}/libexec" if name in HELPERS else installed.libDir
		path = installed.path(f"{directory}/linda/{name}")
		assert not path.is_symlink() and path.read_bytes() == built.read_bytes(), name
	for name in HELPERS:
		assert os.access(installed.path(f"{PREFIX}/libexec/linda/{name}"), os.X_OK), name
	assert not (installed.appDir / "mathcatAssets").exists()
	values = installed.installPaths()
	for name in ("LINDA_MATHCAT_LIB", "LINDA_MATHCAT_DIR"):
		assert values[name] == os.environ[name]
	assert (Path(values["LINDA_MATHCAT_DIR"]) / "Rules/Languages/en/SimpleSpeak_Rules.yaml").is_file()
	for relative in (
		"linda.py",
		"contentRecog/tesseractOcr.py",
		"linuxPlatform/installPaths.py",
		"linuxPlatform/tesseract.py",
		"cldr/pl.dic",
		"locale/pl/symbols.dic",
		"cldr/pt_PT.dic",
		"waves/start.wav",
		"linuxPlatform/soundThemes/onj/start.wav",
		"linuxPlatform/soundThemes/onj/browseMode.wav",
		"linuxPlatform/resourceMonitor/__init__.py",
		"images",
	):
		assert (appDir / relative).exists(), relative
	assert (appDir / "copying.txt").read_bytes() == (ROOT / "copying.txt").read_bytes()
	# Nothing generated in the checkout comes along: the build directory is where it was made.
	assert not (ROOT / "source" / "linuxPlatform" / "installPaths.py").exists()


def test_gdmLaunchersAndPolicyUseInstalledPaths(installed: Installed):
	"""The two GDM startup paths must agree, and polkit must authorize the installed helper."""
	helper = f"{PREFIX}/lib/linda-gdm/linda-set-gdm-autostart"
	assert os.access(installed.path(helper), os.X_OK)
	policy = installed.path(f"{PREFIX}/share/polkit-1/actions/io.github.mudb0y.linda.gdm.policy")
	action = ET.parse(policy).find("action[@id='io.github.mudb0y.linda.gdm.configure']")
	assert action is not None
	assert action.findtext("annotate[@key='org.freedesktop.policykit.exec.path']") == helper
	command = f"{PREFIX}/bin/python3 -ISB {PREFIX}/lib/linda-gdm/launch.py"
	unit = installed.path(f"{PREFIX}/lib/systemd/user/linda-gdm.service")
	desktop = installed.path(f"{PREFIX}/share/gdm/greeter/autostart/linda-gdm.desktop")
	assert f"ExecStart={command}" in unit.read_text().splitlines()
	assert f"Exec={command}" in desktop.read_text().splitlines()


def test_plasmaLoginReadersAreOptionalAndRestrictedToTheGreeter(installed: Installed):
	"""Only a Plasma greeter can start a reader. Login does not depend on either reader."""
	units = installed.path(f"{PREFIX}/lib/systemd/user")
	dropIn = units / "plasma-login-wayland.target.d" / "50-linda.conf"
	directives = [
		line for line in dropIn.read_text().splitlines() if "=" in line and not line.startswith("#")
	]
	assert directives == ["Wants=linda-plasma.service"]
	main = (units / "linda-plasma.service").read_text().splitlines()
	fallback = (units / "linda-plasma-orca.service").read_text().splitlines()
	for unit in (main, fallback):
		assert "ConditionUser=plasmalogin" in unit
		assert "ConditionEnvironment=XDG_SESSION_CLASS=greeter" in unit
		assert "ConditionEnvironment=XDG_SESSION_TYPE=wayland" in unit
		assert "ConditionPathExists=/etc/linda-plasma-enabled" in unit
		assert "PartOf=plasma-login-wayland.target" in unit
		assert "Requisite=plasma-login-kwin_wayland.service plasma-login.service" in unit
	assert "ExecStart=/usr/bin/python3 -ISB /usr/lib/linda-gdm/launch.py --session-greeter" in main
	assert "RefuseManualStart=yes" in main
	assert "OnFailure=linda-plasma-orca.service" in main
	assert "Conflicts=linda-plasma.service" in fallback
	assert "After=linda-plasma.service" in fallback
	command = next(line for line in fallback if line.startswith("ExecStart="))
	assert "$${WAYLAND_DISPLAY:-wayland-0}" in command
	assert command.endswith("exec /usr/bin/orca'")


def test_installsTheGeneratedDocumentation(installed: Installed):
	docs = installed.path(f"{PREFIX}/share/doc/linda")
	languages = sorted(d.name for d in docs.iterdir())
	assert len(languages) > 50 and {"en", "pl", "de_CH", "zh_TW"} <= set(languages), languages
	for language, page in (
		("en", "userGuide"),
		("en", "keyCommands"),
		("en", "changes"),
		("pl", "userGuide"),
	):
		text = (docs / language / f"{page}.html").read_text(encoding="utf-8")
		assert '<body>\n<div id="lindaNotice" role="note"><p>This is NVDA\'s own documentation' in text
		assert text == (Path(os.environ["LINDA_DOC_DIR"]) / language / f"{page}.html").read_text(
			encoding="utf-8"
		)
	for name in ("styles.css", "numberedHeadings.css", "favicon.ico"):
		assert (docs / "en" / name).is_file(), name
	assert not list(docs.rglob("*.md")) and not list(docs.rglob("*.xliff"))


def test_launchersStartPythonOnTheInstalledProgram(installed: Installed):
	text = installed.path(f"{PREFIX}/bin/linda").read_text(encoding="utf-8")
	lines = text.splitlines()
	assert lines[0] == "#!/bin/sh", text
	# A build that carries its own libraries has the launcher put their directory on the search path;
	# one that does not leaves it empty, and the search path untouched.
	icu = os.environ.get("LINDA_ICU_LIB_DIR", "")
	expected = [
		"# A build that names a directory of its own libraries (the packages do: their ICU and the libraries",
		"# whose soname the distributions disagree on, found by soname alone) has its data library beside",
		"# libicuuc, and the search path is what puts both in reach. Empty otherwise, and then nothing is set.",
		f"icu_lib_dir='{icu}'",
		'if [ -n "$icu_lib_dir" ]; then',
		'\tLD_LIBRARY_PATH="$icu_lib_dir${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"',
		"\texport LD_LIBRARY_PATH",
		"fi",
	]
	assert lines[1:9] == expected, text
	match = re.fullmatch(r"exec '([^']+)' -I -B '([^']+)'(.*) \"\$@\"", lines[9])
	assert match and len(lines) == 10, text
	assert match[1] == sys.executable, text
	assert match[2] == f"{PREFIX}/share/linda/linda.py", text
	assert match[3] == "", text


def installedEnvironment(installed: Installed) -> dict[str, str]:
	"""The rig's environment without anything that names a piece the installation fixes, and with only
	the libraries named, which the installation keeps under /usr, where the rig has nothing."""
	values = installed.installPaths()
	environment = {
		name: value
		for name, value in os.environ.items()
		if name not in values
		and name not in LIBRARIES.values()
		and name not in ("LINDA_BUILD_CONFIG_DIR", "LINDA_LOCALE_DIR", "LINDA_CLDR_DIR")
		and name not in ("LINDA_TEST_HOOKS_DIR", "LINDA_AUDIO_CAPTURE_DIR")
	}
	environment["LINDA_LIB_DIR"] = str(installed.path(values["LINDA_LIB_DIR"]))
	for name in ("LINDA_DATA_DIRS", "LINDA_DOC_DIR", "LINDA_LOCALE_DIR", "LINDA_CLDR_DIR"):
		environment[name] = str(installed.path(values[name]))
	return environment


def launcher(installed: Installed, name: str, directory: Path) -> list[str]:
	"""The installed launcher, with its program's path moved into the DESTDIR."""
	text = installed.path(f"{PREFIX}/bin/{name}").read_text(encoding="utf-8")
	moved = directory / name
	moved.write_text(text.replace(f"'{PREFIX}/share/linda/", f"'{installed.destDir}{PREFIX}/share/linda/"))
	return ["sh", str(moved)]


#: A first start's configuration, as test_boot's but speaking with eSpeak NG.
CONFIG = (
	"schemaVersion = 25\n"
	"[general]\n\tlanguage = en\n\tplayStartAndExitSounds = False\n"
	"[speech]\n\tsynth = espeak\n"
	"[braille]\n\tdisplay = noBraille\n"
	"[addonStore]\n\tautomaticUpdates = disabled\n\tbaseServerURL = http://127.0.0.1:1\n"
)


def test_installedCopyStartsSpeaksAndExits(installed: Installed, pipewire: PipewireFixture, tmp_path: Path):
	monitor = pipewire.monitor()
	config = tmp_path / "config"
	config.mkdir()
	(config / "nvda.ini").write_text(CONFIG, encoding="utf-8")
	log = tmp_path / "nvda.log"
	environment = installedEnvironment(installed)
	before = harness.treeState(installed.destDir)
	started = time.monotonic_ns()
	with open(tmp_path / "stderr.txt", "w") as stderr:
		process = subprocess.Popen(
			[*launcher(installed, "linda", tmp_path), "-c", str(config), "-f", str(log), "--debug-logging"],
			env=environment,
			stdout=stderr,
			stderr=stderr,
		)
	try:

		def describe() -> str:
			text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
			return f"{harness.describeExit(process.poll())}\n{(tmp_path / 'stderr.txt').read_text()}\n{text[-6000:]}"

		deadline = time.monotonic() + STARTUP_BOUND
		spoken: list[str] = []
		while not spoken:
			assert process.poll() is None and time.monotonic() < deadline, f"nothing was spoken\n{describe()}"
			time.sleep(0.1)
			if log.exists():
				spoken = re.findall(r"^Speaking \[(.*)\]$", log.read_text(encoding="utf-8"), re.MULTILINE)
		heard = monitor.soundAfter(started, timeout=STARTUP_BOUND)
		assert heard >= started
		quitter = subprocess.run(
			[*launcher(installed, "linda", tmp_path), "--quit"],
			env=environment,
			capture_output=True,
			text=True,
			timeout=SHUTDOWN_BOUND,
			check=False,
		)
		assert quitter.returncode == 0, quitter
		assert process.wait(SHUTDOWN_BOUND) == 0, describe()
	finally:
		if process.poll() is None:
			process.kill()
			process.wait()
	text = log.read_text(encoding="utf-8")
	assert not harness.nvdaLogErrorRecords(text), text[-8000:]
	for name in (
		"LINDA_ESPEAK_LIB",
		"LINDA_ICU_LIB_DIR",
		"LINDA_OPENEVV_DRIVER_DIR",
		"LINDA_MATHCAT_LIB",
		"LINDA_MATHCAT_DIR",
	):
		assert name not in environment
	assert "Loaded synthDriver espeak" in text, text[-8000:]
	assert harness.changedPaths(before, harness.treeState(installed.destDir)) == []


@pytest.mark.parametrize(
	("option", "pattern"),
	[
		pytest.param("--gdm-greeter", "linda-gdm-*", marks=pytest.mark.rigSession("wayland")),
		("--session-greeter", "linda-greeter-*"),
	],
)
def test_installedGreeterSoundsAndRemovesItsProfile(
	installed: Installed, pipewire: PipewireFixture, tmp_path: Path, option: str, pattern: str
):
	"""Start the staged reader in the rig and stop it as a greeter supervisor does."""
	# The rig has neither a system GDM preference nor a root-owned installation. Use a private flag
	# and the import paths Meson recorded, leaving the administrator helper out of this test.
	guard = runpy.run_path(str(installed.path(f"{PREFIX}/lib/linda-gdm/launch.py")))
	flag = tmp_path / "linda-gdm-enabled"
	if option == "--gdm-greeter":
		flag.touch()
	code = f"""
import sys
sys.path[:] = {[str(installed.appDir), *guard["IMPORTS"]]!r}
from linuxPlatform import gdmAutostart
gdmAutostart._FLAG = {str(flag)!r}
import linda
linda.main()
"""
	environment = installedEnvironment(installed)
	environment["XDG_SESSION_CLASS"] = "greeter"
	runtime = Path(environment["XDG_RUNTIME_DIR"])
	before = set(runtime.glob(pattern))
	monitor = pipewire.monitor()
	started = time.monotonic_ns()
	process = subprocess.Popen(
		[sys.executable, "-ISB", "-c", code, option],
		env=environment,
	)
	try:
		heard = monitor.soundAfter(started, timeout=STARTUP_BOUND)
		monitor.silenceAfter(heard, timeout=STARTUP_BOUND)
		(profile,) = set(runtime.glob(pattern)) - before
		assert profile.is_dir() and profile.stat().st_mode & 0o777 == 0o700
		process.terminate()
		assert process.wait(SHUTDOWN_BOUND) == 0
		assert not profile.exists()
	finally:
		if process.poll() is None:
			process.kill()
			process.wait()


def test_installedSayIsHeardThroughPipewire(installed: Installed, pipewire: PipewireFixture, tmp_path: Path):
	monitor = pipewire.monitor()
	started = time.monotonic_ns()
	done = subprocess.run(
		[
			*launcher(installed, "linda", tmp_path),
			"say",
			"--factory",
			"--synth",
			"espeak",
			"Linda, installed.",
		],
		env=installedEnvironment(installed),
		capture_output=True,
		text=True,
		timeout=120,
		check=False,
	)
	assert done.returncode == 0, done
	assert "espeak" in done.stderr and "through PipeWire" in done.stderr, done.stderr
	assert monitor.soundAfter(started) >= started


@pytest.mark.parametrize("option", ["mathcat_library", "mathcat_data"])
def test_configureRejectsMissingMathcatDependency(tmp_path: Path, option: str):
	done = meson(
		"setup",
		str(tmp_path / "build"),
		str(ROOT),
		*options(tmp_path, option),
		f"-D{option}={tmp_path / 'missing'}",
	)
	assert done.returncode != 0
	assert f"-D{option}" in done.stdout, done.stdout[-3000:]


def test_systemEspeakIsTheLibraryBySonameAndItsOwnData(tmp_path: Path):
	"""Without options naming eSpeak NG, the build takes the one pkg-config finds, loaded by its soname
	with its own data. A fake installation stands in for a distribution's, with its data where Debian
	keeps it."""
	fake = tmp_path / "espeak"
	data = fake / "lib" / "espeak-ng-data"
	(data / "voices" / "!v").mkdir(parents=True)
	(fake / "lib" / "pkgconfig").mkdir()
	(fake / "lib" / "pkgconfig" / "espeak-ng.pc").write_text(
		f"prefix={fake}\nlibdir=${{prefix}}/lib\nincludedir=${{prefix}}/include\n\n"
		"Name: espeak-ng\nDescription: a stand-in\nVersion: 1.52.0\nLibs: -L${libdir} -lespeak-ng\n",
		encoding="utf-8",
	)
	pkgConfigPath = os.pathsep.join(
		filter(None, (str(fake / "lib/pkgconfig"), os.environ.get("PKG_CONFIG_PATH")))
	)
	done = meson(
		"setup",
		str(tmp_path / "build"),
		str(ROOT),
		f"--prefix={PREFIX}",
		*options(tmp_path, "espeak_library", "espeak_data"),
		env={"PKG_CONFIG_PATH": pkgConfigPath},
		timeout=300,
	)
	assert done.returncode == 0, done.stdout[-6000:] + done.stderr[-6000:]
	text = (tmp_path / "build" / "installPaths.py").read_text(encoding="utf-8")
	assert '"LINDA_ESPEAK_LIB": "libespeak-ng.so.1",' in text
	assert f'"LINDA_ESPEAK_DATA_DIR": "{data}",' in text


def test_configureChecksTheWxPythonInThePrivateModules(tmp_path: Path):
	"""-Dprivate_modules names the directory Linda puts ahead of site-packages, so configure checks the
	wxPython there, the one Linda will import, and refuses one before 4.3.2, whose list controls reach
	AT-SPI as an empty panel."""
	private = tmp_path / "private"
	(private / "wx").mkdir(parents=True)
	(private / "wx" / "__init__.py").write_text('__version__ = "4.3.0"\n', encoding="utf-8")
	done = meson(
		"setup",
		str(tmp_path / "build"),
		str(ROOT),
		*options(tmp_path),
		f"-Dprivate_modules={private}",
		timeout=300,
	)
	assert done.returncode != 0
	assert "has wxPython 4.3.0, whose lists cannot be read" in done.stdout, done.stdout[-3000:]


def test_configureGoesOnWithoutWhatDistributionsLack(tmp_path: Path):
	"""Modules not every distribution packages, and louis bindings older than liblouis 3.35.0, as Debian
	13 and Fedora ship, which have no getTableInfo, are warnings that say what is lost."""
	missing = tmp_path / "missing"
	missing.mkdir()
	for name in ("fast_diff_match_patch", "fuzzysearch", "bleak"):
		(missing / f"{name}.py").write_text("raise ImportError('not installed')\n", encoding="utf-8")
	(missing / "louis.py").write_text("liblouis = None\n\ndef version():\n\treturn '3.33.0'\n")
	done = meson(
		"setup",
		str(tmp_path / "build"),
		str(ROOT),
		*options(tmp_path),
		env={"PYTHONPATH": str(missing)},
		timeout=300,
	)
	assert done.returncode == 0, done.stdout[-3000:]
	for lost in (
		"diffed by line with difflib",
		"finds only the text as typed",
		"Bluetooth LE braille displays",
		"lacks getTableInfo",
	):
		assert lost in done.stdout, done.stdout[-3000:]


def test_prebuiltDocumentationIsInstalledWithoutTheModulesToBuildIt(tmp_path: Path):
	"""A release tarball carries the documentation built, as user_docs-built, and -Dprebuilt_docs names
	such a directory: it is installed as it is, and neither lxml nor the Markdown extensions the
	documentation is built with, which few distributions package, are needed."""
	prebuilt = tmp_path / "prebuilt" / "en"
	prebuilt.mkdir(parents=True)
	(prebuilt / "userGuide.html").write_text("<p>prebuilt guide</p>\n", encoding="utf-8")
	missing = tmp_path / "missing"
	missing.mkdir()
	for name in (
		"lxml",
		"l2m4m",
		"markdown_link_attr_modifier",
		"mdx_gh_links",
		"mdx_truly_sane_lists",
		"pymdownx",
	):
		(missing / f"{name}.py").write_text("raise ImportError('not installed')\n", encoding="utf-8")
	build = tmp_path / "build"
	destDir = tmp_path / "dest"
	env = {"PYTHONPATH": str(missing)}
	for step in (
		(
			"setup",
			str(build),
			str(ROOT),
			f"--prefix={PREFIX}",
			*options(tmp_path),
			f"-Dprebuilt_docs={prebuilt.parent}",
		),
		("compile", "-C", str(build)),
		("install", "-C", str(build), "--destdir", str(destDir)),
	):
		done = meson(*step, env=env)
		assert done.returncode == 0, f"meson {step[0]} failed:\n{done.stdout[-6000:]}\n{done.stderr[-6000:]}"
	guide = destDir / PREFIX.lstrip("/") / "share" / "doc" / "linda" / "en" / "userGuide.html"
	assert guide.read_text(encoding="utf-8") == "<p>prebuilt guide</p>\n"


@pytest.mark.needsVariable("LINDA_CLDR_ANNOTATIONS_DIR")
def test_dictionariesAreGeneratedFromTheDistributionsCldr(tmp_path: Path):
	"""Without cldr_data the build generates the CLDR dictionaries from the CLDR annotations
	cldr_annotations names, as tools/cldrDictionaries.py writes them, under the names of NVDA's own
	locale directories (issue 88)."""
	annotations = os.environ["LINDA_CLDR_ANNOTATIONS_DIR"]
	build = tmp_path / "build"
	steps = [
		(
			"setup",
			str(build),
			str(ROOT),
			f"--prefix={PREFIX}",
			*options(tmp_path, "cldr_data", "cldr_annotations"),
			f"-Dcldr_annotations={annotations}",
			"-Ddoc_languages=en",
		),
		("compile", "-C", str(build)),
	]
	for step in steps:
		done = meson(*step)
		assert done.returncode == 0, f"meson {step[0]} failed:\n{done.stdout[-6000:]}\n{done.stderr[-6000:]}"
	generated = tmp_path / "generated"
	done = subprocess.run(
		[
			"python3",
			str(ROOT / "tools" / "cldrDictionaries.py"),
			"--cldr-common",
			annotations,
			"--out",
			str(generated),
		],
		capture_output=True,
		text=True,
		check=False,
	)
	assert done.returncode == 0, done.stderr
	locale = build / "linux" / "cldr"
	for built, made in (("en", "en"), ("pl", "pl"), ("pt_PT", "pt_pt"), ("zh_CN", "zh_cn")):
		path = locale / f"{built}.dic"
		assert path.read_bytes() == (generated / made / "cldr.dic").read_bytes(), path


def test_keydServiceInstallsTheHelpersUnitUserAndAction(tmp_path: Path):
	"""With keyd_service, the libraries' build installs what runs the key capture helper as a system
	service, where systemd and polkit look under the prefix, naming the helper where it is
	installed; without it, as the default, none of it."""
	build, destDir = tmp_path / "build", tmp_path / "dest"
	steps = [
		(
			"setup",
			str(build),
			str(ROOT),
			f"--prefix={PREFIX}",
			"-Dprogram=false",
			"-Dkeyd_service=true",
			*options(tmp_path)[:1],
		),
		("install", "-C", str(build), "--destdir", str(destDir)),
	]
	for step in steps:
		done = meson(*step, timeout=300)
		assert done.returncode == 0, f"meson {step[0]} failed:\n{done.stdout[-6000:]}\n{done.stderr[-6000:]}"
	introspected = json.loads(meson("introspect", "--buildoptions", str(build)).stdout)
	libDir = next(option["value"] for option in introspected if option["name"] == "libdir")
	service = {
		f"{PREFIX}/lib/systemd/system/linda-keyd.service",
		f"{PREFIX}/lib/sysusers.d/linda-keyd.conf",
		f"{PREFIX}/lib/modules-load.d/linda-keyd.conf",
		f"{PREFIX}/share/polkit-1/actions/io.github.mudb0y.linda.keyd.policy",
		f"{PREFIX}/share/selinux/packages/linda-keyd.cil",
	}
	found = {"/" + str(p.relative_to(destDir)) for p in destDir.rglob("*") if p.is_file()}
	native = {f"{PREFIX}/{libDir}/linda/{name}" for name in LIBRARIES}
	native.add(f"{PREFIX}/libexec/linda/linda-keyd")
	assert found == service | native, found
	unit = destDir / PREFIX.lstrip("/") / "lib/systemd/system/linda-keyd.service"
	assert f"ExecStart={PREFIX}/libexec/linda/linda-keyd" in unit.read_text(encoding="utf-8").splitlines()


def test_manualPagesNameEveryOptionTheHelpDoes(installed: Installed, tmp_path: Path):
	"""Every screen-reader option is in its manual page."""
	environment = installedEnvironment(installed)
	for page, arguments in (("linda.1", ["--help"]),):
		shown = subprocess.run(
			[*launcher(installed, "linda", tmp_path), *arguments],
			env=environment,
			capture_output=True,
			text=True,
			timeout=60,
			check=False,
		)
		text = shown.stdout + shown.stderr
		options = set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", text))
		assert len(options) > 5, text
		manual = (
			installed.path(f"{PREFIX}/share/man/man1/{page}").read_text(encoding="utf-8").replace("\\-", "-")
		)
		assert manual.startswith(".TH LINDA 1 "), manual[:80]
		# NVDA's help mentions --loglevel in passing, a spelling no option has.
		missing = sorted(option for option in options - {"--loglevel"} if option not in manual)
		assert not missing, (page, missing)


def test_installedSessionReaderChecksContextAndRuntime(installed: Installed, monkeypatch: pytest.MonkeyPatch):
	"""Use the staged launcher without root or a login session on the host."""
	guard = runpy.run_path(str(installed.path(f"{PREFIX}/lib/linda-gdm/launch.py")))
	start = guard["main"]
	argv = ["launch.py", "--session-greeter"]
	monkeypatch.setattr(sys, "argv", argv)
	monkeypatch.setenv("XDG_SESSION_CLASS", "user")
	with pytest.raises(SystemExit) as failure:
		start()
	assert failure.value.code == 2
	monkeypatch.setenv("XDG_SESSION_CLASS", "greeter")
	with monkeypatch.context() as root:
		root.setattr(os, "geteuid", lambda: 0)
		with pytest.raises(SystemExit) as failure:
			start()
		assert failure.value.code == 2
	# The staged files aren't root-owned. The real trust check must reject them.
	with pytest.raises(SystemExit) as failure:
		start()
	assert "not owned by root" in str(failure.value) or "writable by its group" in str(failure.value)
	calls = []
	monkeypatch.setitem(start.__globals__, "verify", lambda **kwargs: [])
	monkeypatch.setattr(os, "execve", lambda *args: calls.append(args))
	monkeypatch.setenv("LINDA_TEST_HOOKS_DIR", "/unused")
	monkeypatch.setenv("PYTHONPATH", "/unused")
	start()
	((python, arguments, env),) = calls
	assert python == guard["PYTHON"]
	assert arguments[1:3] == ["-ISB", "-c"]
	assert arguments[4:] == ["--session-greeter"]
	assert env["DBUS_SESSION_BUS_ADDRESS"] == os.environ["DBUS_SESSION_BUS_ADDRESS"]
	assert "LINDA_TEST_HOOKS_DIR" not in env and "PYTHONPATH" not in env
