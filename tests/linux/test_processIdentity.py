"""App modules find their application from the process on Linux, through /proc and pidfd.

A Flatpak app reaches the accessibility bus through xdg-dbus-proxy, so the process ID the bus
reports for one of its objects is the proxy's; the app is found beside the proxy in the systemd scope
Flatpak runs the two in, which the tests stand in for with a cgroup tree of their own.

nix develop . -c tests/linux/rig python3 -m pytest -p no:cacheprovider tests/linux/test_processIdentity.py
"""

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import harness
import pytest

#: A binary the tests copy under other names. coreutils on NixOS is one multi-call binary that picks
#: its program from argv[0], so each copy is started with argv[0] "sleep" and keeps its own file name.
SLEEP = os.path.realpath(shutil.which("sleep") or "/bin/sleep")

#: Defines start(path, *args), which starts a process the child owns and so may stop,
#: stop(process), and makeZombie(process), which kills it and leaves it unreaped. Any process it
#: starts is stopped when the child exits.
START = """
import atexit, subprocess, sys, time

def start(executable, *args, argv0=None):
	process = subprocess.Popen(
		[argv0 or executable, *args],
		executable=executable,
		stdin=subprocess.DEVNULL,
		stdout=subprocess.DEVNULL,
		stderr=subprocess.DEVNULL,
	)
	atexit.register(stop, process)
	# Popen returns once exec is past the point of no return, before the kernel has given the new
	# program its arguments, and a program can exec another before it runs: the dev shell's python is a
	# wrapper that execs the interpreter, and /proc shows no command line again while it does. Every
	# program started here ends up sleeping, which only the final program does.
	deadline = time.monotonic() + 60
	while not sleeping(process.pid):
		if process.poll() is not None or time.monotonic() > deadline:
			raise TimeoutError(f"{executable} did not reach its sleep: {process.poll()}")
		time.sleep(0.001)
	return process

def sleeping(pid):
	with open(f"/proc/{pid}/stat", "rb") as f:
		state = f.read().rpartition(b")")[2].split()[0]
	with open(f"/proc/{pid}/wchan", encoding="ascii") as f:
		where = f.read()
	# The kernel hides where an undumpable process waits, as from anyone who may not trace it.
	return state == b"S" and ("nanosleep" in where or where == "0")

def stop(process):
	if process.poll() is None:
		process.kill()
	process.wait()

def makeZombie(process):
	process.kill()
	deadline = time.monotonic() + 10
	while time.monotonic() < deadline:
		with open(f"/proc/{process.pid}/stat", "rb") as f:
			if f.read().rpartition(b")")[2].split()[0] == b"Z":
				return
		time.sleep(0.001)
	raise TimeoutError("the process did not become a zombie")
"""

#: Makes /proc/PID/exe unreadable for the process IDs in the set unreadable, as it is for another
#: user's process, which this user cannot start.
UNREADABLE = """
import os
unreadable = set()
_readlink = os.readlink
def readlink(path, *args, **kwargs):
	if any(path == f"/proc/{pid}/exe" for pid in unreadable):
		raise PermissionError(13, "Permission denied", path)
	return _readlink(path, *args, **kwargs)
os.readlink = readlink
"""


def copyAs(directory: Path, name: str) -> str:
	path = directory / name
	shutil.copy(SLEEP, path)
	return str(path)


def writeScript(directory: Path, name: str) -> str:
	path = directory / name
	path.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(60)\n", encoding="utf-8")
	path.chmod(0o755)
	return str(path)


