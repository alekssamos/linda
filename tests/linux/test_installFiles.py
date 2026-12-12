"""source/install-files, the Python sources Meson installs, names every module in source/ and nothing that
is gone: a module added without it would be missing from every installed copy."""

from pathlib import Path

import harness

SOURCE = Path(harness.ROOT) / "source"
#: Modules kept out of an installation on purpose: test hooks install an inert copy from linux/.
NOT_INSTALLED = frozenset({"linuxPlatform/testHooks.py"})


def listed() -> list[str]:
	return (SOURCE / "install-files").read_text(encoding="utf-8").strip().split("\n")


def test_everyModuleIsInstalled():
	modules = {
		path.relative_to(SOURCE).as_posix()
		for path in SOURCE.rglob("*.py")
		if "__pycache__" not in path.parts
	}
	assert sorted(modules - set(listed()) - NOT_INSTALLED) == []


def test_everyListedFileExists():
	assert [name for name in listed() if not (SOURCE / name).is_file()] == []
