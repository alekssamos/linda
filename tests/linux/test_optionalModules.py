"""Linda without the modules a distribution may not package: fast_diff_match_patch, fuzzysearch and
bleak. Each is made unimportable in a child, as it is where it is not installed, and what uses it
carries on without it. Run under the rig:

	meson devenv -C build --workdir "$PWD" tests/linux/rig python3 -m pytest tests/linux/test_optionalModules.py
"""

from pathlib import Path

import harness
import pytest

#: Run before the code under test, so that importing the named module raises ImportError.
WITHOUT = """
import sys

for name in MISSING:
	sys.modules[name] = None
"""

DIFF = """
import config
import diffHandler

results = []
for setting in ("auto", "dmp", "difflib"):
	config.conf["terminals"]["diffAlgo"] = setting
	results.append([type(diffHandler.prefer_dmp()).__name__, type(diffHandler.prefer_difflib()).__name__])
results.append(diffHandler.prefer_dmp().diff("one\\ntwo\\n", "one\\n"))
result = results
"""

SEARCH = """
from types import SimpleNamespace

from gui.addonStoreGui.viewModels.addonList import AddonListItemVM

item = SimpleNamespace(model=SimpleNamespace(displayName="Clock"), searchableText="clock tells the time")
result = [AddonListItemVM.searchRank(item, term) for term in ("clock", "time", "clokc", "tiem")]
"""

BLE = """
import hwIo

hwIo.initialize()
hwIo.terminate()
result = hwIo.ble is None
"""


@pytest.mark.parametrize("missing", [True, False])
def test_diffingFallsBackToDifflibWithoutDiffMatchPatch(tmp_path: Path, missing: bool):
	prelude = f"MISSING = {['fast_diff_match_patch'] if missing else []!r}\n" + WITHOUT
	done = harness.runChild(tmp_path, prelude + DIFF, prepare="config")
	done.assertClean()
	if missing:
		assert done.value[:3] == [["Difflib", "Difflib"]] * 3
	else:
		assert done.value[:3] == [
			["DiffMatchPatch", "Difflib"],
			["DiffMatchPatch", "DiffMatchPatch"],
			["Difflib", "Difflib"],
		]
	assert done.value[3] == ["two"]


@pytest.mark.parametrize("missing", [True, False])
def test_addonSearchMatchesTextAsTypedWithoutFuzzysearch(tmp_path: Path, missing: bool):
	prelude = f"MISSING = {['fuzzysearch'] if missing else []!r}\n" + WITHOUT
	done = harness.runChild(tmp_path, prelude + SEARCH, prepare="config")
	done.assertClean()
	exact, inText, nameTypo, textTypo = done.value
	assert (exact, inText) == (1.0, 0.99)
	if missing:
		assert (nameTypo, textTypo) == (0.0, 0.0)
	else:
		assert nameTypo > 0 and textTypo > 0


def test_hardwareIoStartsWithoutBleak(tmp_path: Path):
	prelude = "MISSING = ['bleak']\n" + WITHOUT
	done = harness.runChild(tmp_path, prelude + BLE, prepare="config")
	done.assertClean()
	assert done.value is True
