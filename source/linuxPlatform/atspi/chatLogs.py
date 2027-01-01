"""New messages in a chat program's conversation history, and a buddy's typing notice, spoken as they
arrive, as Orca's chat presenter speaks them (src/orca/chat_presenter.py), though only while the chat
program is the one in front or holds the focus, as for any other application, where Orca's default speaks
them from every application.

Nothing on AT-SPI says that a conversation's history is live. A new message is object:text-changed:insert
on a text of many lines, which is not editable, in a scroll pane, as Orca's Chat.is_chat_room_message
finds one, and here in a page tab as well: a conversation window holds each conversation in a tab, and
Pidgin's other read-only views, its debug window and log viewer among them, are in none. Pidgin 2, through
GTK 2's GAIL, gives one insertion for each message, its sender first ("\\nBuddy: text"), in the
conversation shown and in those in tabs behind it alike.

Pidgin writes the typing notice ("\\nBuddy is typing…") at the end of the same history, on a line of its
own, in a lighter font than any message ("light 8.0", gtkimhtml.c's typing-notification-font), and while
the buddy pauses puts a blank one in its place. A smaller font tells nothing: a message's timestamp is
smaller, and so may be what a buddy writes. GAIL joins insertions that follow one another into one, so a
notice can come in the same insertion as the message before it, and the blank one in the same insertion as
the message after it; the font of the inserted text's end tells the notice, and where its run starts, the
message before it. That is read as the insertion is handled, by when the history may have changed again,
and only of what of the insertion it still holds where it was: Pidgin takes away nothing but a notice, a
message is there for good, so the lines of it still there are the message, and a notice that went before
the insertion was handled is not spoken. An invisible character may go from a message at once as well, as
was heard of a word joiner after the sender's name in conversations on Telegram, though not on WhatsApp,
so such characters are not compared. A notice is spoken each time it comes back, at most once in
TYPING_REPEAT_SECONDS for one conversation, until a message comes into it; the blank one is not spoken.
Removals are not spoken either, the notice's among them.

An application's app module asks for this with its speakChatHistory attribute, as Orca's script for an
application does; it is heard as reportDynamicContentChanges is (issue #155). What a message says is never
logged here: a message the user sent is written into the history as well.
"""

import collections
import time
import unicodedata

from logHandler import log

from .client import ROOT_PATH, AppHung, NodeGone

#: Seconds within which a typing notice is not spoken again for the same conversation.
TYPING_REPEAT_SECONDS = 10.0
#: Texts remembered, by key, for whether each is a conversation's history, and conversations for when
#: their typing notice was spoken last.
REMEMBERED_LIMIT = 200
#: Characters spoken at most for one message.
TEXT_LIMIT = 4000
#: The weight of the font of normal text; a typing notice's is lighter.
NORMAL_WEIGHT = 400
#: Ancestors walked at most from a history to the page tab holding it.
DEPTH_LIMIT = 16

#: Whether each text that an insertion came into is a conversation's history, by key.
_histories: collections.OrderedDict[tuple[str, str], bool] = collections.OrderedDict()
#: When a typing notice was spoken last, by the key of the history it was written into.
_typingSpoken: collections.OrderedDict[tuple[str, str], float] = collections.OrderedDict()


#: Highest processed insertion position in each Qt conversation.
#: Only offsets are retained, not message contents.
_qtEnds: collections.OrderedDict[tuple[str, str], int] = collections.OrderedDict()


def _qtText(text: str) -> str:
	return text.replace("\u2029", "\n").replace("\u2028", "\n")


