# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2017-2025 NV Access Limited, James Teh, Leonard de Ruijter, Cyrille Bougot, Cary-rowen, hwf1324
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.

"""User interface for content recognition.
This module provides functionality to capture an image from the screen
for the current navigator object, pass it to a content recognizer for recognition
and present the result to the user so they can read it with cursor keys, etc.
NVDA scripts or GUI call the L{recognizeNavigatorObject} function with the recognizer they wish to use.
"""

import ctypes  # noqa: I001
import threading
from typing import TYPE_CHECKING
import api
import ui
from linuxPlatform import screenBitmap
import NVDAObjects
from NVDAObjects.behaviors import LiveText
import controlTypes
import browseMode
import cursorManager
import eventHandler
import exceptions
import textInfos
from locationHelper import RectLTWH
from logHandler import log
from speech import sayAll
import queueHandler
import core
from scriptHandler import script
from . import RecogImageInfo, ContentRecognizer, RecognitionResult, onRecognizeResultCallbackT

if TYPE_CHECKING:
	import inputCore


def _shouldBlockScreenCurtainEnable(focusObj: NVDAObjects.NVDAObject) -> bool:
	"""Return whether enabling Screen Curtain should be blocked for an active recognition result."""
	# Capture reads the screen as X has it even with the gamma curtain on.
	return False


def _captureImage(imageInfo: RecogImageInfo) -> ctypes.Array:
	sb = screenBitmap.ScreenBitmap(imageInfo.recogWidth, imageInfo.recogHeight)
	return sb.capturePixels(
		imageInfo.screenLeft,
		imageInfo.screenTop,
		imageInfo.screenWidth,
		imageInfo.screenHeight,
	)


class RecogResultNVDAObject(cursorManager.CursorManager, NVDAObjects.NVDAObject):
	"""Fake NVDAObject used to present a recognition result in a cursor manager.
	This allows the user to read the result with cursor keys, etc.
	Pressing enter will activate (e.g. click) the text at the cursor.
	Pressing escape dismisses the recognition result.
	"""

	role = controlTypes.Role.DOCUMENT
	# Translators: The title of the document used to present the result of content recognition.
	name = _("Result")
	treeInterceptor = None

	def _get_isInForeground(self) -> bool:
		# Activating text clicks on the screen, which holds only while the recognized window is in front.
		return self.parent.isInForeground

	def __init__(self, result=None, obj=None):
		self.parent = parent = api.getFocusObject()
		self.processID = parent.processID
		self._shouldSayAllOnFirstFocus = False
		self.result = result
		if result:
			self._selection = self.makeTextInfo(textInfos.POSITION_FIRST)
		super().__init__()

	def makeTextInfo(self, position):
		# Maintain our own fake selection/caret.
		if position == textInfos.POSITION_SELECTION:
			ti = self._selection.copy()
		elif position == textInfos.POSITION_CARET:
			ti = self._selection.copy()
			ti.collapse()
		else:
			ti = self.result.makeTextInfo(self, position)
		return ti

	def setFocus(self):
		ti = self.parent.treeInterceptor
		if isinstance(ti, browseMode.BrowseModeDocumentTreeInterceptor):
			# Normally, when entering browse mode from a descendant (e.g. dialog),
			# we want the cursor to move to the focus (#3145).
			# However, we don't want this for recognition results, as these aren't focusable.
			ti._enteringFromOutside = True
		# This might get called from a background thread and all NVDA events must run in the main thread.
		eventHandler.queueEvent("gainFocus", self)

	def _get_hasFocus(self) -> bool:
		return self is api.getFocusObject()

	def script_activatePosition(self, gesture):
		try:
			self._selection.activate()
		except NotImplementedError:
			log.debugWarning("Result TextInfo does not implement activate")

	# Translators: Describes a command.
	script_activatePosition.__doc__ = _("Activates the text at the cursor if possible")

	def script_exit(self, gesture):
		eventHandler.executeEvent("gainFocus", self.parent)

	# Translators: Describes a command.
	script_exit.__doc__ = _("Dismiss the recognition result")

	# The find commands are tricky to support because they pop up dialogs.
	# This moves the focus, so we lose our fake focus.
	# See https://github.com/nvaccess/nvda/pull/7361#issuecomment-314698991
	def script_find(self, gesture):
		# Translators: Reported when a user tries to use a find command when it isn't supported.
		ui.message(_("Not supported in this document"))

	def script_findNext(self, gesture):
		# Translators: Reported when a user tries to use a find command when it isn't supported.
		ui.message(_("Not supported in this document"))

	def script_findPrevious(self, gesture):
		# Translators: Reported when a user tries to use a find command when it isn't supported.
		ui.message(_("Not supported in this document"))

	__gestures = {  # noqa: RUF012
		"kb:enter": "activatePosition",
		"kb:space": "activatePosition",
		"kb:escape": "exit",
	}


