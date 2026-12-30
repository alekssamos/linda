# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2008-2026 NV Access Limited, Joseph Lee, Babbage B.V., Julien Cochuyt, Leonard de Ruijter,
# Linda contributors
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Discover translation tables in Linda's configured Liblouis data directory."""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import louis


@dataclass(frozen=True)
class Table:
	name: str
	label: str
	languages: set[str]
	direction: str
	contracted: bool
	computer: bool
	region: str
	wrapped: str | None


def _read(path: Path) -> Table | None:
	# Several supported distributions have no louis.getTableInfo. Read the metadata header
	# directly, retaining repeated fields (e.g. Norwegian has no, nb and nn).
	fields = {}
	languages = set()
	wrapped = None
	with path.open(encoding="utf-8-sig", errors="replace") as stream:
		for line in stream:
			line = line.strip()
			if not line:
				continue
			if not line.startswith("#"):
				# Some releases moved the metadata to a .tbl wrapper around the original
				# translation table. Keep preferences saved under its former name working.
				if path.suffix == ".tbl" and line.startswith("include "):
					rest = [
						part.strip() for part in stream if part.strip() and not part.lstrip().startswith("#")
					]
					if rest in ([], ["include braille-patterns.cti"]):
						wrapped = line.split()[1]
				break
			if not line.startswith(("#+", "#-")):
				continue
			key, _, value = line[2:].partition(":")
			value = value.strip()
			if not value:
				continue
			if line.startswith("#-") and key not in ("display-name", "index-name", "name"):
				continue
			if key in ("language", "locale"):
				languages.add(value.replace("-", "_").lower())
			fields.setdefault(key, value)
	if not languages:
		return None
	direction = fields.get("direction", "both")
	if direction not in ("forward", "backward", "both"):
		return None
	return Table(
		name=path.name,
		label=fields.get("display-name") or fields.get("index-name") or fields.get("name") or path.name,
		languages=languages,
		direction=direction,
		contracted=fields.get("contraction") in ("full", "partial"),
		computer=fields.get("type") == "computer",
		region=fields.get("region", "").replace("-", "_").lower(),
		wrapped=wrapped,
	)


def discover(directory: str) -> Iterator[Table]:
	if not directory or not os.path.isdir(directory):
		return
	try:
		paths = sorted(Path(directory).iterdir())
	except OSError:
		return
	for path in paths:
		if path.suffix not in (".ctb", ".utb", ".tbl") or not path.is_file():
			continue
		try:
			table = _read(path)
		except OSError:
			continue
		if table:
			yield table


def canLoad(directory: str, name: str) -> bool:
	try:
		louis.checkTable([os.path.join(directory, name), os.path.join(directory, "braille-patterns.cti")])
	except RuntimeError:
		return False
	return True


def checkAll(directory: str, names: list[str]) -> set[str]:
	# Liblouis caches every compiled table until lou_free. Keep the picker's full sweep
	# (over 100 MiB) out of the screen reader's cache and off the normal startup path.
	result = subprocess.run(
		[sys.executable, __file__, directory, *names],
		env={**os.environ, "LOUIS_TABLEPATH": directory},
		stdout=subprocess.PIPE,
		check=True,
		timeout=15,
	)
	return set(json.loads(result.stdout))


if __name__ == "__main__":
	louis.setLogLevel(louis.LOG_OFF)
	print(json.dumps([name for name in sys.argv[2:] if canLoad(sys.argv[1], name)]))