def _handleKonversation(event) -> None:
	"""Speak new paragraphs, not Qt's formatting replacements."""
	import config

	from . import handler

	eventType, node, offset, length, inserted = event
	if offset < 0 or length <= 0:
		return
	c = _client()
	try:
		states = c.states(node)
		if (
			c.role(node) != "label"
			or not {"focusable", "multi-line", "read-only"} <= states
			or "editable" in states
			or not {"Text", "EditableText"} <= c.interfaces(node)
		):
			return
		parent = c.parent(node)
		if parent is None or c.role(parent) != "filler":
			return

		key = node.key
		count = c.characterCount(node)
		previousEnd = _qtEnds.get(key, 0)

		if eventType.startswith("object:text-changed:delete"):
			# Qt includes the document's terminating character when
			# clearing a transcript. Formatting replacements do not.
			if offset == 0 and length > previousEnd:
				_remember(_qtEnds, key, 0)
			elif count < previousEnd:
				_remember(_qtEnds, key, count)
			return

		if not eventType.startswith("object:text-changed:insert"):
			return
		if not isinstance(inserted, str) or not inserted.strip():
			return

		end = offset + length
		if offset < previousEnd:
			return

		# Qt reports an append at its original position even when
		# scrollback removal has already shifted the accessible text.
		# Only accept the shifted range when its contents agree.
		if end > count:
			if offset < count and offset != previousEnd:
				return
			offset = count - length
			end = count
			if offset < 0:
				return

		# Qt uses paragraph separators in events but newlines in GetText.
		if _qtText(c.text(node, offset, end)) != _qtText(inserted):
			return

		_remember(_qtEnds, key, end)

		if "showing" not in states:
			return
		if not config.conf["presentation"]["reportDynamicContentChanges"]:
			return
		if handler._isWithheldWhileLocked(node):
			return

		_queue(inserted, node, "a message", visibleOnly=True)
	except (AppHung, NodeGone):
		return


def _client():
	from . import client

	return client.client


def _remember(cache: collections.OrderedDict, key, value) -> None:
	cache[key] = value
	cache.move_to_end(key)
	if len(cache) > REMEMBERED_LIMIT:
		cache.popitem(last=False)


def _isInPageTab(node) -> bool:
	c = _client()
	current = node
	for _ in range(DEPTH_LIMIT):
		current = c.parent(current)
		if current is None or current.path == ROOT_PATH:
			return False
		if c.role(current) == "page tab":
			return True
	return False


def _isHistory(node) -> bool:
	"""Whether node is a conversation's history: a text of many lines, which is not editable, in a scroll
	pane, in a page tab. Each text is asked once, the entry a message is typed into among them."""
	known = _histories.get(node.key)
	if known is not None:
		return known
	c = _client()
	states = c.states(node)
	result = (
		"editable" not in states
		and "multi-line" in states
		and c.role(node) == "text"
		and (parent := c.parent(node)) is not None
		and c.role(parent) == "scroll pane"
		and _isInPageTab(parent)
	)
	_remember(_histories, node.key, result)
	return result


def _isNoticeFont(attributes: dict[str, str]) -> bool:
	"""Whether text with attributes is in a lighter font than a message, as a typing notice is."""
	try:
		return int(attributes.get("weight", NORMAL_WEIGHT)) < NORMAL_WEIGHT
	except ValueError:
		return False


def _startsLine(node, offset: int) -> bool:
	"""Whether the text at offset in node begins a line, as a typing notice does, where light text a buddy
	wrote comes after their name."""
	return offset == 0 or "\n" in _client().text(node, offset - 1, offset + 1)


def _isVisible(character: str) -> bool:
	"""Whether character is other than a format character, such as a word joiner."""
	return unicodedata.category(character) != "Cf"


def _stillThere(inserted: str, now: str) -> str:
	"""The lines of inserted that the history still holds where they were inserted, as it holds them, now
	being the history's text from the insertion's offset: all of them while nothing has changed since;
	those after a notice that was taken away, as the blank one that comes in one insertion with the
	message after it is; or those before a notice that was written over. Invisible characters may have
	gone from them. Empty when none is there."""
	if now == inserted:
		return inserted
	was = "".join(filter(_isVisible, inserted))
	left = "".join(filter(_isVisible, now))
	lines = [index for index, character in enumerate(was) if character == "\n"]
	after = next((index for index in (0, *lines) if left.startswith(was[index:])), len(was))
	before = next((index for index in reversed(lines) if left.startswith(was[:index])), 0)
	# Either way they are what now begins with.
	remaining = max(len(was) - after, before)
	if not remaining:
		return ""
	for index, character in enumerate(now):
		if _isVisible(character):
			if not remaining:
				return now[:index]
			remaining -= 1
	return now


