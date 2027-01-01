"""Standalone notification history regression tests."""

import builtins
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "source"))

builtins._ = lambda text: text
builtins.ngettext = lambda one, many, n: one if n == 1 else many

logger = types.ModuleType("logHandler")
logger.log = Mock()
sys.modules["logHandler"] = logger

ui = types.ModuleType("ui")
ui.message = Mock()
sys.modules["ui"] = ui

import notificationHistory as history
from linuxPlatform import plasmaNotifications as plasma


class HistoryTests(unittest.TestCase):
	def setUp(self):
		self.lock = patch.object(history, "isLocked", return_value=False)
		self.lock.start()
		self.addCleanup(self.lock.stop)
		history.clear()

	def test_empty_history(self):
		self.assertEqual(history.getNotifications(), [])

	def test_blank_notification(self):
		history.addNotification("   ")
		self.assertEqual(history.getNotifications(), [])

	def test_newest_first(self):
		history.addNotification("First")
		history.addNotification("Second")
		self.assertEqual(
			[e.text for e in history.getNotifications()],
			["Second", "First"],
		)

	def test_capacity(self):
		for n in range(105):
			history.addNotification(str(n))
		entries = history.getNotifications()
		self.assertEqual(len(entries), 100)
		self.assertEqual(entries[0].text, "104")
		self.assertEqual(entries[-1].text, "5")

	def test_clear(self):
		history.addNotification("Test")
		history.clear()
		self.assertEqual(history.getNotifications(), [])

	def test_locked_history(self):
		source = Mock()
		source.getNotificationActions.return_value = [(source, "open", "Open")]
		history.addNotification("Private", source)
		action = history.getActions(history.getNotifications()[0])[0]
		with patch.object(history, "isLocked", return_value=True):
			history.addNotification("Locked")
			self.assertEqual(history.getNotifications(), [])
			self.assertFalse(history.activateAction(action))
		self.assertEqual(
			[e.text for e in history.getNotifications()],
			["Private"],
		)

	def test_custom_actions(self):
		source = Mock()
		source.getNotificationActions.return_value = [(source, "accept", "Accept")]
		history.addNotification("Test", source)
		actions = history.getActions(history.getNotifications()[0])
		self.assertEqual(actions[0].label, "Accept")
		self.assertTrue(history.activateAction(actions[0]))
		source.doAction.assert_called_once_with("accept")

	def makeAccessibleAction(self):
		source = types.SimpleNamespace(
			node=types.SimpleNamespace(key=(":1.10", "/notification/button")),
			notificationText="Test notification",
			actionCount=1,
			name="Accept",
			children=[],
			getActionName=Mock(return_value="click"),
			doAction=Mock(),
		)
		history.addNotification("Test notification", source)
		entry = history.getNotifications()[0]
		action = history.getActions(entry)[0]
		return source, entry, action

	def test_unchanged_accessible_action(self):
		source, _entry, action = self.makeAccessibleAction()
		self.assertTrue(history.activateAction(action))
		source.doAction.assert_called_once_with(0)

	def test_reused_accessible_button(self):
		source, _entry, action = self.makeAccessibleAction()
		source.name = "Reject"
		self.assertFalse(history.activateAction(action))
		source.doAction.assert_not_called()

	def test_native_record_replaces_fallback_but_survives_popup_reuse(self):
		source, first, saved = self.makeAccessibleAction()
		record = types.SimpleNamespace(getNotificationActions=lambda: [(record, "open", "Open")])
		history.addNotification("Native", record, popupKey=source.node.key)
		native = history.getNotifications()[0]
		self.assertFalse(history.activateAction(saved))
		self.assertEqual(history.getActions(first), [])
		history.addNotification("Another popup", source)
		self.assertEqual(history.getActions(native)[0].index, "open")

	def test_changed_action_name(self):
		source, _entry, action = self.makeAccessibleAction()
		source.getActionName.return_value = "press"
		self.assertFalse(history.activateAction(action))
		source.doAction.assert_not_called()

	def test_removed_notification(self):
		source, entry, action = self.makeAccessibleAction()
		history.clear()
		self.assertEqual(history.getActions(entry), [])
		self.assertFalse(history.activateAction(action))
		source.doAction.assert_not_called()

	def test_evicted_notification(self):
		source, _entry, action = self.makeAccessibleAction()
		for index in range(history.MAX_NOTIFICATIONS):
			history.addNotification(str(index))
		self.assertFalse(history.activateAction(action))
		source.doAction.assert_not_called()

	def test_changed_native_action(self):
		source = Mock()
		source.getNotificationActions.return_value = [(source, "accept", "Accept")]
		history.addNotification("Test", source)
		action = history.getActions(history.getNotifications()[0])[0]
		source.getNotificationActions.return_value = [(source, "accept", "Reject")]
		self.assertFalse(history.activateAction(action))
		source.doAction.assert_not_called()

	def test_fresh_custom_accessible_wrapper(self):
		source, entry, _action = self.makeAccessibleAction()

		replacement = types.SimpleNamespace(**vars(source))
		replacement.doAction = Mock()

		source.getNotificationActions = Mock(
			side_effect=[
				[(source, 0, "Accept")],
				[(replacement, 0, "Accept")],
			]
		)

		action = history.getActions(entry)[0]

		self.assertTrue(history.activateAction(action))
		source.doAction.assert_not_called()
		replacement.doAction.assert_called_once_with(0)

	def test_changed_custom_accessible_action(self):
		source, entry, _action = self.makeAccessibleAction()

		source.getNotificationActions = Mock(return_value=[(source, 0, "Accept")])

		action = history.getActions(entry)[0]
		source.getActionName.return_value = "press"

		self.assertFalse(history.activateAction(action))
		source.doAction.assert_not_called()


