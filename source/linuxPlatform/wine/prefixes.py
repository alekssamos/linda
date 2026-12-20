"""Find initialized Wine prefixes without launching their runners or changing the prefixes."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from . import setup


@dataclass(frozen=True)
class Prefix:
	path: Path
	name: str
	source: str
	arch: str
	registered: bool
	configured: bool
	installShims: bool
	loader: Path | None


def _lines(path: Path) -> Iterator[str]:
	try:
		with path.open(encoding="utf-8", errors="replace") as stream:
			yield from stream
	except OSError:
		return


def _vdfValues(path: Path, key: str) -> Iterator[str]:
	for line in _lines(path):
		match = re.match(r'\s*"([^"]+)"\s+"([^"]+)"', line)
		if match and match[1] == key:
			yield match[2].replace("\\\\", "\\")


def _steamLibraries(home: Path, data: Path) -> Iterator[Path]:
	seen = set()
	for root in (
		data / "Steam",
		home / ".steam/steam",
		home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
	):
		vdf = root / "steamapps/libraryfolders.vdf"
		for library in (root, *map(Path, _vdfValues(vdf, "path"))):
			if library.is_absolute() and library.is_dir() and (real := os.path.realpath(library)) not in seen:
				seen.add(real)
				yield library / "steamapps"


def _candidates(custom: Iterable[Path]) -> Iterator[tuple[Path, str, str]]:
	home = Path.home()
	data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
	config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
	for root in setup.bottlesRoots():
		for bottle in (root / "bottles").glob("*"):
			yield bottle, setup.bottleSettings(bottle).get("Name") or bottle.name, "Bottles"
	for apps in _steamLibraries(home, data):
		for app in (apps / "compatdata").glob("*"):
			if app.name.isdecimal():
				manifest = apps / f"appmanifest_{app.name}.acf"
				name = next(_vdfValues(manifest, "name"), f"App {app.name}")
				yield app / "pfx", name, "Steam / Proton"
	flatpaks = home / ".var/app"
	for root in (data, config, flatpaks / "net.lutris.Lutris/data", flatpaks / "net.lutris.Lutris/config"):
		for yml in (root / "lutris/games").glob("*.yml"):
			fields = {}
			for line in _lines(yml):
				key, _, value = line.strip().partition(":")
				if key in ("name", "prefix") and value.strip():
					fields[key] = value.strip().strip("'\"")
			if value := fields.get("prefix"):
				yield Path(os.path.expanduser(value)), fields.get("name") or yml.stem, "Lutris"
	for root in (config, flatpaks / "com.heroicgameslauncher.hgl/config"):
		for file in (root / "heroic/GamesConfig").glob("*.json"):
			try:
				settings = json.loads(file.read_text(encoding="utf-8"))
			except (OSError, ValueError):
				continue
			if isinstance(settings, dict):
				for game in settings.values():
					if isinstance(game, dict) and isinstance(game.get("winePrefix"), str):
						path = Path(os.path.expanduser(game["winePrefix"]))
						yield path, path.name, "Heroic"
	for prefix in (home / "Games/Heroic/Prefixes").glob("*"):
		yield prefix, prefix.name, "Heroic"
	if winePrefix := os.environ.get("WINEPREFIX"):
		path = Path(os.path.expanduser(winePrefix))
		yield path, path.name, "Wine"
	for path in (setup.resolvePrefix(), home / ".wine", *map(Path, setup._loadRegisteredPrefixes()), *custom):
		yield path, path.name, "Wine"


def isPrefix(path: Path) -> bool:
	return path.is_absolute() and (path / "system.reg").is_file() and (path / "drive_c").is_dir()


def scanPrefixes(custom: Iterable[Path] = ()) -> list[Prefix]:
	"""Resolve each prefix once, preferring launcher names to aliases and manual entries."""
	found = {}
	flatpaks = Path.home() / ".var/app"
	for path, name, source in _candidates(custom):
		if not isPrefix(path) or (real := os.path.realpath(path)) in found:
			continue
		steam = source == "Steam / Proton"
		if path != flatpaks and path.is_relative_to(flatpaks):
			source += f" ({path.relative_to(flatpaks).parts[0]})"
		arch = setup.detectPrefixArch(path, env={})
		marker = setup.readSetupMarker(path) or {}
		try:
			runner = setup.resolveRunner(path)
			loader = Path(runner.wine) if not steam or runner.isProton else None
		except (OSError, ValueError):
			loader = None
		found[real] = Prefix(
			path,
			name,
			source,
			arch,
			bool(marker.get("servicesRegistered")),
			not setup._servicesNeedRegUpdate(path, arch),
			marker.get("installShims") is not False,
			loader,
		)
	return sorted(found.values(), key=lambda entry: (entry.name.casefold(), entry.path))
