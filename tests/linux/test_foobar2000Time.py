"""foobar2000's app module reads the time it shows, which can count days, with strptime. A day of the month
without a year, which Python 3.13 and 3.14 warn of, is an error from 3.15 (python/cpython#70647), and
every time with days then went unread. Warnings are made errors here, so the test fails on 3.13 as well.
Run under the rig:

	meson devenv -C build --workdir "$PWD" tests/linux/rig python3 -m pytest tests/linux/test_foobar2000Time.py
"""

from pathlib import Path

import harness

CHILD = r"""
import warnings

from appModules import foobar2000

with warnings.catch_warnings():
	warnings.simplefilter("error")
	result = [
		str(foobar2000._parseTimeStrToTimeDelta(text))
		for text in ("1d 23:54:33", "31d 00:00:01", "23:54:33", "4:05", "7")
	]
"""


def test_timesWithDaysAreRead(tmp_path: Path):
	done = harness.runChild(tmp_path, CHILD, prepare="config")
	done.assertClean()
	assert done.value == ["1 day, 23:54:33", "31 days, 0:00:01", "23:54:33", "0:04:05", "0:00:07"]