def test_namesOfExecutables(tmp_path: Path):
	plain = copyAs(tmp_path, "Fooapp")
	wrapped = copyAs(tmp_path, ".fooapp-wrapped")
	twiceWrapped = copyAs(tmp_path, "..barapp-wrapped-wrapped")
	notWrapped = copyAs(tmp_path, ".hidden")
	done = harness.runChild(
		tmp_path,
		START
		+ f"""
import appModuleHandler
result = {{}}
for path in {[plain, wrapped, twiceWrapped, notWrapped]!r}:
	process = start(path, "60", argv0="sleep")
	result[path.rsplit("/", 1)[1]] = appModuleHandler.getAppNameFromProcessID(process.pid)
	stop(process)
""",
	)
	done.assertClean()
	assert done.value == {
		"Fooapp": "fooapp",
		".fooapp-wrapped": "fooapp",
		"..barapp-wrapped-wrapped": "barapp",
		".hidden": ".hidden",
	}


def test_namesOfInterpretedPrograms(tmp_path: Path):
	cases = {
		"python script": (["python3", "-u", "-X", "dev", "-Wignore", "-E", "/x/myTool.py"], "mytool"),
		"python wrapped script": (["python3", "/x/.mytool-wrapped"], "mytool"),
		"python module": (["python3", "-m", "sleeper"], "sleeper"),
		"python module attached": (["python3", "-umsleeper"], "sleeper"),
		"python inline": (["python3", "-c", "pass"], "python"),
		"node": (["node", "--require", "x", "--inspect=1", "/usr/lib/app/main.js", "a"], "main"),
		"node inline": (["node", "-e", "1"], "node"),
		"gjs": (["gjs", "-m", "/usr/bin/org.gnome.Weather"], "org.gnome.weather"),
		"gjs include path": (["gjs-console", "-I", "/lib", "app.js"], "app"),
		"perl": (["perl", "-w", "-Mstrict", "-I", "/lib", "/usr/bin/shutter"], "shutter"),
		"perl inline": (["perl5.40.0", "-we", "1"], "perl"),
		"ruby": (["ruby3.3", "-r", "json", "tool.rb"], "tool"),
		"java jar": (["java", "-Xmx1g", "-cp", "a.jar", "-jar", "/opt/App.jar"], "app"),
		"java class": (["java", "-classpath", "lib", "org.example.Main"], "org.example.main"),
		"java options with values": (
			["java", "--add-opens", "java.base/java.lang=ALL-UNNAMED", "-jar", "/opt/app.jar"],
			"app",
		),
		"java module attached": (["java", "--module=org.foo/org.foo.Main", "arg"], "org.foo.main"),
		"java source file": (["java", "--source", "21", "Tool.java"], "tool"),
		"java describe module": (["java", "-d", "org.foo"], "java"),
		"node env file": (["node", "--env-file", ".env", "server.js"], "server"),
		"node V8 option": (["node", "--max-old-space-size", "4096", "app.js"], "app"),
		"node package script": (["node", "--run", "build"], "node"),
		"standard input": (["python3", "-"], "python"),
		"no program": (["python3.13"], "python"),
		"free-threaded python": (["python3.13t", "app.py"], "app"),
		"electron archive": (
			[
				"electron",
				"--ozone-platform-hint=auto",
				"/nix/store/x-vesktop/share/vesktop/resources/app.asar",
			],
			"vesktop",
		),
		"electron directory": (["electron", "/nix/store/x-element/share/element/electron"], "element"),
		"electron app directory": (["electron", "-r", "hook.js", "/opt/Signal/app"], "signal"),
		"electron no app": (["electron"], "electron"),
	}
	script = writeScript(tmp_path, "myTool.py")
	done = harness.runChild(
		tmp_path,
		START
		+ f"""
import os, appModuleHandler
from linuxPlatform import processes
result = {{}}
for case, (argv, expected) in {cases!r}.items():
	name = os.path.basename(argv[0])
	interpreter = next(i for i in processes._interpreters if i.executable.fullmatch(name))
	program = processes._findProgram(interpreter, argv[1:])
	result[case] = (program and processes._programName(interpreter, program)) or interpreter.family
# A script the kernel starts through its #! line, as the process table shows it.
process = start({script!r})
result["started through its #! line"] = appModuleHandler.getAppNameFromProcessID(process.pid)
""",
	)
	done.assertClean()
	parsed = {case: name for case, (_argv, name) in cases.items()}
	assert done.value == {**parsed, "started through its #! line": "mytool"}


