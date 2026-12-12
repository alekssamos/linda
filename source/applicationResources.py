"""Locate Linda's read-only application resources."""

import os
from pathlib import Path

from linuxPlatform import installSettings

_applicationDir = Path(__file__).resolve().parent


def _root(variable: str, default: Path) -> Path:
	value = installSettings.get(variable)
	if value is None:
		return default
	root = Path(value)
	if not root.is_absolute():
		raise ValueError(f"{variable} must name an absolute directory: {value!r}")
	return root


def dataPath(*parts: str) -> str:
	"""Return a path to an application data file or directory."""
	searchPath = installSettings.get("LINDA_DATA_DIRS")
	roots = [_applicationDir] if searchPath is None else [Path(root) for root in searchPath.split(os.pathsep)]
	searched = []
	for root in roots:
		if root.is_absolute():
			path = root.joinpath(*parts)
			searched.append(str(path))
			if path.exists():
				return str(path)
	raise FileNotFoundError(f"Linda resource {os.path.join(*parts)!r}: searched {searched}")


def gettextDir() -> str:
	return str(_root("LINDA_LOCALE_DIR", _applicationDir / "locale"))


def cldrDictionaries() -> dict[str, str]:
	"""Map locales to dictionaries in the configured CLDR directory."""
	root = _root("LINDA_CLDR_DIR", _applicationDir / "locale")
	flat = {path.stem: str(path) for path in root.glob("*.dic")}
	if flat:
		return flat
	canonical = {path.name.lower(): path.name for path in Path(dataPath("locale")).iterdir() if path.is_dir()}
	return {
		canonical.get(path.parent.name.lower(), path.parent.name): str(path)
		for path in root.glob("*/cldr.dic")
	}


def documentationPath(name: str, language: str | None = None) -> str | None:
	root = _root("LINDA_DOC_DIR", _applicationDir.parent / "user_docs")
	if language is None:
		if name == "copying.txt" and installSettings.get("LINDA_DATA_DIRS") is None:
			return str(_applicationDir.parent / name)
		if name == "copying.txt":
			return dataPath(name)
		return str(root / name)
	for locale in dict.fromkeys((language, language.split("_", 1)[0], "en")):
		path = root / locale / (Path(name).stem + ".html")
		if path.is_file():
			return str(path)
	return None
