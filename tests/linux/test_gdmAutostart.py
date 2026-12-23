"""The GDM preference belongs to the machine and uses the installed administrator helper."""

from pathlib import Path

import harness


def test_preferenceChangesOnlyWhenRequested(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
from pathlib import Path
from linuxPlatform import gdmAutostart

marker = Path.cwd() / "enabled"
gdmAutostart._FLAG = marker
gdmAutostart.gdmHelper = "/usr/lib/linda-gdm/linda-set-gdm-autostart"
calls = []


def run(argv, *, check):
	assert check
	calls.append(argv)
	if argv[-1] == "enable":
		marker.touch()
	else:
		marker.unlink()


gdmAutostart.subprocess.run = run
assert not gdmAutostart.isEnabled()
gdmAutostart.setEnabled(False)
gdmAutostart.setEnabled(True)
assert gdmAutostart.isEnabled()
gdmAutostart.setEnabled(True)
gdmAutostart.setEnabled(False)
assert not gdmAutostart.isEnabled()
result = calls
""",
		prepare="none",
	)
	assert done.error is None, done.error
	assert done.value == [
		["pkexec", "--disable-internal-agent", "/usr/lib/linda-gdm/linda-set-gdm-autostart", "enable"],
		["pkexec", "--disable-internal-agent", "/usr/lib/linda-gdm/linda-set-gdm-autostart", "disable"],
	]


def test_greeterArguments(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
import os
import sys
import tempfile
from pathlib import Path
import linda
from linuxPlatform import displayServer, gdmAutostart, session
from argsParsing import getParser

result = []
for args, enabled in ((["say", "--gdm-greeter"], True), (["--gdm-greeter"], False)):
	sys.argv = ["linda", *args]
	gdmAutostart.isEnabled = lambda: enabled
	try:
		linda.main()
	except SystemExit as error:
		result.append(error.code)

session.isGreeter = lambda: True
displayServer.isWayland = lambda: True
os.environ.pop("XDG_RUNTIME_DIR", None)
try:
	linda._greeterArguments(gdm=True)
except SystemExit as error:
	result.append(error.code)

with tempfile.TemporaryDirectory() as runtime:
	os.environ["XDG_RUNTIME_DIR"] = runtime
	argv, configuration = linda._greeterArguments(gdm=True)
	options = getParser().parse_args(argv)
	result.extend((
		options.secure, options.minimal, options.disableAddons,
		Path(options.configPath).parent == Path(runtime),
		Path(options.configPath).stat().st_mode & 0o777,
		os.environ["LINDA_GDM_GREETER"],
	))
	configuration.cleanup()
""",
		prepare="appDir",
	)
	assert done.error is None, done.error
	assert done.value == [1, 0, 1, True, True, True, True, 0o700, "1"]


def test_greeterMasksEditableObjectsAndDiscardsTextChangeData(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
from types import SimpleNamespace
import api  # Initialize NVDAObjects through its normal import order.
import core
from controlTypes import Role, State
from linuxPlatform import session
from linuxPlatform.atspi import handler
from linuxPlatform.atspi.client import Node
from NVDAObjects.AtSpi import AtSpi

core.requestPump = lambda **kwargs: None
handler._isPasswordText = lambda source: False
node = Node(":1.5", "/field", None)
field = SimpleNamespace(
	role=Role.EDITABLETEXT, atspiRole="text", atspiStates={"editable"}, atspiAttributes={},
)
result = []
for greeter in (True, False):
	session.isGdmGreeter = lambda: greeter
	handler._onEvent("object:text-changed:insert", node, 0, 1, "x")
	result.append([State.PROTECTED in AtSpi._get_states(field), handler._queue.pop()[-1]])
field.atspiRole = "password text"
result.append(State.PROTECTED in AtSpi._get_states(field))
""",
	)
	assert done.error is None, done.error
	assert done.value == [[True, None], [False, "x"], True]


def test_greeterRestartsAfterCrashAndReactivation(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
from types import SimpleNamespace
from linuxPlatform import gdmSupervisor as gdm

events = []
scheduled = []
active = True


class Reader:
	def wait_async(self, cancellable, callback):
		self.callback = callback

	def wait_finish(self, result):
		pass

	def send_signal(self, number):
		events.append("stop")


def schedule(delay, callback, *args):
	scheduled.append((callback, args))
	return len(scheduled)


def spawn(*args):
	events.append("start")
	return Reader()


gdm.GLib = SimpleNamespace(
	MainLoop=lambda: None, timeout_add=schedule, timeout_add_seconds=schedule, SOURCE_REMOVE=False,
)
gdm.Gio = SimpleNamespace(Subprocess=SimpleNamespace(new=spawn), SubprocessFlags=SimpleNamespace(NONE=0))
gdm.gdmAutostart.isEnabled = lambda: True
gdm._property = lambda session, property: active
supervisor = gdm.Supervisor(SimpleNamespace(get_name_owner=lambda: "logind"), ["reader"])
supervisor.update()
supervisor.update()
supervisor.reader.callback(supervisor.reader, None)
callback, args = scheduled.pop()
callback(*args)
active = False
supervisor.update()
supervisor.reader.callback(supervisor.reader, None)
callback, args = scheduled.pop()
callback(*args)
active = True
supervisor.update()
# Switch back before the old reader finishes exiting. Its kill timer must leave the new one alone.
active = False
supervisor.update()
oldReader = supervisor.reader
active = True
supervisor.update()
oldReader.callback(oldReader, None)
callback, args = scheduled.pop()
callback(*args)
result = events
""",
		prepare="appDir",
	)
	assert done.error is None, done.error
	assert done.value == ["start", "start", "stop", "start", "stop", "start"]


