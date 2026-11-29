"""The language a braille table declares, read from the table by liblouis itself.

The liblouis Python bindings NVDA ships for Linux wrap translate and backTranslate but not
lou_getTableInfo, so louisHelper asks the library the bindings loaded for it, through ctypes. A table
whose language goes unread is spoken in NVDA's own language, which is wrong for every table of
another one, and the read itself raised on every braille focus, which is how it was found.

nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_louisTableLanguage.py
"""

import harness


def test_table_language(tmp_path):
	"""A table's #+language directive comes back from louisHelper.getTableLanguage."""
	done = harness.runChild(
		tmp_path,
		"""
		import os.path

		import louisHelper

		result = louisHelper.getTableLanguage(os.path.join(os.environ["LINDA_LOUIS_TABLES_DIR"], "ru.ctb"))
		""",
	)
	done.assertClean()
	assert done.value == "ru"