def test_ownProcessIsNVDA(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
import os, appModuleHandler
mod = appModuleHandler.getAppModuleFromProcessID(os.getpid())
result = {
	"name": appModuleHandler.getAppNameFromProcessID(os.getpid()),
	"name with extension": appModuleHandler.getAppNameFromProcessID(os.getpid(), includeExt=True),
	"module": type(mod).__module__,
	"appName": mod.appName,
	"alive": mod.isAlive,
	"same module again": appModuleHandler.getAppModuleFromProcessID(os.getpid()) is mod,
	"processHandle": mod.processHandle,
	"helperLocalBindingHandle": mod.helperLocalBindingHandle,
}
""",
	)
	done.assertClean()
	assert done.value == {
		"name": "nvda",
		"name with extension": "nvda",
		"module": "appModules.nvda",
		"appName": "nvda",
		"alive": True,
		"same module again": True,
		"processHandle": None,
		"helperLocalBindingHandle": None,
	}


def test_processFacts(tmp_path: Path):
	path = copyAs(tmp_path, "factsapp")
	done = harness.runChild(
		tmp_path,
		START
		+ f"""
import platform, appModuleHandler
process = start({path!r}, "60", argv0="sleep")
mod = appModuleHandler.getAppModuleFromProcessID(process.pid)
result = {{
	"module": type(mod).__module__,
	"appName": mod.appName,
	"processExecutablePath": mod.processExecutablePath,
	"appPath": mod.appPath,
	"is64BitProcess": mod.is64BitProcess,
	"appArchitecture": mod.appArchitecture,
	"isWindowsStoreApp": mod.isWindowsStoreApp,
	"isRunningUnderDifferentLogonSession": mod.isRunningUnderDifferentLogonSession,
	"machine": platform.machine(),
}}
""",
	)
	done.assertClean()
	facts = done.value
	expectedArchitecture = {"x86_64": "AMD64", "aarch64": "ARM64"}.get(facts.pop("machine"))
	if expectedArchitecture is None:
		pytest.skip("the expected architecture is only spelled for x86_64 and aarch64")
	assert facts == {
		"module": "appModuleHandler",
		"appName": "factsapp",
		"processExecutablePath": path,
		"appPath": path,
		"is64BitProcess": True,
		"appArchitecture": expectedArchitecture,
		"isWindowsStoreApp": False,
		"isRunningUnderDifferentLogonSession": False,
	}


def test_productInfoComesFromTheProgramAndItsStorePath(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
import os, appModuleHandler
mod = appModuleHandler.getAppModuleFromProcessID(os.getpid())
result = [mod.productName, mod.productVersion, os.readlink(f"/proc/{os.getpid()}/exe")]
""",
	)
	done.assertClean()
	name, version, executable = done.value
	assert name == os.path.basename(executable)
	assert version and version in executable, (version, executable)


