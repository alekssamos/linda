# A part of Linda.
# See the project's license for copying conditions.

"""Regression tests for recognition-only Wayland OCR."""

import unittest
from threading import Event
from unittest.mock import MagicMock, patch

import wx
from linuxPlatform import kwinScreenshot, portalScreenCast


class TestKWinCapture(unittest.TestCase):
	def test_paddedRows(self):
		metadata = {
			"type": "raw",
			"width": 1,
			"height": 2,
			"stride": 8,
			"format": 16,
		}
		pixels = bytes(
			[
				255,
				0,
				0,
				255,
				0,
				0,
				0,
				0,
				0,
				255,
				0,
				255,
				0,
				0,
				0,
				0,
			]
		)
		image = kwinScreenshot._decodeImage(metadata, pixels)
		self.assertEqual(image.GetData(), bytes([255, 0, 0, 0, 255, 0]))

	def test_unpaddedRows(self):
		metadata = {
			"type": "raw",
			"width": 2,
			"height": 1,
			"stride": 8,
			"format": 17,
		}
		image = kwinScreenshot._decodeImage(metadata, bytes([255, 0, 0, 255, 0, 0, 255, 255]))
		self.assertEqual(image.GetData(), bytes([255, 0, 0, 0, 0, 255]))

	def test_truncatedFrame(self):
		metadata = {
			"type": "raw",
			"width": 2,
			"height": 1,
			"stride": 8,
			"format": 16,
		}
		with self.assertRaises(RuntimeError):
			kwinScreenshot._decodeImage(metadata, bytes(4))

	def test_fractionalScale(self):
		image = wx.Image(1920, 1000, clear=True)
		region = kwinScreenshot.cropObject(
			image,
			{"scale": 1.25},
			(0, 0, 1536, 800),
			(0, 0, 1536, 24),
		)
		self.assertEqual((region.GetWidth(), region.GetHeight()), (1920, 30))

	def test_outsideWindow(self):
		image = wx.Image(100, 100, clear=True)
		with self.assertRaises(ValueError):
			kwinScreenshot.cropObject(image, {"scale": 1}, (0, 0, 100, 100), (-1, 0, 20, 20))

	def test_changedWindowSize(self):
		image = wx.Image(100, 100, clear=True)
		with self.assertRaises(ValueError):
			kwinScreenshot.cropObject(image, {"scale": 1}, (0, 0, 200, 100), (0, 0, 20, 20))


class TestDesktopCapture(unittest.TestCase):
	def test_singleMonitor(self):
		image = wx.Image(2, 1, bytes([255, 0, 0, 0, 255, 0]))
		result = portalScreenCast.composeDesktop([(image, {})])
		self.assertEqual(result.GetData(), image.GetData())

	def test_negativeMonitorOrigin(self):
		red = wx.Image(1, 1, bytes([255, 0, 0]))
		green = wx.Image(1, 1, bytes([0, 255, 0]))
		result = portalScreenCast.composeDesktop(
			[
				(red, {"position": (-1, 0), "size": (1, 1)}),
				(green, {"position": (0, 0), "size": (1, 1)}),
			]
		)
		self.assertEqual((result.GetWidth(), result.GetHeight()), (2, 1))
		self.assertEqual(result.GetData(), bytes([255, 0, 0, 0, 255, 0]))

	def test_missingMonitorGeometry(self):
		image = wx.Image(2, 2, clear=True)
		with self.assertRaises(RuntimeError):
			portalScreenCast.composeDesktop([(image, {}), (image, {})])

	def test_noMonitors(self):
		with self.assertRaises(RuntimeError):
			portalScreenCast.composeDesktop([])

	def test_missingGStreamerBindings(self):
		with (
			patch("gi.require_version", side_effect=ValueError("Missing typelib")),
			self.assertRaises(portalScreenCast.CaptureDependencyError),
		):
			portalScreenCast._loadGStreamer()

	def test_missingDependenciesBeforeAuthorization(self):
		with (
			patch.object(portalScreenCast.sessionLock, "isLocked", return_value=False),
			patch.object(
				portalScreenCast,
				"_loadGStreamer",
				side_effect=portalScreenCast.CaptureDependencyError("Missing dependency"),
			),
			patch.object(portalScreenCast, "ScreenCastSession") as session,
		):
			with self.assertRaises(portalScreenCast.CaptureDependencyError):
				portalScreenCast.captureDesktop()
			session.assert_not_called()


class TestCaptureSafety(unittest.TestCase):
	def test_cancelledCapture(self):
		cancelled = Event()
		cancelled.set()
		for backend in (kwinScreenshot, portalScreenCast):
			with (
				self.subTest(backend=backend.__name__),
				patch.object(backend.sessionLock, "isLocked", return_value=False),
				self.assertRaisesRegex(RuntimeError, "cancelled"),
			):
				backend._checkCancelled(cancelled)

	def test_lockedSession(self):
		for backend in (kwinScreenshot, portalScreenCast):
			with (
				self.subTest(backend=backend.__name__),
				patch.object(backend.sessionLock, "isLocked", return_value=True),
				self.assertRaisesRegex(RuntimeError, "locked"),
			):
				backend._checkCancelled(Event())


