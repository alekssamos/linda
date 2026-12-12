"""The LINDA_ variables that say where the native pieces are, and the values an installation fixed for
them when it was built.

The Meson build writes linuxPlatform.installPaths into the tree it installs, with the libraries it
built and the eSpeak NG, ICU and openevv it was given. A checkout has no such module, so there only
the environment counts. A variable that is set wins over the installed value, an empty one included,
because the dev shell and the tests name their own builds and switch pieces off that way.
"""

import os
import runpy
from pathlib import Path

_configDir = os.environ.get("LINDA_BUILD_CONFIG_DIR")
if _configDir is None:
	try:
		from linuxPlatform.installPaths import values as _installed
	except ModuleNotFoundError as error:
		if error.name != "linuxPlatform.installPaths":
			raise
		_installed = {}
else:
	_installed = runpy.run_path(str(Path(_configDir) / "installPaths.py"))["values"]


def get(variable: str) -> str | None:
	"""The variable's value from the environment, or else what the installation fixed for it."""
	if variable in os.environ:
		return os.environ[variable]
	return _installed.get(variable)


def getInstalled(variable: str) -> str | None:
	"""Return the installation value when running from an installed application."""
	return _installed.get(variable) if _configDir is None else None


def privateLibraryPath(filename: str, legacyVariable: str) -> str | None:
	"""Resolve a private library using the configured directory or a legacy file override."""
	if legacyVariable in os.environ:
		return os.environ[legacyVariable]
	directory = get("LINDA_LIB_DIR")
	return os.path.join(directory, filename) if directory else None