class RefreshableRecogResultNVDAObject(RecogResultNVDAObject, LiveText):
	"""NVDA Object that itself is responsible for fetching the recognizition result.
	It is also able to refresh the result at intervals or on demand when the recognizer supports it.
	"""

	def __init__(
		self,
		recognizer: ContentRecognizer,
		imageInfo: RecogImageInfo,
		obj: NVDAObjects.NVDAObject | None = None,
	):
		self.recognizer = recognizer
		self.imageInfo = imageInfo
		self._captureLock = threading.Lock()
		#: Identifies the capture that may still go on to recognition; None after a cancel.
		self._captureToken: object | None = None
		super().__init__(result=None, obj=obj)
		LiveText.initOverlayClass(self)

	def _recognize(self, onResult: onRecognizeResultCallbackT):
		if self.result and not self.hasFocus:
			# We've already recognized once, so we did have focus, but we don't any
			# more. This means the user dismissed the recognition result, so we
			# shouldn't recognize again.
			return
		# Reading and scaling a large image takes time that NVDA's main thread must not spend.
		with self._captureLock:
			self._captureToken = token = object()
		threading.Thread(
			target=self._captureAndRecognize,
			args=(token, onResult),
			name="contentRecogCapture",
			daemon=True,
		).start()

	def _captureAndRecognize(self, token: object, onResult: onRecognizeResultCallbackT):
		try:
			pixels = _captureImage(self.imageInfo)
		# Whatever goes wrong must reach onResult, or the recognition never ends.
		except Exception as e:  # noqa: BLE001
			with self._captureLock:
				cancelled = token is not self._captureToken
			if not cancelled:
				onResult(e)
			return
		with self._captureLock:
			# Cancelled while the image was being read: nothing is to be recognized, or reported.
			if token is not self._captureToken:
				return
			self.recognizer.recognize(pixels, self.imageInfo, onResult)

	def cancel(self):
		"""Cancel the recognition in progress, whether it is reading the image or recognizing it."""
		with self._captureLock:
			self._captureToken = None
			self.recognizer.cancel()

	def _onFirstResult(self, result: RecognitionResult | Exception):
		global _activeRecog
		_activeRecog = None
		# This might get called from a background thread, so any UI calls must be queued to the main thread.
		if isinstance(result, Exception):
			log.error(f"Recognition failed: {result}")
			queueHandler.queueFunction(
				queueHandler.eventQueue,
				ui.message,
				# Translators: Reported when recognition (e.g. OCR) fails.
				_("Recognition failed"),
			)
			return
		self.result = result
		self._selection = self.makeTextInfo(textInfos.POSITION_FIRST)
		# This method queues an event to the main thread.
		self.setFocus()
		if self.recognizer.autoSayAllOnResult:
			self._shouldSayAllOnFirstFocus = True
		if self.recognizer.allowAutoRefresh:
			self._scheduleRecognize()

	def _scheduleRecognize(self):
		core.callLater(self.recognizer.autoRefreshInterval, self._recognize, self._onResult)

	@script(
		# Translators: Describes a command.
		description=_("Refresh the recognition result"),
		gesture="kb:NVDA+f5",
	)
	def script_refreshBuffer(self, gesture: "inputCore.InputGesture") -> None:
		if self.recognizer.allowAutoRefresh:
			# Translators: Reported when a manual update of a content recognition result (e.g. OCR result) is
			# requested, but the content is already updated automatically.
			ui.message(_("The result of content recognition is already automatically updated"))
			return
		core.callLater(0, self._recognize, self._onResult)

	def _onResult(self, result: RecognitionResult | Exception):
		if not self.hasFocus:
			# The user has dismissed the recognition result.
			return
		if isinstance(result, Exception):
			log.error(f"Refresh recognition failed: {result}")
			queueHandler.queueFunction(
				queueHandler.eventQueue,
				ui.message,
				# Translators: Reported when recognition (e.g. OCR) fails during automatic refresh.
				_("Refresh of recognition result failed"),
			)
			self.stopMonitoring()
			return
		self.result = result
		# The current selection refers to the old result. We need to refresh that,
		# but try to keep the same cursor position.
		self.selection = self.makeTextInfo(self._selection.bookmark)
		# Tell LiveText that our text has changed.
		self.event_textChange()
		if self.recognizer.allowAutoRefresh:
			self._scheduleRecognize()

	def event_gainFocus(self):
		super().event_gainFocus()
		if self._shouldSayAllOnFirstFocus:
			self._shouldSayAllOnFirstFocus = False
			sayAll.SayAllHandler.readText(sayAll.CURSOR.CARET)
		if self.recognizer.allowAutoRefresh:
			# Make LiveText watch for and report new text.
			self.startMonitoring()

	def event_loseFocus(self):
		# note: If monitoring has not been started, this will have no effect.
		self.stopMonitoring()
		super().event_loseFocus()

	def start(self):
		self._recognize(self._onFirstResult)