def test_otherUsersProcess(tmp_path: Path):
	# The kernel denies another user's /proc/PID/exe to anyone without the right to trace the process,
	# and it denies it in the same way for this user's own process when that process is undumpable,
	# which a process becomes by executing a file it may not read, unless fs.suid_dumpable is 1 and keeps
	# it dumpable. The rig maps only this user, so the process's owner is the one fact the test cannot
	# make real, and it changes whom NVDA runs as instead.
	suidDumpable = Path("/proc/sys/fs/suid_dumpable").read_text().strip()
	assert suidDumpable != "1", "fs.suid_dumpable is 1, so no process of this user can be made undumpable"
	path = copyAs(tmp_path, "otherapp")
	os.chmod(path, 0o111)
	done = harness.runChild(
		tmp_path,
		START
		+ f"""
import os, appModuleHandler
from linuxPlatform import processes
process = start({path!r}, "60", argv0="/elsewhere/sleep")
processes.userID = os.getuid() + 1
mod = appModuleHandler.getAppModuleFromProcessID(process.pid)
result = {{
	"appName": mod.appName,
	"alive": mod.isAlive,
	"appPath": mod.appPath,
	"appArchitecture": mod.appArchitecture,
	"is64BitProcess": mod.is64BitProcess,
	"isRunningUnderDifferentLogonSession": mod.isRunningUnderDifferentLogonSession,
}}
try:
	mod.processExecutablePath
except OSError as e:
	result["processExecutablePath"] = type(e).__name__
processes.userID = os.getuid()
result["undumpable but this user's"] = processes.isOtherUser(process.pid)
""",
	)
	done.assertClean()
	assert done.value == {
		"appName": "sleep",
		"alive": True,
		"appPath": None,
		"appArchitecture": "unknown",
		"is64BitProcess": False,
		"isRunningUnderDifferentLogonSession": True,
		"processExecutablePath": "PermissionError",
		"undumpable but this user's": False,
	}


def test_unreadableExecutableIsNamedFromArgv0ThenComm(tmp_path: Path):
	path = copyAs(tmp_path, "filename")
	done = harness.runChild(
		tmp_path,
		START
		+ UNREADABLE
		+ f"""
import appModuleHandler
from linuxPlatform import processes
result = {{}}
process = start({path!r}, "60", argv0="/elsewhere/sleep")
# Run as a multi-call binary, coreutils renames itself after argv[0] through PR_SET_NAME soon after it
# starts, so comm settles on that name cut to 15 bytes, which differs from both argv[0]'s and the
# file's name.
deadline = time.monotonic() + 10
while time.monotonic() < deadline:
	with open(f"/proc/{{process.pid}}/comm") as f:
		if f.read().strip() == "/elsewhere/slee":
			break
	time.sleep(0.001)
unreadable.add(process.pid)
result["argv[0]"] = appModuleHandler.getAppNameFromProcessID(process.pid)
readCommandLine = processes._readCommandLine
processes._readCommandLine = lambda pid: [] if pid == process.pid else readCommandLine(pid)
result["comm"] = appModuleHandler.getAppNameFromProcessID(process.pid)
processes._readCommandLine = readCommandLine
makeZombie(process)
result["zombie"] = appModuleHandler.getAppNameFromProcessID(process.pid)
""",
	)
	done.assertClean()
	assert done.value == {"argv[0]": "sleep", "comm": "/elsewhere/slee", "zombie": ""}


def test_zombieIsUnnamedAndCleanedUp(tmp_path: Path):
	plain = copyAs(tmp_path, "zombieapp")
	longWrapped = copyAs(tmp_path, ".averylongname-wrapped")
	done = harness.runChild(
		tmp_path,
		START
		+ f"""
import appModuleHandler
result = {{}}
for path in ({plain!r}, {longWrapped!r}):
	process = start(path, "60", argv0="sleep")
	makeZombie(process)
	mod = appModuleHandler.getAppModuleFromProcessID(process.pid)
	appModuleHandler.cleanup()
	result[path.rsplit("/", 1)[1]] = {{
		"name": appModuleHandler.getAppNameFromProcessID(process.pid),
		"base module": type(mod) is appModuleHandler.AppModule,
		"appName": mod.appName,
		"alive": mod.isAlive,
		"kept by cleanup": process.pid in appModuleHandler.runningTable,
	}}
	process.wait()
""",
	)
	done.assertClean()
	expected = {"name": "", "base module": True, "appName": "", "alive": False, "kept by cleanup": False}
	assert done.value == {"zombieapp": expected, ".averylongname-wrapped": expected}


