"""New messages in a chat program's conversation history, and a buddy's typing notice, spoken as they
arrive (issue #155).

nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_chatHistory.py

Pidgin draws with GTK 2, which is not in the dev shell, so what Pidgin 2.15 was heard to send through
GAIL 2.24.33 is replayed through handler.pumpAll with a client that answers as GAIL did: each message is
one insertion into a history in a page tab, its sender first; the typing notice is written into the same
history in a lighter and smaller font, and a blank one takes its place while the buddy pauses; a message
coming over a blank notice is one insertion with it. The client keeps each history's text and the font of
each of its characters as the events of a batch leave them, which is what Pidgin answers by the time the
batch is handled.
"""

from pathlib import Path

import harness

CHAT = """
	import logging
	import types

	import config
	import core
	import eventHandler
	import globalVars
	import queueHandler
	import ui
	from logHandler import log
	from linuxPlatform.atspi import chatLogs
	from linuxPlatform.atspi import client as atspiClient
	from linuxPlatform.atspi import handler
	from linuxPlatform.atspi.client import ROOT_PATH, Node

	log.setLevel(logging.DEBUG)
	core.callLater = lambda *args, **kwargs: None
	core.requestPump = lambda *args, **kwargs: None
	handler.liveRegions.handle = lambda event: False
	handler._reportTextChange = lambda obj, event: None
	eventHandler.queueEvent = lambda name, obj: None
	PIDGIN = ":1.42"
	OTHER = ":1.43"
	atspiClient._toolkits[PIDGIN] = "GAIL"
	atspiClient._toolkits[OTHER] = "GAIL"
	parents = {}
	roles = {}
	states = {}
	# Each text's characters, and the font of each, None for a message's.
	texts = {}
	fonts = {}


	class Client:
		def parent(self, n):
			return parents.get(n.key)

		def children(self, n, limit=None):
			return []

		def role(self, n):
			return roles[n.key]

		def states(self, n):
			return frozenset(states[n.key])

		def toolkit(self, n):
			return "GAIL"

		def interfaces(self, n):
			return frozenset({"Accessible", "Text"})

		def text(self, n, start=0, end=-1):
			text = texts.get(n.key, "")
			return text[start:] if end == -1 else text[start:end]

		def attributeRun(self, n, offset):
			font = fonts.get(n.key, [])
			if not 0 <= offset < len(font):
				return {}, offset, offset
			start, end = offset, offset + 1
			while start > 0 and font[start - 1] == font[offset]:
				start -= 1
			while end < len(font) and font[end] == font[offset]:
				end += 1
			return dict(font[offset] or {}), start, end

		def isHung(self, busName):
			return False


	atspiClient._client = Client()


	def node(bus, path, parent, role, *nodeStates):
		made = Node(bus, path, None)
		parents[made.key] = parent
		roles[made.key] = role
		states[made.key] = set(nodeStates)
		return made


	appModules = {
		PIDGIN: types.SimpleNamespace(speakChatHistory=True),
		OTHER: types.SimpleNamespace(),
	}
	handler.eventObject = lambda n: types.SimpleNamespace(node=n, appModule=appModules[n.busName])
	pidgin = Node(PIDGIN, ROOT_PATH, None)
	window = node(PIDGIN, "/window", pidgin, "frame", "active", "showing")
	tabs = node(PIDGIN, "/tabs", window, "page tab list", "showing")
	shownTab = node(PIDGIN, "/shownTab", tabs, "page tab", "showing", "selected")
	shownFiller = node(PIDGIN, "/shownFiller", shownTab, "filler", "showing")
	shownPane = node(PIDGIN, "/shownPane", shownFiller, "scroll pane", "showing")
	shown = node(PIDGIN, "/shown", shownPane, "text", "multi-line", "showing", "visible", "focusable")
	entryPane = node(PIDGIN, "/entryPane", shownFiller, "scroll pane", "showing")
	entry = node(PIDGIN, "/entry", entryPane, "text", "editable", "multi-line", "showing", "focused")
	# A conversation in a tab behind the one shown.
	behindTab = node(PIDGIN, "/behindTab", tabs, "page tab")
	behindFiller = node(PIDGIN, "/behindFiller", behindTab, "filler")
	behindPane = node(PIDGIN, "/behindPane", behindFiller, "scroll pane")
	behind = node(PIDGIN, "/behind", behindPane, "text", "multi-line", "visible", "focusable")
	# Pidgin's debug window, read-only text in a scroll pane in no tab.
	debugWindow = node(PIDGIN, "/debugWindow", pidgin, "frame", "showing")
	debugFiller = node(PIDGIN, "/debugFiller", debugWindow, "filler", "showing")
	debugPane = node(PIDGIN, "/debugPane", debugFiller, "scroll pane", "showing")
	debug = node(PIDGIN, "/debug", debugPane, "text", "multi-line", "showing")
	other = Node(OTHER, ROOT_PATH, None)
	otherWindow = node(OTHER, "/window", other, "frame", "active", "showing")
	otherTabs = node(OTHER, "/tabs", otherWindow, "page tab list", "showing")
	otherTab = node(OTHER, "/tab", otherTabs, "page tab", "showing")
	otherPane = node(OTHER, "/pane", otherTab, "scroll pane", "showing")
	otherLog = node(OTHER, "/log", otherPane, "text", "multi-line", "showing")


	def focusOn(n, top):
		globalVars.focusObject = types.SimpleNamespace(node=n, sleepMode=False, SLEEP_FULL="full")
		globalVars.foregroundObject = types.SimpleNamespace(node=top)


	clock = [1000.0]
	chatLogs.time = types.SimpleNamespace(monotonic=lambda: clock[0])
	spoken = []
	ui.message = lambda text, *args, **kwargs: spoken.append(text)
	NOTICE = {"weight": "300", "size": "8", "fg-color": "34952,34952,34952"}
	# A sender's name, a message's timestamp (Pidgin's FONT SIZE="2") and text a buddy wrote smaller or
	# lighter.
	NAME = {"weight": "700"}
	STAMP = {"size": "8"}
	SMALL = {"scale": "0,833333"}
	LIGHT = {"weight": "300"}


	def end(n):
		return len(texts.get(n.key, ""))


	def inserted(n, offset, text, font=None):
		texts[n.key] = texts.get(n.key, "")[:offset] + text + texts.get(n.key, "")[offset:]
		fonts[n.key] = fonts.get(n.key, [])[:offset] + [font] * len(text) + fonts.get(n.key, [])[offset:]
		return ("object:text-changed:insert", n, offset, len(text), text)


	def announced(n, offset, text):
		# The insertion GAIL sends for text at offset, joined from several, the text being where the rest of
		# the batch leaves it.
		return ("object:text-changed:insert", n, offset, len(text), text)


	def appended(n, text, font=None):
		texts[n.key] = texts.get(n.key, "") + text
		fonts[n.key] = fonts.get(n.key, []) + [font] * len(text)


	def written(n, *runs):
		# One insertion at the history's end of runs of text, each in its font.
		offset = end(n)
		for text, font in runs:
			appended(n, text, font)
		return announced(n, offset, "".join(text for text, _font in runs))


	def removed(n, offset, length):
		gone = texts[n.key][offset : offset + length]
		texts[n.key] = texts[n.key][:offset] + texts[n.key][offset + length :]
		fonts[n.key] = fonts[n.key][:offset] + fonts[n.key][offset + length :]
		return ("object:text-changed:delete", n, offset, length, gone)


	def pump(*events):
		spoken.clear()
		with handler._queueLock:
			handler._queue.extend(events)
		handler.pumpAll()
		queueHandler.flushQueue(queueHandler.eventQueue)
		return list(spoken)


	TYPING = "\\nTomek pisze…"
	BLANK = "\\n "
	focusOn(entry, window)
	result = {}
	result["message"] = pump(inserted(shown, 0, "Tomek: Cześć, jak tam?"))
	result["own message"] = pump(inserted(shown, end(shown), "\\nja: Dobrze"))
	result["message behind"] = pump(inserted(behind, 0, "Basia: Jesteś?"))
	result["typed into the entry"] = pump(inserted(entry, 0, "a"))
	result["debug window"] = pump(inserted(debug, 0, "(12:00:00) jabber: Sending (ssl): <presence/>"))

	notice = end(shown)
	result["typing"] = pump(inserted(shown, notice, TYPING, NOTICE))
	clock[0] += 2
	result["pause"] = pump(removed(shown, notice, len(TYPING)), inserted(shown, notice, BLANK, NOTICE))
	clock[0] += 3
	result["typing again within ten seconds"] = pump(
		removed(shown, notice, len(BLANK)), inserted(shown, notice, TYPING, NOTICE)
	)
	clock[0] += 3
	result["pause again"] = pump(removed(shown, notice, len(TYPING)), inserted(shown, notice, BLANK, NOTICE))
	clock[0] += 3
	result["typing after ten seconds"] = pump(
		removed(shown, notice, len(BLANK)), inserted(shown, notice, TYPING, NOTICE)
	)

	# The message comes over a blank notice, in one insertion with it, and the blank one goes.
	clock[0] += 1
	removing = removed(shown, notice, len(TYPING))
	appended(shown, BLANK, NOTICE)
	appended(shown, "\\nTomek: No to super")
	inserting = announced(shown, notice, BLANK + "\\nTomek: No to super")
	result["message after typing"] = pump(removing, inserting, removed(shown, notice, len(BLANK)))
	clock[0] += 1
	notice = end(shown)
	result["typing after a message"] = pump(inserted(shown, notice, TYPING, NOTICE))

	# A message and the notice after it, joined by GAIL into one insertion, within ten seconds of the last
	# notice.
	clock[0] += 1
	removing = removed(shown, notice, len(TYPING))
	appended(shown, "\\nTomek: hi")
	appended(shown, TYPING, NOTICE)
	result["message and notice in one insertion"] = pump(removing, announced(shown, notice, "\\nTomek: hi" + TYPING))

	# A message over a blank notice, and a new notice after it, in one batch: by the time the message is
	# handled, the notice's font is where its end was.
	clock[0] += 1
	notice = end(shown) - len(TYPING)
	first = removed(shown, notice, len(TYPING))
	appended(shown, BLANK, NOTICE)
	appended(shown, "\\nTomek: Jeszcze")
	message = announced(shown, notice, BLANK + "\\nTomek: Jeszcze")
	gone = removed(shown, notice, len(BLANK))
	again = inserted(shown, end(shown), TYPING, NOTICE)
	result["message and a new notice in one batch"] = pump(first, message, gone, again)

	# A notice that came and went again in one batch, its blank one in its place by the time it is handled:
	# its text is no longer there, and it is no message.
	clock[0] += 1
	notice = end(shown) - len(TYPING)
	result["pause after a message"] = pump(
		removed(shown, notice, len(TYPING)), inserted(shown, notice, BLANK, NOTICE)
	)
	clock[0] += 1
	result["a notice come and gone in one batch"] = pump(
		removed(shown, notice, len(BLANK)),
		inserted(shown, notice, TYPING, NOTICE),
		removed(shown, notice, len(TYPING)),
		inserted(shown, notice, BLANK, NOTICE),
	)
	clock[0] += 1
	result["typing after a notice come and gone"] = pump(
		removed(shown, notice, len(BLANK)), inserted(shown, notice, TYPING, NOTICE)
	)

	# A message and the notice after it in one insertion, the notice written over by a blank one in the same
	# batch: the message is still there, the notice is not.
	clock[0] += 1
	removing = removed(shown, notice, len(TYPING))
	appended(shown, "\\nTomek: znowu")
	appended(shown, TYPING, NOTICE)
	joined = announced(shown, notice, "\\nTomek: znowu" + TYPING)
	notice = end(shown) - len(TYPING)
	result["message whose notice was written over in the same batch"] = pump(
		removing, joined, removed(shown, notice, len(TYPING)), inserted(shown, notice, BLANK, NOTICE)
	)

	# Text a buddy wrote smaller or lighter, after their name, is a message all the same.
	result["small text"] = pump(written(shown, ("\\n", None), ("Tomek:", NAME), (" drobnym drukiem", SMALL)))
	result["light text"] = pump(written(shown, ("\\n", None), ("Tomek:", NAME), (" po cichu", LIGHT)))

	# Timestamps turned on in conversations: each message begins with a smaller one.
	clock[0] += 1
	result["message with a timestamp"] = pump(
		written(shown, ("\\n", None), ("(12:00:00) ", STAMP), ("Tomek:", NAME), (" Hej", None))
	)
	result["message with a timestamp and a notice in one insertion"] = pump(
		written(shown, ("\\n", None), ("(12:00:01) ", STAMP), ("Tomek:", NAME), (" hi", None), (TYPING, NOTICE))
	)

	result["notice behind"] = pump(inserted(behind, end(behind), "\\nBasia pisze…", NOTICE))
	clock[0] += 1
	result["the same notice a second later"] = pump(
		removed(behind, end(behind) - len("\\nBasia pisze…"), len("\\nBasia pisze…")),
		inserted(behind, end(behind), "\\nBasia pisze…", NOTICE),
	)

	config.conf["presentation"]["reportDynamicContentChanges"] = False
	result["dynamic content off"] = pump(inserted(shown, end(shown), "\\nTomek: Halo?"))
	config.conf["presentation"]["reportDynamicContentChanges"] = True

	focusOn(otherLog, otherWindow)
	result["Pidgin in the background"] = pump(inserted(shown, end(shown), "\\nTomek: Jeszcze jestem"))
	result["an application that does not ask"] = pump(inserted(otherLog, 0, "Something: else"))
"""