def _parts(node, offset: int, inserted: str) -> tuple[str, str]:
	"""The message and the typing notice in the text inserted at offset, of what of it the history still
	holds there: the notice is the run at its end that is in a notice's font and begins a line, and the
	message what comes before it."""
	c = _client()
	kept = _stillThere(inserted, c.text(node, offset, offset + len(inserted)))
	if not kept.strip():
		return "", ""
	attributes, runStart, _runEnd = c.attributeRun(node, offset + len(kept) - 1)
	if not _isNoticeFont(attributes) or not _startsLine(node, runStart):
		return kept, ""
	split = max(runStart, offset) - offset
	return kept[:split], kept[split:]


def handle(obj, event) -> None:
	"""Speak the message and the typing notice that event says were written into a conversation's history,
	when obj's app module asks for it.

	:param obj: The NVDAObject for the event's source.
	:param event: The raw AT-SPI event, whose data is the text inserted.
	"""
	import config

	eventType, source, offset, _length, inserted = event
	appModule = getattr(obj, "appModule", None)
	if (
		getattr(appModule, "speakChatHistory", False)
		and getattr(appModule, "chatHistoryKind", None) == "konversation"
	):
		_handleKonversation(event)
		return
	if not eventType.startswith("object:text-changed:insert"):
		return
	if not getattr(getattr(obj, "appModule", None), "speakChatHistory", False):
		return
	if not isinstance(inserted, str) or not inserted.strip():
		return
	if not config.conf["presentation"]["reportDynamicContentChanges"]:
		return
	try:
		if not _isHistory(source):
			return
		message, notice = _parts(source, offset, inserted)
	except (AppHung, NodeGone):
		return
	key = source.key
	if message.strip():
		_typingSpoken.pop(key, None)
		_queue(message, source, "a message")
	if notice.strip():
		now = time.monotonic()
		spoken = _typingSpoken.get(key)
		if spoken is not None and now - spoken < TYPING_REPEAT_SECONDS:
			log.debug(
				f"Chat history of {source.busName}: a typing notice {now - spoken:.1f} s after the last"
			)
			return
		_remember(_typingSpoken, key, now)
		_queue(notice, source, "a typing notice")


def _queue(text: str, node, kind: str, visibleOnly: bool = False) -> None:
	import queueHandler

	# What it says is left out: a message the user sent is written into the history as well.
	log.debug(f"Chat history of {node.busName}: {kind}")
	queueHandler.queueFunction(
		queueHandler.eventQueue,
		_speak,
		" ".join(text.split())[:TEXT_LIMIT],
		node,
		visibleOnly,
	)


def _speak(text: str, node, visibleOnly: bool = False) -> None:
	import api
	import config
	import ui

	from . import handler

	# Asked again as it is spoken, as the setting, a lock or sleep mode may have begun since it was queued.
	if not config.conf["presentation"]["reportDynamicContentChanges"]:
		return
	if handler._isWithheldWhileLocked(node):
		return
	focus = api.getFocusObject()
	if focus is not None and focus.sleepMode == focus.SLEEP_FULL:
		return
	if visibleOnly:
		try:
			if "showing" not in _client().states(node):
				return
			if not handler._shouldAccept("textInsert", node):
				return
		except (AppHung, NodeGone):
			return
	ui.message(text)


def forget() -> None:
	_histories.clear()
	_typingSpoken.clear()
	_qtEnds.clear()
