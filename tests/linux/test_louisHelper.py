"""louisHelper with liblouis's Python bindings from before 3.35.0, as Debian 13 and Fedora ship, which
have no getTableInfo: a table's language is not known, and braille takes the interface language, where
every braille update once raised AttributeError (#198). Run under the rig:

	meson devenv -C build --workdir "$PWD" tests/linux/rig python3 -m pytest tests/linux/test_louisHelper.py
"""

from pathlib import Path

import harness

CHILD = """
import louis

import louisHelper

louisHelper.initialize()
known = louisHelper.getTableLanguage("en-ueb-g1.ctb")
if WITHOUT_TABLE_INFO:
	del louis.getTableInfo
result = [known, louisHelper.getTableLanguage("en-ueb-g1.ctb")]
"""


def test_tableLanguageIsUnknownWithoutGetTableInfo(tmp_path: Path):
	done = harness.runChild(tmp_path, "WITHOUT_TABLE_INFO = True\n" + CHILD, prepare="config")
	done.assertClean()
	assert done.value == ["en", None]


def test_tableLanguageIsReadWithGetTableInfo(tmp_path: Path):
	done = harness.runChild(tmp_path, "WITHOUT_TABLE_INFO = False\n" + CHILD, prepare="config")
	done.assertClean()
	assert done.value == ["en", "en"]