def test_messagesAndTypingInPidgin(tmp_path: Path) -> None:
	"""Each message in its sender's words, the user's own and one in a tab behind among them, and nothing
	typed into the entry nor written into the debug window; the typing notice when it comes, again only
	ten seconds later or after a message, and not the blank one; a message and the notice after it, joined
	into one insertion or in one batch; no notice that was gone by the time it was handled, alone or after a
	message in one insertion with it, which is still spoken; text a buddy wrote smaller or lighter, and a
	message's timestamp, as part of the message; nothing with dynamic content off, nor from Pidgin in the
	background, nor from an application whose app module does not ask; and nothing of a message logged."""
	done = harness.runChild(tmp_path, CHAT, prepare="config", timeout=120, recordLevel=0)
	done.assertClean()
	assert done.value == {
		"message": ["Tomek: Cześć, jak tam?"],
		"own message": ["ja: Dobrze"],
		"message behind": ["Basia: Jesteś?"],
		"typed into the entry": [],
		"debug window": [],
		"typing": ["Tomek pisze…"],
		"pause": [],
		"typing again within ten seconds": [],
		"pause again": [],
		"typing after ten seconds": ["Tomek pisze…"],
		"message after typing": ["Tomek: No to super"],
		"typing after a message": ["Tomek pisze…"],
		"message and notice in one insertion": ["Tomek: hi", "Tomek pisze…"],
		"message and a new notice in one batch": ["Tomek: Jeszcze", "Tomek pisze…"],
		"pause after a message": [],
		"a notice come and gone in one batch": [],
		"typing after a notice come and gone": [],
		"message whose notice was written over in the same batch": ["Tomek: znowu"],
		"small text": ["Tomek: drobnym drukiem"],
		"light text": ["Tomek: po cichu"],
		"message with a timestamp": ["(12:00:00) Tomek: Hej"],
		"message with a timestamp and a notice in one insertion": ["(12:00:01) Tomek: hi", "Tomek pisze…"],
		"notice behind": ["Basia pisze…"],
		"the same notice a second later": [],
		"dynamic content off": [],
		"Pidgin in the background": [],
		"an application that does not ask": [],
	}, done.value
	for text in (
		"Cześć",
		"Dobrze",
		"Jesteś",
		"super",
		"Halo",
		"Jeszcze",
		"presence",
		"znowu",
		"drobnym",
		"Hej",
	):
		assert not any(text in record for record in done.logRecords), done.logRecords


def test_pidginGetsItsAppModule(tmp_path: Path) -> None:
	"""Pidgin's process gets the app module that asks for its history to be spoken: a bundled app module
	serves a Linux program only once it is named as ported, and without that Pidgin got the base one."""
	done = harness.runChild(
		tmp_path,
		"""
		import appModuleHandler

		module = appModuleHandler._importAppModuleForExecutable("pidgin")
		result = [
			getattr(module, "__name__", None),
			getattr(getattr(module, "AppModule", None), "speakChatHistory", False),
		]
		""",
		prepare="config",
		timeout=120,
	)
	done.assertClean()
	assert done.value == ["appModules.pidgin", True], done.value
