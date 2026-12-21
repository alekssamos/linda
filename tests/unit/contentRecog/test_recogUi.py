# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, Cary-rowen
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.

"""Unit tests for the contentRecog.recogUi module."""

import queue  # noqa: I001
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from contentRecog import recogUi
import exceptions


class _FakeRefreshableRecogResult:
	def __init__(self, allowAutoRefresh: bool):
		self.recognizer = SimpleNamespace(allowAutoRefresh=allowAutoRefresh)


class TestRecognize(unittest.TestCase):
	def test_callCancelledIsReported(self):
		class CaptureTarget(SimpleNamespace):
			_captureAndRecognize = recogUi.RefreshableRecogResultNVDAObject._captureAndRecognize

		cancellation = exceptions.CallCancelled()
		recognizer = Mock()
		result = CaptureTarget(
			_captureLock=threading.Lock(),
			result=None,
			imageInfo=object(),
			recognizer=recognizer,
		)
		results = queue.Queue()

		with patch.object(recogUi, "_captureImage", side_effect=cancellation):
			recogUi.RefreshableRecogResultNVDAObject._recognize(result, results.put)
			self.assertIs(results.get(timeout=5), cancellation)

		recognizer.recognize.assert_not_called()


class TestScreenCurtainEnableBlock(unittest.TestCase):
	def test_autoRefreshRecognitionDoesNotBlockScreenCurtainOnLinux(self):
		focusObj = _FakeRefreshableRecogResult(allowAutoRefresh=True)
		self.assertFalse(recogUi._shouldBlockScreenCurtainEnable(focusObj))

	def test_nonAutoRefreshRecognitionDoesNotBlockScreenCurtain(self):
		focusObj = _FakeRefreshableRecogResult(allowAutoRefresh=False)
		self.assertFalse(recogUi._shouldBlockScreenCurtainEnable(focusObj))
