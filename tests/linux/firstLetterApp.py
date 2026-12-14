"""The first-letter fixture, tests/linux/fixtures/apps/firstLetter.py: its window's title, the pause that
starts a new search, and where its lists have their cursors."""

import json
import subprocess

TITLE = "First letter window"
#: Seconds after which the next character starts a new search: NVDAObjects.AtSpi.typeAhead.TIMEOUT, and
#: a little more. Characters typed within it make a prefix, so "b", "b", "c" finds what begins "bbc".
NEW_SEARCH = 1.2


def appState(app: subprocess.Popen) -> dict:
	"""Where the fixture's lists have their cursors and selections, as GTK has them."""
	assert app.stdin is not None and app.stdout is not None
	app.stdin.write("state\n")
	app.stdin.flush()
	while True:
		line = app.stdout.readline()
		assert line, "the fixture quit"
		if line.startswith("{"):
			return json.loads(line)
