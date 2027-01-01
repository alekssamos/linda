"""Regression tests for outstanding BrlAPI connection attempts."""

import importlib.util
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


class TestBrlAPIConnectionRetries(unittest.TestCase):
	def test_connectionRetriesRemainBounded(self):
		path = Path(__file__).resolve().parents[2]
		path /= "source/linuxPlatform/brlapiClient.py"
		spec = importlib.util.spec_from_file_location("brlapiRetryTest", path)
		client = importlib.util.module_from_spec(spec)

		entered = threading.Event()
		finishOpen = threading.Event()
		cleanupEntered = threading.Event()
		finishCleanup = threading.Event()
		attempts = []

		class Connection:
			displaySize = (40, 1)
			driverName = b"test"

			def __init__(self):
				attempts.append(self)
				self.first = len(attempts) == 1
				if self.first:
					entered.set()
					finishOpen.wait(10)

			def enterTtyModeWithPath(self):
				pass

			def leaveTtyMode(self):
				pass

			def closeConnection(self):
				if self.first:
					cleanupEntered.set()
					finishCleanup.wait(10)

		with patch.dict(
			sys.modules,
			{
				"logHandler": SimpleNamespace(log=Mock()),
				"brlapi": SimpleNamespace(Connection=Connection),
			},
		):
			spec.loader.exec_module(client)
			client.CONNECT_TIMEOUT = 0.2

			def connect():
				return client.connect(
					lambda connection: None,
					lambda: None,
				)

			try:
				with self.assertRaises(TimeoutError):
					connect()
				self.assertTrue(entered.wait(2))

				for _ in range(10):
					with self.assertRaises(TimeoutError):
						connect()

				self.assertEqual(len(attempts), 1)

				finishOpen.set()
				self.assertTrue(cleanupEntered.wait(2))

				with self.assertRaises(TimeoutError):
					connect()
				self.assertEqual(len(attempts), 1)

				finishCleanup.set()
				self.assertTrue(client._connectionAttempt.acquire(timeout=2))
				client._connectionAttempt.release()

				client.CONNECT_TIMEOUT = 2
				link = connect()
				link.close()
				self.assertEqual(len(attempts), 2)

			finally:
				finishOpen.set()
				finishCleanup.set()


if __name__ == "__main__":
	unittest.main()