#: Makes os.pidfd_open fail, so that ProcessWatch takes the /proc fallback that runs when the kernel or
#: a full descriptor table refuses a pidfd.
REFUSE_PIDFD = """
import errno, os
def refuse(pid, flags=0):
	raise OSError(errno.ENOSYS, "refused by the test")
os.pidfd_open = refuse
"""


@pytest.mark.parametrize("watch", ["pidfd", "proc"])
def test_deadProcessIsCleanedUp(tmp_path: Path, watch: str):
	path = copyAs(tmp_path, "shortlived")
	done = harness.runChild(
		tmp_path,
		START
		+ (REFUSE_PIDFD if watch == "proc" else "")
		+ f"""
import appModuleHandler
process = start({path!r}, "60", argv0="sleep")
mod = appModuleHandler.getAppModuleFromProcessID(process.pid)
result = {{"usesPidfd": mod._processWatch._poll is not None, "aliveBefore": mod.isAlive}}
terminated = []
original = type(mod).terminate
def recordTerminate(self):
	terminated.append(self.processID)
	original(self)
type(mod).terminate = recordTerminate
appModuleHandler.cleanup()
result["keptWhileAlive"] = process.pid in appModuleHandler.runningTable
process.kill()
process.wait()
result["aliveAfter"] = mod.isAlive
appModuleHandler.cleanup()
result["keptAfterDeath"] = process.pid in appModuleHandler.runningTable
result["terminated"] = terminated == [process.pid]
result["nameAfterDeath"] = appModuleHandler.getAppNameFromProcessID(process.pid)
""",
	)
	done.assertClean()
	assert done.value == {
		"usesPidfd": watch == "pidfd",
		"aliveBefore": True,
		"keptWhileAlive": True,
		"aliveAfter": False,
		"keptAfterDeath": False,
		"terminated": True,
		"nameAfterDeath": "",
	}


def test_reusedProcessIDIsNotAliveWithoutPidfd(tmp_path: Path):
	path = copyAs(tmp_path, "reusedapp")
	done = harness.runChild(
		tmp_path,
		START
		+ REFUSE_PIDFD
		+ f"""
import appModuleHandler
from linuxPlatform import processes
process = start({path!r}, "60", argv0="sleep")
mod = appModuleHandler.getAppModuleFromProcessID(process.pid)
result = {{"usesPidfd": mod._processWatch._poll is not None, "aliveBefore": mod.isAlive}}
# The process ID now belongs to a process that started a tick later than the one the module serves.
readStartTime = processes._readStartTime
processes._readStartTime = lambda pid: str(int(readStartTime(pid)) + 1).encode()
result["aliveAfterReuse"] = mod.isAlive
""",
	)
	done.assertClean()
	assert done.value == {"usesPidfd": False, "aliveBefore": True, "aliveAfterReuse": False}


def test_backgroundObjectUsesNewAppModuleAfterReload(tmp_path: Path):
	"""Reloading from the Tools menu leaves the application's object out of the focus chain."""
	path = copyAs(tmp_path, "behindmenu")
	done = harness.runChild(
		tmp_path,
		START
		+ f"""
import appModuleHandler
from NVDAObjects import NVDAObject
process = start({path!r}, "60", argv0="sleep")
class BehindMenu(NVDAObject):
	processID = process.pid
	windowThreadID = 0
	name = "object"
	role = 0

obj = BehindMenu()
old = obj.appModule
appModuleHandler.api.getNavigatorObject = lambda: None
appModuleHandler.reloadAppModules()
obj.invalidateCache()
current = appModuleHandler.runningTable[process.pid]
result = [old is not current, obj.appModule is current]
stop(process)
""",
	)
	done.assertClean()
	assert done.value == [True, True]