def test_greeterBacksOffAfterRepeatedFailuresButResumesImmediately(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
from types import SimpleNamespace
from linuxPlatform import gdmSupervisor as gdm

active = True
now = 0
timers = {}
delays = []


def schedule(delay, callback):
	delays.append(delay)
	timers[len(delays)] = callback
	return len(delays)


def spawn(*args):
	return SimpleNamespace(wait_async=lambda *a: None, wait_finish=lambda *a: None)


gdm.GLib = SimpleNamespace(
	MainLoop=lambda: None, timeout_add=schedule, source_remove=timers.pop, SOURCE_REMOVE=False,
)
gdm.Gio = SimpleNamespace(Subprocess=SimpleNamespace(new=spawn), SubprocessFlags=SimpleNamespace(NONE=0))
gdm.monotonic = lambda: now
gdm.gdmAutostart.isEnabled = lambda: True
gdm._property = lambda session, property: active
supervisor = gdm.Supervisor(SimpleNamespace(get_name_owner=lambda: "logind"), ["reader"])
supervisor.update()
for _ in range(7):
	supervisor._readerExited(supervisor.reader, None)
	now += delays[-1] / 1000
	timers.pop(supervisor.retry)()

# A crash after a long, working session gets the short initial delay again.
now += 120
supervisor._readerExited(supervisor.reader, None)
timers.pop(supervisor.retry)()
supervisor._readerExited(supervisor.reader, None)
active = False
supervisor.update()
active = True
supervisor.update()
result = [delays, bool(timers), supervisor.reader is not None]
""",
		prepare="appDir",
	)
	assert done.error is None, done.error
	delays, pending, reading = done.value
	assert delays == [2000, 4000, 8000, 16000, 30000, 30000, 30000, 2000, 4000]
	assert reading and not pending


def test_cancelledAuthorizationKeepsOtherSettings(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
from subprocess import CalledProcessError
from types import SimpleNamespace
import api  # Initialize NVDAObjects before the GUI modules.
import config
from gui import settingsDialogs
from linuxPlatform import gdmAutostart
import systemUtils
import wx


def cancel(*args):
	raise CalledProcessError(126, ["pkexec"])


messages = []
checkbox = SimpleNamespace(checked=False)
checkbox.IsChecked = lambda: checkbox.checked
checkbox.SetValue = lambda value: setattr(checkbox, "checked", value)
checkbox.GetLabelText = lambda: "Start Linda at the GNOME login screen"
enabled = SimpleNamespace(IsEnabled=lambda: False)
panel = SimpleNamespace(
	startAtGdmCheckBox=checkbox,
	languageList=SimpleNamespace(GetSelection=lambda: 0),
	languageNames=[("Windows", "User default")],
	saveOnExitCheckBox=SimpleNamespace(IsChecked=lambda: True),
	askToExitCheckBox=SimpleNamespace(IsChecked=lambda: True),
	playStartAndExitSoundsCheckBox=SimpleNamespace(IsChecked=lambda: False),
	startAfterLogonCheckBox=enabled,
)
gdmAutostart.isEnabled = lambda: True
systemUtils.ExecAndPump = cancel
wx.GetTopLevelParent = lambda panel: SimpleNamespace(Disable=lambda: None, Enable=lambda: None)
wx.CallAfter = lambda function, *args: messages.append(args)
settingsDialogs.languageHandler.isLanguageForced = lambda: True
settingsDialogs.GeneralSettingsPanel.onSave(panel)
result = [checkbox.checked, config.conf["general"]["playStartAndExitSounds"], len(messages)]
""",
	)
	assert done.error is None, done.error
	assert done.value == [True, False, 1]


