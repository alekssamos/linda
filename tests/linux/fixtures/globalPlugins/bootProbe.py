"""A global plugin for test_boot.py: once NVDA has started, it says one sentence.

LINDA_BOOT_PROBE turns it on and says what follows the sentence:
- "exit" asks NVDA to exit through core.triggerNVDAExit.
- "wait" leaves NVDA running until something signals it.
- "restart" restarts NVDA through core.restart, with the variable changed to "exit" for the copy
	that replaces it.
- "restartHangingInTerminate" does the same from a wx callback, as the add-on store's restart prompt
	does, and makes this plugin's terminate, which the restart calls, never return.
- "progressDialog" shows gui.IndeterminateProgressDialog, as the add-on store and Remote Access do
	while they wait, looks for the focus among NVDA's windows as reading them does, ends the dialog
	with its done(), says progressSentence once it is gone, and exits as "exit" does.
- "hangAtExit" changes a setting and leaves a thread running that NVDA's exit waits for after its
	main loop, and never ends it.
- "hangInTerminate" changes a setting and makes this plugin's terminate never return.
- "hangInC" changes a setting and makes the save of the configuration that NVDA's exit makes after
	its main loop never return, blocked in C code that holds the GIL, so that no Python code runs
	again in the process.
Each of the following changes a setting, opens one or more modal dialogs and says dialogSentence once
the innermost is open. Each call that showed a dialog logs the answer it got, as
"boot probe: NAME answered ANSWER".
- "messageBox" opens an error message box through gui.messageBox, which most of NVDA still uses.
- "question" does the same with a yes or no question, which has no answer to fall back on.
- "okCancel" does the same with OK and Cancel, the confirmation whose answer matters most.
- "alert" opens one through gui.message.MessageDialog.alert, which returns no answer.
- "confirm" opens one through gui.message.MessageDialog.confirm.
- "nativeMessageBox" opens wx.MessageBox, which wxGTK shows with GTK's own message dialog.
- "fileDialog" opens wx.FileDialog, which wxGTK shows with GTK's own file chooser.
- "nestedDialogs" opens a wx dialog, and another inside it.
- "dialogInWelcome" opens a wx dialog inside the welcome dialog of a first start.
- "reopening" opens wx.MessageBox again each time it is answered, for ever.
Those that wait, wait for something to signal NVDA, or with "+exit" appended ask NVDA to exit through
core.triggerNVDAExit once they are ready, from inside the innermost dialog where there is one.
Unset, the plugin does nothing, so that other tests which add this directory to globalPlugins
never notice it.
"""

import ctypes
import os
import threading
from collections.abc import Callable

import config
import core
import globalPluginHandler
import ui
import wx
from logHandler import log