class TestPipeWireFrames(unittest.TestCase):
	def test_unpaddedFrame(self):
		data = bytes([255, 0, 0, 0, 255, 0])
		image = portalScreenCast._decodeFrame(data, 1, 2, 3)
		self.assertEqual(image.GetData(), data)

	def test_paddedFrame(self):
		data = bytes([255, 0, 0, 99, 0, 255, 0, 99])
		image = portalScreenCast._decodeFrame(data, 1, 2, 4)
		self.assertEqual(image.GetData(), bytes([255, 0, 0, 0, 255, 0]))

	def test_offsetAndNoFinalPadding(self):
		data = bytes([99, 255, 0, 0, 99, 0, 255, 0])
		image = portalScreenCast._decodeFrame(data, 1, 2, 4, 1)
		self.assertEqual(image.GetData(), bytes([255, 0, 0, 0, 255, 0]))

	def test_truncatedFrame(self):
		with self.assertRaises(RuntimeError):
			portalScreenCast._decodeFrame(bytes(6), 1, 2, 4)

	def test_invalidStride(self):
		with self.assertRaises(RuntimeError):
			portalScreenCast._decodeFrame(bytes(12), 2, 2, 5)

	def test_invalidOffset(self):
		with self.assertRaises(RuntimeError):
			portalScreenCast._decodeFrame(bytes(6), 1, 2, 3, -1)

	def test_oversizedFrame(self):
		with self.assertRaises(RuntimeError):
			portalScreenCast._decodeFrame(bytes(6), 10000, 10000, 30000)


class TestPortalLifecycle(unittest.TestCase):
	def test_cancelledBeforeAuthorization(self):
		cancelled = Event()
		cancelled.set()
		with (
			patch.object(portalScreenCast.sessionLock, "isLocked", return_value=False),
			patch.object(portalScreenCast, "_loadGStreamer") as load,
			patch.object(portalScreenCast, "ScreenCastSession") as session,
			self.assertRaisesRegex(RuntimeError, "cancelled"),
		):
			portalScreenCast.captureDesktop(cancelled)
		load.assert_not_called()
		session.assert_not_called()

	def test_lockedBeforeAuthorization(self):
		with (
			patch.object(portalScreenCast.sessionLock, "isLocked", return_value=True),
			patch.object(portalScreenCast, "ScreenCastSession") as session,
			self.assertRaisesRegex(RuntimeError, "locked"),
		):
			portalScreenCast.captureDesktop()
		session.assert_not_called()

	def test_deniedAuthorizationReleasesContext(self):
		with (
			patch.object(portalScreenCast.sessionLock, "isLocked", return_value=False),
			patch.object(portalScreenCast, "_loadGStreamer"),
			patch.object(portalScreenCast, "ScreenCastSession") as factory,
		):
			session = factory.return_value.__enter__.return_value
			session.start.side_effect = portalScreenCast.CaptureAuthorizationError("Denied")
			with self.assertRaises(portalScreenCast.CaptureAuthorizationError):
				portalScreenCast.captureDesktop()
			session.capture.assert_not_called()
			factory.return_value.__exit__.assert_called_once()

	def test_cancelledDuringCaptureReleasesContext(self):
		cancelled = Event()
		with (
			patch.object(portalScreenCast.sessionLock, "isLocked", return_value=False),
			patch.object(portalScreenCast, "_loadGStreamer"),
			patch.object(portalScreenCast, "ScreenCastSession") as factory,
		):
			session = factory.return_value.__enter__.return_value
			session.streams = [(1, {}), (2, {})]

			def capture(index):
				cancelled.set()
				return wx.Image(1, 1, clear=True)

			session.capture.side_effect = capture
			with self.assertRaisesRegex(RuntimeError, "cancelled"):
				portalScreenCast.captureDesktop(cancelled)
			session.capture.assert_called_once_with(0)
			factory.return_value.__exit__.assert_called_once()

	def test_closeReleasesSession(self):
		session = portalScreenCast.ScreenCastSession()
		session.session = "/test/session"
		session.streams = [(1, {})]
		session._call = MagicMock()

		session.close()
		session.close()

		session._call.assert_called_once_with(portalScreenCast._SESSION, "Close", None, None, "/test/session")
		self.assertIsNone(session.session)
		self.assertEqual(session.streams, ())


class TestWindowIdentity(unittest.TestCase):
	def setUp(self):
		self.bounds = (0, 0, 1920, 1080)
		self.metadata = {"windowId": "test-window"}
		self.info = {
			"pid": 123,
			"uuid": "test-window",
			"caption": "Terminal",
			"excludeFromCapture": False,
			"minimized": False,
			"type": 0,
			"resourceClass": "terminal",
			"x": 0,
			"y": 0,
			"width": 1920,
			"height": 1080,
		}

	def validate(self, caption="Terminal"):
		kwinScreenshot.validateWindowIdentity(self.metadata, self.info, self.bounds, 123, caption)

	def test_matchingWindow(self):
		self.validate()

	def test_mismatchedIdentity(self):
		for key, value in (
			("pid", 456),
			("uuid", "other-window"),
			("caption", "Other window"),
			("excludeFromCapture", True),
			("minimized", True),
		):
			with self.subTest(key=key):
				original = self.info[key]
				self.info[key] = value
				try:
					with self.assertRaises(RuntimeError):
						self.validate()
				finally:
					self.info[key] = original

	def test_missingPrivacyMetadata(self):
		del self.info["excludeFromCapture"]
		with self.assertRaises(RuntimeError):
			self.validate()

	def test_plasmaDesktop(self):
		self.info.update(caption="", type=1, resourceClass="plasmashell")
		self.validate("Desktop @ QRect(0,0 1920x1080) ")

	def test_plasmaDesktopWrongGeometry(self):
		self.info.update(caption="", type=1, resourceClass="plasmashell", x=1920)
		with self.assertRaises(RuntimeError):
			self.validate("Desktop @ QRect(0,0 1920x1080) ")

	def test_emptyCaptionOnOrdinaryWindow(self):
		self.info["caption"] = ""
		with self.assertRaises(RuntimeError):
			self.validate()