def test_addonAppModules(tmp_path: Path):
	addonDir = tmp_path / "addon" / "appModules"
	addonDir.mkdir(parents=True)
	(addonDir / "addonapp.py").write_text(
		"import appModuleHandler\n\nclass AppModule(appModuleHandler.AppModule):\n\tfromAddon = True\n",
		encoding="utf-8",
	)
	# An add-on may serve a program that a bundled Windows app module is also named after.
	(addonDir / "code.py").write_text(
		"import appModuleHandler\n\nclass AppModule(appModuleHandler.AppModule):\n\tfromAddon = True\n",
		encoding="utf-8",
	)
	direct = copyAs(tmp_path, "addonapp")
	registered = copyAs(tmp_path, "other.app")
	sharedName = copyAs(tmp_path, "code")
	done = harness.runChild(
		tmp_path,
		START
		+ f"""
import appModuleHandler, appModules
# What an add-on's addToPackagePath does for its appModules directory.
appModules.__path__.insert(0, {str(addonDir)!r})
appModuleHandler.registerExecutableWithAppModule("other.app", "addonapp")
result = {{}}
for path in ({direct!r}, {registered!r}, {sharedName!r}):
	process = start(path, "60", argv0="sleep")
	mod = appModuleHandler.getAppModuleFromProcessID(process.pid)
	result[mod.appName] = [type(mod).__module__, getattr(mod, "fromAddon", False)]
	stop(process)
""",
	)
	done.assertClean()
	assert done.value == {
		"addonapp": ["appModules.addonapp", True],
		"other.app": ["appModules.addonapp", True],
		"code": ["appModules.code", True],
	}


def test_bundledWindowsAppModulesStayUnused(tmp_path: Path):
	# Each of these names a Linux program as well as a bundled app module written for Windows: code
	# and notepad fail to import, and audacity, eclipse, spotify and thunderbird fail on every object.
	names = ["code", "notepad", "audacity", "eclipse", "spotify", "thunderbird"]
	paths = [copyAs(tmp_path, name) for name in names]
	done = harness.runChild(
		tmp_path,
		START
		+ f"""
import sys, appModuleHandler, ui
from NVDAObjects import NVDAObject
spoken = []
ui.message = lambda text, *args, **kwargs: spoken.append(text)
result = {{}}
for path in {paths!r}:
	name = path.rsplit("/", 1)[1]
	process = start(path, "60", argv0="sleep")

	class InProcess(NVDAObject):
		processID = process.pid
		windowThreadID = 0
		name = "object"
		role = 0

	obj = InProcess()
	result[name] = [type(obj.appModule).__module__, obj.appModule.appName, f"appModules.{{name}}" in sys.modules]
	stop(process)
result["spoken"] = spoken
result["exists"] = {{name: appModuleHandler.doesAppModuleExist(name) for name in ("code", "audacity", "nvda")}}
""",
	)
	done.assertClean()
	assert done.value == {
		**{name: ["appModuleHandler", name, False] for name in names},
		"spoken": [],
		"exists": {"code": False, "audacity": False, "nvda": True},
	}


#: Starts itself again as often as its first argument says, each copy with the switch the command line
#: of a Chromium zygote holds, and writes each copy's process ID to the output they share.
ZYGOTES = """
import os, subprocess, sys, time

print(os.getpid(), flush=True)
remaining = int(sys.argv[1])
if remaining:
	subprocess.Popen([sys.executable, "-I", "-B", __file__, str(remaining - 1), "--type" + "=zygote"])
time.sleep(600)
"""


def test_aZygotesOwnHelperIsNotAProgram(tmp_path: Path):
	"""A sandboxed Chromium zygote forks a second zygote, whose parent is then no main process: only
	the program that started the first is one that NVDA may say cannot be read."""
	script = tmp_path / "zygotes.py"
	script.write_text(ZYGOTES, encoding="utf-8")
	main = subprocess.Popen(
		[sys.executable, "-I", "-B", str(script), "2"],
		stdin=subprocess.DEVNULL,
		stdout=subprocess.PIPE,
		text=True,
	)
	started = []
	try:
		started = [int(main.stdout.readline()) for _process in range(3)]
		# The one that asks must have started after them, as NVDA starts after the programs it names.
		time.sleep(0.1)
		done = harness.runChild(
			tmp_path,
			"""
from linuxPlatform.atspi import status
result = status._chromiumMainProcesses()
""",
		)
	finally:
		for processID in started or [main.pid]:
			os.kill(processID, signal.SIGKILL)
		main.wait()
	done.assertClean()
	assert [processID for processID in done.value if processID in started] == [main.pid]