class WaylandRecogResult(RefreshableRecogResultNVDAObject):
	"""Present a one-shot Wayland capture using the existing recognizer."""

	def __init__(self, recognizer, capture, validateTarget, *, desktop=False):
		self._capture = capture
		self._validateTarget = validateTarget
		self._cancelled = threading.Event()
		self._desktopCapture = desktop
		self._captureComplete = False
		super().__init__(recognizer, None)

	def cancel(self):
		self._cancelled.set()
		super().cancel()

	def event_loseFocus(self):
		self.cancel()
		super().event_loseFocus()

	def script_activatePosition(self, gesture):
		# Translators: Reported when activating OCR text on Wayland.
		ui.message(_("Activating recognized text is not yet supported on Wayland"))

	script_activatePosition.__doc__ = RecogResultNVDAObject.script_activatePosition.__doc__

	def script_refreshBuffer(self, gesture):
		# Translators: Reported when refreshing a Wayland OCR result.
		ui.message(_("Dismiss the result and start recognition again to refresh"))

	def start(self):
		threading.Thread(
			target=self._captureWayland,
			name="waylandOCRCapture",
			daemon=True,
		).start()

	def _scheduleRecognize(self):
		# Portal authorization is deliberately limited to a single capture.
		pass

	def _recognize(self, onResult):
		# Never fall back to the X11 refresh implementation.
		pass

	def startMonitoring(self):
		# Automatic refresh is not supported for this result.
		pass

	def _captureWayland(self):
		import wx

		try:
			image = self._capture(self._cancelled)
			width, height = image.GetWidth(), image.GetHeight()
			factor = self.recognizer.getResizeFactor(width, height)
			if int(width * factor) * int(height * factor) > 16_000_000:
				factor = 1
			info = RecogImageInfo(0, 0, width, height, factor)
			if (width, height) != (info.recogWidth, info.recogHeight):
				image = image.Scale(
					info.recogWidth,
					info.recogHeight,
					wx.IMAGE_QUALITY_BICUBIC,
				)
			rgb = image.GetData()
			data = bytearray(info.recogWidth * info.recogHeight * 4)
			for channel in range(3):
				data[2 - channel :: 4] = rgb[channel::3]
			pixels = ((screenBitmap.PixelQuad * info.recogWidth) * info.recogHeight).from_buffer_copy(data)
		except Exception as error:  # noqa: BLE001
			queueHandler.queueFunction(queueHandler.eventQueue, self._deliverResult, error)
			return
		queueHandler.queueFunction(queueHandler.eventQueue, self._recognizeCapture, pixels, info)

	def _targetIsCurrent(self):
		from linuxPlatform import sessionLock

		if _activeRecog is not self or self._cancelled.is_set() or sessionLock.isLocked():
			return False

		# The portal's permission dialog may temporarily take focus.
		if self._desktopCapture and not self._captureComplete:
			return True

		try:
			return api.getFocusObject() is self.parent and self._validateTarget()
		except (RuntimeError, LookupError, exceptions.CallCancelled):
			return False

	def _recognizeCapture(self, pixels, info):
		if not self._targetIsCurrent():
			self._discard()
			return
		if self._desktopCapture:
			# Once authorization and capture finish, retain the current
			# focus and reject subsequent focus changes during recognition.
			parent = api.getFocusObject()
			if parent is None or isinstance(parent, RecogResultNVDAObject):
				self._discard()
				return
			self.parent = parent
			self.processID = parent.processID
		self._captureComplete = True
		self.imageInfo = info
		try:
			self.recognizer.recognize(
				pixels,
				info,
				lambda result: queueHandler.queueFunction(
					queueHandler.eventQueue, self._deliverResult, result
				),
			)
		except Exception as error:  # noqa: BLE001
			self._deliverResult(error)

	def _discard(self):
		global _activeRecog
		self.cancel()
		if _activeRecog is self:
			_activeRecog = None

	def _deliverResult(self, result):
		global _activeRecog
		from linuxPlatform.portalScreenCast import (
			CaptureAuthorizationError,
			CaptureDependencyError,
			CaptureFrameTimeout,
		)

		if not self._targetIsCurrent():
			self._discard()
			return
		if isinstance(result, CaptureDependencyError):
			_activeRecog = None
			log.error(f"Wayland capture unavailable: {result}")
			# Translators: Reported when portal OCR dependencies are missing.
			ui.message(
				_("Screen capture requires GStreamer, its introspection bindings and PipeWire support")
			)
			return
		if isinstance(result, CaptureAuthorizationError):
			_activeRecog = None
			ui.message(_("Screen capture permission denied or cancelled"))
			return
		if isinstance(result, CaptureFrameTimeout):
			_activeRecog = None
			# Translators: The Wayland portal approved screen sharing but sent no image for OCR.
			ui.message(_("The screen sharing portal did not send an image. Try again."))
			return
		self._onFirstResult(result)