class PlasmaTests(unittest.TestCase):
	def setUp(self):
		self.service = types.SimpleNamespace(
			active=True,
			owner=":1.1",
			records={},
			recordsLock=threading.RLock(),
			invoke=Mock(),
		)
		self.servicePatch = patch.object(plasma, "_service", self.service)
		self.lockPatch = patch.object(plasma, "_locked", return_value=False)
		self.servicePatch.start()
		self.lockPatch.start()
		self.addCleanup(self.servicePatch.stop)
		self.addCleanup(self.lockPatch.stop)

	def record(self, nid=1):
		record = plasma.NativeNotification(
			self.service,
			self.service.owner,
			nid,
			["accept", "Accept", "reject", "Reject"],
			{"desktop-entry": "thunderbird"},
		)
		record.title = "Test"
		record.description = "Message from Bear Rescue"
		self.service.records[nid] = record
		return record

	def test_unique_match(self):
		record = self.record()
		self.assertIs(
			plasma.matchNotification("Test", "Message  from Bear Rescue"),
			record,
		)

	def test_no_match(self):
		self.record()
		self.assertIsNone(plasma.matchNotification("Other", "Message"))

	def test_ambiguous_match(self):
		self.record(1)
		self.record(2)
		self.assertIsNone(plasma.matchNotification("Test", "Message from Bear Rescue"))

	def test_already_matched(self):
		self.record().matched = True
		self.assertIsNone(plasma.matchNotification("Test", "Message from Bear Rescue"))

	def test_old_record(self):
		self.record().received = time.monotonic() - 60
		self.assertIsNone(plasma.matchNotification("Test", "Message from Bear Rescue"))

	def test_native_actions(self):
		record = self.record()
		self.assertEqual(
			[a[2] for a in record.getNotificationActions()],
			["Accept", "Reject", "Configure"],
		)
		record.doAction("accept")
		self.service.invoke.assert_called_once_with(record, "accept", validate=None)

	def test_closed_notification(self):
		record = self.record()
		record.closed = True
		self.assertEqual(
			[a[2] for a in record.getNotificationActions()],
			["Configure"],
		)
		with self.assertRaises(RuntimeError):
			record.doAction("accept")

	def test_locked_notification(self):
		record = self.record()
		with patch.object(plasma, "_locked", return_value=True):
			self.assertEqual(record.getNotificationActions(), [])
			with self.assertRaises(RuntimeError):
				record.doAction("accept")

	def test_replaced_native_notification(self):
		old = self.record()
		new = self.record()
		self.assertIsNot(old, new)
		self.assertFalse(old.isAvailable())
		self.assertTrue(new.isAvailable())

	def test_replacement_during_owner_lookup(self):
		record = self.record()
		self.service.call = Mock()

		def getOwner():
			self.record()
			return self.service.owner

		self.service.getOwner = getOwner

		with self.assertRaises(RuntimeError):
			plasma._Watcher.invoke(self.service, record, "accept")

		self.service.call.assert_not_called()

	def test_removed_history_during_owner_lookup(self):
		with patch.object(history, "isLocked", return_value=False):
			history.clear()
			record = self.record()
			history.addNotification("Test", record)
			action = history.getActions(history.getNotifications()[0])[0]

			self.service.call = Mock()

			def getOwner():
				history.clear()
				return self.service.owner

			self.service.getOwner = getOwner

			self.service.invoke.side_effect = lambda source, key, **kwargs: plasma._Watcher.invoke(
				self.service, source, key, **kwargs
			)

			self.assertFalse(history.activateAction(action))
			self.service.call.assert_not_called()

	def test_delayed_native_action_is_asynchronous(self):
		with patch.object(history, "isLocked", return_value=False):
			history.clear()
			record = self.record()
			history.addNotification("Test", record)
			action = history.getActions(history.getNotifications()[0])[0]

			entered = threading.Event()
			release = threading.Event()
			complete = Mock()
			schedule = Mock()

			def invoke(source, key, *, validate):
				self.assertIsNot(
					threading.current_thread(),
					threading.main_thread(),
				)
				entered.set()
				if not release.wait(3):
					raise RuntimeError("Test timed out")
				if not validate():
					raise RuntimeError("Action expired")

			self.service.invoke.side_effect = invoke

			worker = history.activateActionAsync(action, complete, schedule)

			try:
				self.assertIsNotNone(worker)
				self.assertTrue(entered.wait(2))
				self.assertTrue(worker.is_alive())
				complete.assert_not_called()
				schedule.assert_not_called()
			finally:
				release.set()
				if worker is not None:
					worker.join(3)

			self.assertFalse(worker.is_alive())
			schedule.assert_called_once_with(complete, True)
			complete.assert_not_called()

	def test_cancelled_native_action_during_owner_lookup(self):
		with patch.object(history, "isLocked", return_value=False):
			history.clear()
			record = self.record()
			history.addNotification("Test", record)
			action = history.getActions(history.getNotifications()[0])[0]

			entered = threading.Event()
			release = threading.Event()
			cancelled = threading.Event()
			complete = Mock()
			schedule = Mock()

			self.service.call = Mock()

			def getOwner():
				entered.set()
				if not release.wait(3):
					raise RuntimeError("Test timed out")
				return self.service.owner

			self.service.getOwner = getOwner

			self.service.invoke.side_effect = lambda source, key, **kwargs: plasma._Watcher.invoke(
				self.service, source, key, **kwargs
			)

			worker = history.activateActionAsync(
				action,
				complete,
				schedule,
				cancelled=cancelled,
			)

			try:
				self.assertIsNotNone(worker)
				self.assertTrue(entered.wait(2))
				cancelled.set()
			finally:
				release.set()
				if worker is not None:
					worker.join(3)

			self.assertFalse(worker.is_alive())
			self.service.call.assert_not_called()
			schedule.assert_called_once_with(complete, False)

	def test_locked_during_owner_lookup(self):
		with patch.object(history, "isLocked", return_value=False) as lock:
			history.clear()
			record = self.record()
			history.addNotification("Test", record)
			action = history.getActions(history.getNotifications()[0])[0]

			self.service.call = Mock()

			def getOwner():
				lock.return_value = True
				return self.service.owner

			self.service.getOwner = getOwner

			self.service.invoke.side_effect = lambda source, key, **kwargs: plasma._Watcher.invoke(
				self.service, source, key, **kwargs
			)

			self.assertFalse(history.activateAction(action))
			self.service.call.assert_not_called()

	def test_markup(self):
		self.assertEqual(
			plasma.plainText("<b>Hello</b><br>World"),
			"Hello World",
		)


if __name__ == "__main__":
	unittest.main(verbosity=2)