ENVIRONMENT_VARIABLE = "LINDA_BOOT_PROBE"
dialogModes = (
	"messageBox",
	"question",
	"okCancel",
	"alert",
	"confirm",
	"nativeMessageBox",
	"fileDialog",
	"nestedDialogs",
	"dialogInWelcome",
	"reopening",
)
otherModes = (
	"exit",
	"wait",
	"restart",
	"restartHangingInTerminate",
	"progressDialog",
	"hangAtExit",
	"hangInTerminate",
	"hangInC",
)
#: test_boot.py looks for exactly these in the transcript.
sentence = "the boot probe has started"
dialogSentence = "the boot probe's dialog is open"
progressSentence = "the progress dialog is gone"
#: What dialog modes change before opening a dialog, so that a test can see the configuration saved.
#: Nothing the probe does types, so it changes nothing that is spoken.
changedSetting = ("keyboard", "speakTypedWords", 2)
#: Milliseconds between looks for the dialog the probe opened.
_POLL_INTERVAL = 50


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def __init__(self) -> None:
		super().__init__()
		self._mode = os.environ.get(ENVIRONMENT_VARIABLE) or None
		if self._mode is None:
			return
		self._mode, _, then = self._mode.partition("+")
		self._exitWhenOpen = then == "exit"
		if self._mode not in (*dialogModes, *otherModes) or then not in ("", "exit"):
			raise ValueError(
				f"{ENVIRONMENT_VARIABLE} is {self._mode!r}, not one of {dialogModes + otherModes}"
			)
		# postNvdaStartup holds its handlers weakly; globalPluginHandler keeps this plugin alive.
		core.postNvdaStartup.register(self._onNvdaStarted)

	def _onNvdaStarted(self) -> None:
		ui.message(sentence)
		if self._mode == "exit":
			core.triggerNVDAExit()
		elif self._mode == "restart":
			# The new copy inherits this environment.
			os.environ[ENVIRONMENT_VARIABLE] = "exit"
			core.restart()
		elif self._mode == "restartHangingInTerminate":
			os.environ[ENVIRONMENT_VARIABLE] = "exit"
			wx.CallAfter(core.restart)
		elif self._mode == "progressDialog":
			wx.CallAfter(self._progressDialog)
		elif self._mode in ("hangAtExit", "hangInTerminate", "hangInC"):
			self._changeSetting()
			if self._mode == "hangAtExit":
				threading.Thread(target=threading.Event().wait, name="bootProbeHang").start()
			elif self._mode == "hangInC":
				# A function of the module, which the extension point's weak reference keeps after this
				# plugin is terminated, which is before the save.
				config.post_configSave.register(_blockInCOnceOutOfTheMainLoop)
			if self._exitWhenOpen:
				core.triggerNVDAExit()
		elif self._mode in dialogModes:
			self._changeSetting()
			# Each of these returns only once its dialog is answered, so it runs after this handler.
			wx.CallAfter(getattr(self, f"_{self._mode}"))
		elif self._exitWhenOpen:
			core.triggerNVDAExit()

	def _progressDialog(self) -> None:
		import gui
		from linuxPlatform import ownGui

		dialog = gui.IndeterminateProgressDialog(gui.mainFrame, "Boot probe progress", "Waiting")

		def end() -> None:
			ownGui._focusAndItsParent()
			dialog.done()
			wx.CallLater(_POLL_INTERVAL, gone)

		def gone() -> None:
			if any(isinstance(w, gui.IndeterminateProgressDialog) for w in wx.GetTopLevelWindows()):
				wx.CallLater(_POLL_INTERVAL, gone)
				return
			ui.message(progressSentence)
			core.triggerNVDAExit()

		wx.CallLater(1500, end)

	def _changeSetting(self) -> None:
		section, key, value = changedSetting
		config.conf[section][key] = value

	def _answered(self, name: str, answer: int | None) -> None:
		log.info(f"boot probe: {name} answered {answer if answer is None else int(answer)}")

	def _whenOpen(self, isOpen: Callable[[], bool]) -> None:
		def opened() -> None:
			if self._exitWhenOpen:
				core.triggerNVDAExit()

		self._sayOnceOpen(isOpen, dialogSentence, opened)

	def _sayOnceOpen(
		self, isOpen: Callable[[], bool], text: str, then: Callable[[], None] = lambda: None
	) -> None:
		if isOpen():
			ui.message(text)
			then()
		else:
			wx.CallLater(_POLL_INTERVAL, self._sayOnceOpen, isOpen, text, then)

	def _messageBox(self, style: int = wx.OK | wx.ICON_ERROR) -> None:
		import gui.message

		# An error, as most of NVDA's message boxes are, which also plays the system's error sound.
		self._whenOpen(gui.message.isModalMessageBoxActive)
		self._answered(self._mode, gui.message.messageBox("Opened by the boot probe.", "Boot probe", style))

	def _question(self) -> None:
		self._messageBox(wx.YES_NO)

	def _okCancel(self) -> None:
		self._messageBox(wx.OK | wx.CANCEL)

	def _alert(self) -> None:
		import gui.message

		self._whenOpen(gui.message.isModalMessageBoxActive)
		self._answered(self._mode, gui.message.MessageDialog.alert("Opened by the boot probe.", "Boot probe"))

	def _confirm(self) -> None:
		import gui.message

		self._whenOpen(gui.message.isModalMessageBoxActive)
		self._answered(
			self._mode, gui.message.MessageDialog.confirm("Opened by the boot probe.", "Boot probe")
		)

	def _nativeMessageBox(self) -> None:
		import gui

		self._whenOpen(_isNativeDialogOpen)
		answer = wx.MessageBox("Opened by the boot probe.", "Boot probe", wx.OK | wx.CANCEL, gui.mainFrame)
		self._answered(self._mode, answer)

	def _reopening(self) -> None:
		import gui

		self._whenOpen(_isNativeDialogOpen)
		while True:
			wx.MessageBox("Opened by the boot probe again.", "Boot probe", wx.OK | wx.CANCEL, gui.mainFrame)

	def _fileDialog(self) -> None:
		import gui

		with wx.FileDialog(gui.mainFrame, "Opened by the boot probe") as dialog:
			self._whenOpen(_isNativeDialogOpen)
			self._answered(self._mode, dialog.ShowModal())

	def _nestedDialogs(self) -> None:
		import gui

		with wx.Dialog(gui.mainFrame, title="Outer boot probe dialog") as outer:
			wx.CallAfter(self._innerDialog, outer)
			self._answered("outer", outer.ShowModal())

	def _innerDialog(self, outer: wx.Dialog) -> None:
		with wx.Dialog(outer, title="Inner boot probe dialog") as inner:
			self._whenOpen(inner.IsModal)
			self._answered("inner", inner.ShowModal())

	def _dialogInWelcome(self) -> None:
		import gui.startupDialogs

		welcome = [
			w
			for w in wx.GetTopLevelWindows()
			if isinstance(w, gui.startupDialogs.WelcomeDialog) and w.IsModal()
		]
		if not welcome:
			wx.CallLater(_POLL_INTERVAL, self._dialogInWelcome)
			return
		self._innerDialog(welcome[0])

	def terminate(self) -> None:
		if self._mode in ("hangInTerminate", "restartHangingInTerminate"):
			threading.Event().wait()
		core.postNvdaStartup.unregister(self._onNvdaStarted)
		super().terminate()


def _isNativeDialogOpen() -> bool:
	import gi

	gi.require_version("Gtk", "3.0")
	from gi.repository import Gtk

	return isinstance(Gtk.grab_get_current(), Gtk.Dialog)


#: A default pthread mutex, which all zeroes is, and room to spare.
_mutex = ctypes.create_string_buffer(64)


def _blockInCOnceOutOfTheMainLoop() -> None:
	if wx.App.IsMainLoopRunning():
		return
	log.info("boot probe: blocking in C")
	# PyDLL keeps the GIL through the call. A default mutex locked again by its holder never returns.
	libc = ctypes.PyDLL(None)
	libc.pthread_mutex_lock(_mutex)
	libc.pthread_mutex_lock(_mutex)