#: Keeps track of the recognition in progress, if any.
_activeRecog = None
# Register the fake NVDA object class.
api.fakeNVDAObjectClasses.add(RecogResultNVDAObject)


def recognizeNavigatorObject(recognizer: ContentRecognizer):
	"""User interface function to recognize content in the navigator object.
	This should be called from a script or in response to a GUI action.
	@param recognizer: The content recognizer to use.
	"""
	global _activeRecog
	if isinstance(api.getFocusObject(), RecogResultNVDAObject):
		# Translators: Reported when content recognition (e.g. OCR) is attempted,
		# but the user is already reading a content recognition result.
		ui.message(_("Already in a content recognition result"))
		return
	nav = api.getNavigatorObject()
	if not recognizer.validateObject(nav):
		return
	# Translators: Reported when content recognition (e.g. OCR) is attempted,
	# but the content is not visible.
	notVisibleMsg = _("Content is not visible")
	location = nav.location
	if not location:
		ui.message(notVisibleMsg)
		return
	if not recognizer.validateCaptureBounds(location):
		return
	try:
		# A scrolling document can be much larger than the screen. Clip before allocating
		# the capture and use the same origin when mapping recognized words back to it.
		visible = RectLTWH(*location).intersection(RectLTWH(*api.getDesktopObject().location))
		imgInfo = RecogImageInfo.createFromRecognizer(*visible, recognizer)
	except (TypeError, ValueError):
		ui.message(notVisibleMsg)
		return
	if _activeRecog:
		_activeRecog.cancel()
	# Translators: Reporting when content recognition (e.g. OCR) begins.
	ui.message(_("Recognizing"))
	_activeRecog = RefreshableRecogResultNVDAObject(recognizer=recognizer, imageInfo=imgInfo)
	_activeRecog.start()


