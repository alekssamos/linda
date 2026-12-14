"""The directory of Python modules an installation keeps for Linda alone, which
linuxPlatform.installPaths names as LINDA_PRIVATE_MODULES_DIR: a distribution package installs there
what Linda needs newer than the distribution has, such as wxPython 4.3.2. bootstrap puts it on sys.path
ahead of the interpreter's site-packages, so a module there is the one imported. Run under the rig:

	meson devenv -C build --workdir "$PWD" tests/linux/rig python3 -m pytest tests/linux/test_privateModules.py
"""

from pathlib import Path

import harness

CHILD = """
import site
import sys

import fuzzysearch

sitePackages = [index for index, entry in enumerate(sys.path) if entry in site.getsitepackages()]
result = {
	"file": fuzzysearch.__file__,
	"index": sys.path.index(PRIVATE),
	"firstSitePackages": min(sitePackages, default=len(sys.path)),
}
"""


def test_aPrivateModuleIsImportedAheadOfTheInterpretersOwn(tmp_path: Path):
	private = tmp_path / "private"
	(private / "fuzzysearch").mkdir(parents=True)
	(private / "fuzzysearch" / "__init__.py").write_text("", encoding="utf-8")
	done = harness.runChild(
		tmp_path,
		f"PRIVATE = {str(private)!r}\n" + CHILD,
		prepare="bootstrap",
		env={"LINDA_PRIVATE_MODULES_DIR": str(private)},
	)
	done.assertClean()
	assert done.value["file"] == str(private / "fuzzysearch" / "__init__.py")
	assert done.value["index"] < done.value["firstSitePackages"]


def test_noPrivateDirectoryLeavesTheSearchPathAlone(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"import sys\nresult = [entry for entry in sys.path if 'private' in entry]\n",
		prepare="bootstrap",
		env={"LINDA_PRIVATE_MODULES_DIR": ""},
	)
	done.assertClean()
	assert done.value == []
