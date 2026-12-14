"""What the key tests share, so that no test file imports another: Linda's settings for a test, the
keyboard layouts with their NVDA keys, the GTK fixture with its text field focused and NVDA started
beside it, what that field holds, and the rig display's own keyboard to type on as a person does.
"""

import time
from pathlib import Path

import desktopSession
import harness
from desktopSession import DesktopSession
from keydStandIn import _DeviceFakeInput
from Xlib import XK, display
from Xlib.ext import xinput

#: Seconds NVDA has to start and speak the focus.
STARTUP_TIMEOUT = 60.0
#: What the fixture's text field holds at the start, all of it selected once Tab reaches it.
ENTRY_TEXT = "Alice"


def configText(layout: str, nvdaKey: int) -> str:
	return "\n".join(
		(
			"schemaVersion = 25",
			"[general]",
			"\tlanguage = en",
			"\tplayStartAndExitSounds = False",
			"\tshowWelcomeDialogAtStartup = False",
			"[speech]",
			"\tsynth = transcript",
			"[braille]",
			"\tdisplay = noBraille",
			"[keyboard]",
			f"\tkeyboardLayout = {layout}",
			f"\tNVDAModifierKeys = {nvdaKey}",
			"[featureFlag]",
			"\tplayErrorSound = 2",
			"[addonStore]",
			"\tautomaticUpdates = disabled",
			"\tbaseServerURL = http://127.0.0.1:1",
			"",
		),
	)


#: (keyboard layout, NVDAModifierKeys, the NVDA key as xdotool names it).
LAYOUTS = {
	"desktop": ("desktop", 6, "Insert"),
	"laptop": ("laptop", 1, "Caps_Lock"),
}


class KeySession:
	"""The GTK fixture with its text field focused, and NVDA started beside it."""

	def __init__(self, desktop: DesktopSession, tmpPath: Path, layoutName: str, env: dict | None = None):
		self.desktop = desktop
		self.layout, nvdaKey, self.nvda = LAYOUTS[layoutName]
		config = tmpPath / "nvda.ini"
		config.write_text(configText(self.layout, nvdaKey))
		desktop.startApp(desktop.fixture("gtkFixture"), title="Fixture window")
		desktop.startNVDA(config, env=env)
		desktop.expect("Fixture window", since=0, timeout=STARTUP_TIMEOUT)
		mark = desktop.mark()
		desktop.press("Tab", "Tab", "Tab", "Tab")
		desktop.expect("Name: edit\N{HORIZONTAL ELLIPSIS}", since=mark)
		assert entryState() == (ENTRY_TEXT, len(ENTRY_TEXT))

	def chord(self, key: str) -> str:
		return f"{self.nvda}+{key}"

	def quit(self) -> harness.Launch:
		launch = self.desktop.nvda
		launch.process.terminate()
		launch.waitForExit(20)
		return launch


def entryState() -> tuple[str, int]:
	"""The text of the fixture's text field and where its caret is, read through AT-SPI."""
	Atspi = desktopSession._atspi()
	desktop = Atspi.get_desktop(0)
	for appIndex in range(desktop.get_child_count()):
		app = desktop.get_child_at_index(appIndex)
		for index in range(app.get_child_count() if app else 0):
			window = app.get_child_at_index(index)
			if window is not None and window.get_name() == "Fixture window":
				entry = _findEntry(window, Atspi)
				assert entry is not None, "the fixture has no text field"
				return Atspi.Text.get_text(entry, 0, -1), Atspi.Text.get_caret_offset(entry)
	raise AssertionError("no fixture window")


def _findEntry(node, Atspi):
	if node.get_role_name() == "text" and node.get_state_set().contains(Atspi.StateType.EDITABLE):
		return node
	for index in range(node.get_child_count()):
		child = node.get_child_at_index(index)
		if child is not None and (found := _findEntry(child, Atspi)) is not None:
			return found
	return None


#: xdotool's names for the modifiers, as X names their left keys.
MODIFIER_KEYS = {"control": "Control_L", "shift": "Shift_L", "alt": "Alt_L", "super": "Super_L"}
#: Seconds a person holds a key, and leaves between the keys of a chord.
HOLD = 0.1
GAP = 0.03


class Keyboard:
	"""Keys typed on the rig display's own keyboard, as a person's keyboard types them.

	xdotool types through XTEST's device, which NVDA sends its own keys through too, so NVDA can let go
	of a key xdotool holds. A person's keyboard is a device of its own: the X server then drops a
	press NVDA sends of a key that keyboard holds, as a key is held while NVDA decides on it. This
	types on the X server's own keyboard device instead, through XTEST's request for device events.
	"""

	def __init__(self) -> None:
		self._display = display.Display()
		devices = self._display.xinput_query_device(xinput.AllDevices).devices
		self._device = next(
			device.deviceid
			for device in devices
			if device.use == xinput.SlaveKeyboard and "XTEST" not in str(device.name)
		)
		self._firstEvent = self._display.query_extension("XInputExtension").first_event
		self._xtest = self._display.query_extension("XTEST").major_opcode

	def _send(self, key: str, down: bool) -> None:
		keysym = XK.string_to_keysym(MODIFIER_KEYS.get(key, key))
		keycode = self._display.keysym_to_keycode(keysym)
		assert keycode, f"no key on the rig's keyboard is {key}"
		_DeviceFakeInput(
			display=self._display.display,
			opcode=self._xtest,
			# DeviceKeyPress and DeviceKeyRelease, as XInput numbers them.
			eventType=self._firstEvent + (1 if down else 2),
			detail=keycode,
			time=0,
			root=0,
			x=0,
			y=0,
			deviceid=self._device,
		)
		self._display.sync()

	def down(self, key: str) -> None:
		self._send(key, True)
		time.sleep(GAP)

	def up(self, key: str) -> None:
		self._send(key, False)
		time.sleep(GAP)

	def press(self, *chords: str, hold: float = HOLD) -> None:
		"""Press each chord in turn, as xdotool names them: its keys down in order, held, then up."""
		for chord in chords:
			keys = chord.split("+")
			for key in keys:
				self.down(key)
			time.sleep(hold)
			for key in reversed(keys):
				self.up(key)

	def type(self, text: str) -> None:
		self.press(*text)

	def close(self) -> None:
		self._display.close()


def waitForEntry(text: str, timeout: float = 3) -> None:
	deadline = time.monotonic() + timeout
	while (found := entryState()[0]) != text:
		assert time.monotonic() < deadline, f"the field holds {found!r}, not {text!r}"
		time.sleep(0.05)