def _waylandObjectGeometry(obj):
	"""Resolve and validate object geometry on the main thread."""
	from NVDAObjects.AtSpi import WindowRect

	try:
		foreground = api.getForegroundObject()
		if foreground is None or obj is None:
			return None

		location = obj.location
		windowLocation = foreground.location

		if not isinstance(location, WindowRect) or not isinstance(windowLocation, WindowRect):
			return None

		window = location.window
		if window is None or window != windowLocation.window:
			return None

		if obj.processID != foreground.processID:
			return None

		if controlTypes.State.INVISIBLE in obj.states or controlTypes.State.OFFSCREEN in obj.states:
			return None

		wx, wy, ww, wh = windowLocation
		x, y, width, height = location

		if min(ww, wh, width, height) <= 0:
			return None

		if not (wx <= x < x + width <= wx + ww and wy <= y < y + height <= wy + wh):
			return None

		caption = foreground.name
		if not caption or foreground.processID <= 0:
			return None

		return window, tuple(windowLocation), tuple(location), foreground.processID, caption
	except (RuntimeError, ValueError, TypeError, LookupError, exceptions.CallCancelled):
		return None


def recognizeWayland(recognizer, *, desktop=False, foreground=False):
	"""Start recognition using a Wayland capture backend."""
	global _activeRecog
	from linuxPlatform import displayServer, sessionLock

	if sessionLock.isLocked():
		ui.message(_("Recognition unavailable while the session is locked"))
		return

	if isinstance(api.getFocusObject(), RecogResultNVDAObject):
		ui.message(_("Already in a content recognition result"))
		return

	if _activeRecog is not None:
		_activeRecog.cancel()
		_activeRecog = None
		ui.message(_("Recognition cancelled"))
		return

	if desktop:
		from linuxPlatform import portalScreenCast

		capture = portalScreenCast.captureDesktop

		def validateTarget():
			return True
	else:
		if displayServer.compositor() != "kde":
			ui.message(_("Navigator object OCR requires KWin on Wayland; use desktop OCR instead"))
			return

		from linuxPlatform import kwinScreenshot

		obj = api.getForegroundObject() if foreground else api.getNavigatorObject()
		if not recognizer.validateObject(obj):
			return

		geometry = _waylandObjectGeometry(obj)
		if geometry is None:
			ui.message(_("Navigator object is not visible in the foreground window"))
			return

		def validateTarget():
			return _waylandObjectGeometry(obj) == geometry

		def capture(cancelled):
			_window, windowBounds, objectBounds, pid, caption = geometry
			image, metadata, info = kwinScreenshot.captureActiveWindow(
				cancelled,
				includeDecoration=False,
				withMetadata=True,
			)
			kwinScreenshot.validateWindowIdentity(metadata, info, windowBounds, pid, caption)
			return kwinScreenshot.cropObject(image, metadata, windowBounds, objectBounds)

	ui.message(_("Recognizing"))
	_activeRecog = WaylandRecogResult(
		recognizer=recognizer,
		capture=capture,
		validateTarget=validateTarget,
		desktop=desktop,
	)
	_activeRecog.start()