#: Starts the program its environment names, with the arguments there, and waits, so that the program is
#: its child while its own command line holds none of them. The program's input is a pipe that closes
#: as this exits, which ends a shell reading it.
CARRIER_STARTER = """
import json, os, subprocess, time
subprocess.Popen(json.loads(os.environ["CARRIER"]), stdin=subprocess.PIPE)
time.sleep(60)
"""


def test_flatpaksSandboxIsNotAProgram(tmp_path: Path):
	"""Flatpak's bubblewrap carries the command line of the zygote it starts in the sandbox of an app
	such as Discord, and was started by the app's own bubblewrap or by flatpak-portal: neither may be
	named as a Chromium program that cannot be read, as both were for Discord. A zygote's own parent
	still is."""
	carriers = {}
	for name in ("bwrap", "chromium"):
		carriers[name] = str(tmp_path / name)
		shutil.copy(os.path.realpath(shutil.which("bash") or "/bin/bash"), carriers[name])
	(tmp_path / "starter.py").write_text(CARRIER_STARTER, encoding="utf-8")
	done = harness.runChild(
		tmp_path,
		START
		+ f"""
import json, os, sys, time
from linuxPlatform.atspi import status

# What is started here starts after NVDA, and only what started before NVDA is named, so NVDA is
# taken to have started later still.
_stat = status._stat
def startedLate(processID):
	fields = _stat(processID)
	if processID == "self":
		fields[status.STARTTIME_FIELD] = b"999999999999999"
	return fields
status._stat = startedLate

# The carrier the starter started, once it runs as the copy of bash it is.
def zygoteOf(starter):
	with open(f"/proc/{{starter.pid}}/task/{{starter.pid}}/children") as f:
		for child in f.read().split():
			if b"--type=zygote" in status._commandLine(child):
				return child
	return None

starters = {{}}
carriers = {carriers!r}
for name in ("bwrap", "chromium"):
	os.environ["CARRIER"] = json.dumps([carriers[name], "-c", "read -t 60", name, "--type=zygote"])
	starters[name] = start(sys.executable, {str(tmp_path / "starter.py")!r})
deadline = time.monotonic() + 30
while not all(zygoteOf(starter) for starter in starters.values()) and time.monotonic() < deadline:
	time.sleep(0.05)
found = status._chromiumMainProcesses()
result = {{name: [zygoteOf(starter) is not None, starter.pid in found] for name, starter in starters.items()}}
""",
	)
	done.assertClean()
	assert done.value == {"bwrap": [True, False], "chromium": [True, True]}


#: Starts a program that runs three threads besides its main one, as an app's main process does,
#: unlike the helpers beside it.
THREADED = """
import threading, time
for _thread in range(3):
	threading.Thread(target=time.sleep, args=(60,), daemon=True).start()
time.sleep(60)
"""
#: The systemd scope of a Flatpak app's instance, as its processes' cgroup.
DISCORD_SCOPE = "/user.slice/user-1000.slice/user@1000.service/app.slice/app-flatpak-com.discordapp.Discord-2469158399.scope"
TOOL_SCOPE = "/user.slice/user-1000.slice/user@1000.service/app.slice/app-flatpak-org.example.Tool-17.scope"


