"""Accessibility support for Konversation IRC conversations on Linux."""

import appModuleHandler


class AppModule(appModuleHandler.AppModule):
	"""Konversation's read-only Qt conversation transcripts."""

	speakChatHistory = True
	chatHistoryKind = "konversation"
