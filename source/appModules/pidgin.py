"""App module for Pidgin, a chat program drawn with GTK 2.

New messages in a conversation's history, and a buddy's typing notice, are spoken as they arrive, in the
conversation shown and in those in tabs behind it, as Orca's script for Pidgin speaks them, though only
while Pidgin is in front or holds the focus (linuxPlatform.atspi.chatLogs, issue #155).
"""

import appModuleHandler


class AppModule(appModuleHandler.AppModule):
	#: Speak what is written into a conversation's history.
	speakChatHistory = True
