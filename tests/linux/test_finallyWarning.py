"""NVDA's own code returns from a few finally blocks, meaning to, which Python 3.14 warns of as it
compiles each module (PEP 765): Linda runs without bytecode, so the warning was printed at every start.
bootstrap quiets that warning and no other. Run under the rig:

	meson devenv -C build --workdir "$PWD" tests/linux/rig python3 -m pytest tests/linux/test_finallyWarning.py
"""

from pathlib import Path

import harness

CHILD = r"""
import warnings

RETURN_IN_FINALLY = "def f():\n\ttry:\n\t\tpass\n\tfinally:\n\t\treturn 1\n"
BAD_ESCAPE = "x = '\\d'\n"
with warnings.catch_warnings(record=True) as caught:
	warnings.simplefilter("default")
	from linuxPlatform import bootstrap

	bootstrap.install()
	compile(RETURN_IN_FINALLY, "finally.py", "exec")
	compile(BAD_ESCAPE, "escape.py", "exec")
result = [warning.filename for warning in caught if issubclass(warning.category, SyntaxWarning)]
"""


def test_onlyTheFinallyWarningIsQuiet(tmp_path: Path):
	done = harness.runChild(tmp_path, CHILD, prepare="none")
	done.assertClean()
	assert done.value == ["escape.py"]