def test_flatpakAppIsFoundBehindItsProxy(tmp_path: Path):
	"""Discord's Flatpak: bubblewrap, the proxy, the shell running the launch script, a helper the
	script starts first, and Discord itself, in the order Flatpak starts them. Every object of Discord
	is the proxy's by the bus, which must not keep Discord from its app module."""
	programs = {
		name: copyAs(tmp_path, name) for name in ("bwrap", "xdg-dbus-proxy", "bash", "socat", "Discord")
	}
	(tmp_path / "toolmain.py").write_text(THREADED, encoding="utf-8")
	done = harness.runChild(
		tmp_path,
		START
		+ f"""
import os, sys, time
from linuxPlatform import processes
from linuxPlatform.atspi import handler
from linuxPlatform.atspi.client import Node
import appModuleHandler

cgroups = {str(tmp_path / "cgroup")!r}
scopes = {{}}

def inScope(scope, *processes_):
	os.makedirs(cgroups + scope, exist_ok=True)
	with open(cgroups + scope + "/cgroup.procs", "a") as f:
		for process in processes_:
			f.write(f"{{process.pid}}\\n")
			scopes[process.pid] = scope

started = {{}}
for name, path in {programs!r}.items():
	started[name] = start(path, "60", argv0="sleep")
	# Each a clock tick after the one before, as Flatpak's start one after another.
	time.sleep(0.02)
inScope({DISCORD_SCOPE!r}, *started.values())
proxy = started["xdg-dbus-proxy"].pid
discord = started["Discord"].pid

# A proxy that no Flatpak scope holds, run by something else.
stray = start({programs["xdg-dbus-proxy"]!r}, "60", argv0="sleep")
inScope("/user.slice/user-1000.slice/session-2.scope", stray)

# An app named for neither its ID nor what it calls itself, started by a shell beside a helper.
toolShell = start({programs["bash"]!r}, "60", argv0="sleep")
toolHelper = start({programs["socat"]!r}, "60", argv0="sleep")
toolMain = start(sys.executable, {str(tmp_path / "toolmain.py")!r})
toolProxy = start({programs["xdg-dbus-proxy"]!r}, "60", argv0="sleep")
inScope({TOOL_SCOPE!r}, toolShell, toolHelper, toolMain, toolProxy)

processes.cgroupRoot = cgroups
processes._cgroupOf = lambda processID: scopes.get(processID)

class Bus:
	def processID(self, node):
		return {{":1.7": proxy, ":1.8": discord, ":1.9": stray.pid}}[node.busName]

handler.client = lambda: Bus()
handler._applicationName = lambda busName: "Discord"

def name(processID):
	return appModuleHandler.getAppNameFromProcessID(processID) if processID else None

result = {{
	"by its name on the bus": name(processes.findFlatpakApp(proxy, "Discord")),
	"by its app ID": name(processes.findFlatpakApp(proxy)),
	"by its threads": name(processes.findFlatpakApp(toolProxy.pid, "tool window")),
	"not a proxy": processes.findFlatpakApp(discord, "Discord"),
	"a proxy outside Flatpak": processes.findFlatpakApp(stray.pid, "Discord"),
	"the handler's process": name(handler.processIDOf(Node(":1.7", "/org/a11y/atspi/accessible/root", None))),
	"the handler's process, again": handler.processIDOf(Node(":1.7", "/org/a11y/atspi/accessible/1", None)) == discord,
	"an app outside Flatpak": handler.processIDOf(Node(":1.8", "/org/a11y/atspi/accessible/root", None)) == discord,
	"the stray proxy": name(handler.processIDOf(Node(":1.9", "/org/a11y/atspi/accessible/root", None))),
}}
""",
	)
	done.assertClean()
	assert done.value == {
		"by its name on the bus": "discord",
		"by its app ID": "discord",
		"by its threads": "toolmain",
		"not a proxy": None,
		"a proxy outside Flatpak": None,
		"the handler's process": "discord",
		"the handler's process, again": True,
		"an app outside Flatpak": True,
		"the stray proxy": "xdg-dbus-proxy",
	}