def test_greeterFocusInterruptsSpeechWithinTheSameWindow(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
from types import SimpleNamespace
import eventHandler
from linuxPlatform import session

previous = SimpleNamespace(treeInterceptor=None, name="previous")
nextControl = SimpleNamespace(treeInterceptor=None, name="next")
ancestor = SimpleNamespace(name="panel")
foreground = SimpleNamespace(name="window")
calls = []

eventHandler.objectBelowLockScreenAndWindowsIsLocked = lambda obj, shouldLog: False
eventHandler.api.getFocusObject = lambda: previous
eventHandler.api.setFocusObject = lambda obj: True
eventHandler.api.getDesktopObject = lambda: SimpleNamespace(objectInForeground=lambda: foreground)
eventHandler.api.setForegroundObject = lambda obj: True
eventHandler.api.getFocusAncestors = lambda: [None] * eventHandler.api.getFocusDifferenceLevel() + [ancestor]
eventHandler.speech.manager._shouldCancelExpiredFocusEvents = lambda: False
eventHandler.speech.cancelSpeech = lambda: calls.append("cancelSpeech")
eventHandler.executeEvent = lambda event, obj: calls.append(f"{event}:{obj.name}")

result = []
for greeter, target, level, sleepMode in (
	(True, nextControl, 2, False),
	(False, nextControl, 2, False),
	(True, previous, 2, False),
	(True, nextControl, 1, False),
	(True, nextControl, 2, True),
):
	session.isGdmGreeter = lambda: greeter
	eventHandler.api.getFocusDifferenceLevel = lambda: level
	calls.clear()
	assert eventHandler.doPreGainFocus(target, sleepMode=sleepMode)
	result.append(list(calls))
""",
	)
	done.assertClean()
	assert done.value == [
		["cancelSpeech", "focusEntered:panel"],
		["focusEntered:panel"],
		["focusEntered:panel"],
		["foreground:window", "focusEntered:panel"],
		[],
	]


def test_supervisedGreeterHasNoUserProfileOrKeyboardCapture(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
import os
import sys
import tempfile
from pathlib import Path
import linda
from argsParsing import getParser
from linuxPlatform import displayServer, inputHook, keys, session

sys.argv = ["linda", "--session-greeter", "--config-path", "/tmp/unused"]
try:
	linda.main()
except SystemExit as error:
	assert error.code == 1
else:
	raise AssertionError("accepted another option alongside --session-greeter")

def refused(code):
	try:
		linda._greeterArguments(gdm=False)
	except SystemExit as error:
		assert error.code == code
	else:
		raise AssertionError("accepted invalid greeter session")

session.isGreeter = lambda: False
refused(0)
session.isGreeter = lambda: True
displayServer.kind = lambda: "none"
refused(1)
displayServer.kind = lambda: "x11"
original = os.geteuid
os.geteuid = lambda: 0
refused(1)
os.geteuid = original
with tempfile.TemporaryDirectory() as runtime:
	os.environ["XDG_RUNTIME_DIR"] = runtime
	os.chmod(runtime, 0o755)
	refused(1)
	os.chmod(runtime, 0o700)
	argv, configuration = linda._greeterArguments(gdm=False)
	options = getParser().parse_args(argv)
	assert session.isRestrictedGreeter() and not session.isGdmGreeter()
	def unexpected(*args):
		raise AssertionError("attempted to create an input source")
	keys.createSource = unexpected
	inputHook._startSource()
	profile = Path(options.configPath)
	assert profile.parent == Path(runtime)
	assert profile.stat().st_mode & 0o777 == 0o700
	assert not list(profile.iterdir())
	configuration.cleanup()
	result = [options.secure, options.minimal, options.disableAddons, profile.exists()]
""",
		prepare="appDir",
	)
	assert done.error is None, done.error
	assert done.value == [True, True, True, False]
