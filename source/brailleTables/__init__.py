# A part of NonVisual Desktop Access (NVDA)
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.
# Copyright (C) 2008-2024 NV Access Limited, Joseph Lee, Babbage B.V., Julien Cochuyt, Leonard de Ruijter

"""Manages information about available braille translation tables."""

import collections  # noqa: I001
import itertools
import os
import subprocess
from collections.abc import Iterator
from enum import Enum, StrEnum, auto
from locale import strxfrm
from typing import NamedTuple

from configobj import ConfigObj, flatten_errors
from configobj.validate import Validator

import config
import globalVars
from linuxPlatform import installSettings
from logHandler import log
import languageHandler

from . import __tables

TABLES_DIR = installSettings.get("LINDA_LOUIS_TABLES_DIR") or ""
"""The directory in which liblouis braille tables are located."""

DEFAULT_TABLE = "en-ueb-g1.ctb"
"""The default braille table."""


class TableSource(StrEnum):
	BUILTIN = "builtin"
	"""The name of the builtin table source"""
	SCRATCHPAD = "scratchpad"
	"""The name of the scratchpad table source"""


class TableType(Enum):
	INPUT = auto()
	"""Input type for braille tables for back-translation"""
	OUTPUT = auto()
	"""Output type for braille tables for translation"""


_tablesDirs = collections.ChainMap(
	{
		TableSource.BUILTIN: TABLES_DIR,
	},
)
"""Chainmap of directories for braille tables lookup, including custom tables."""


class BrailleTable(NamedTuple):
	"""Information about a braille table."""

	fileName: str
	"""The file name of the table."""

	displayName: str
	"""The name of the table as displayed to the user. This should be translatable."""

	contracted: bool = False
	"""True if the table is contracted, False if uncontracted."""

	output: bool = True
	"""True if this table can be used for output, False if not."""

	input: bool = True
	"""True if this table can be used for input, False if not."""

	source: str = TableSource.BUILTIN
	"""An identifier describing the source of the table.
	This defaults to C{TableSource.BUILTIN}, but is set to the name of the add-on or "scratchpad",
	depending on its source.
	"""


_tables = collections.ChainMap()
"""Maps file names to L{BrailleTable} objects.
The parent map will be loaded at import time with the builtin tables.
The first map will be loaded when calling L{initialize} with the custom tables,
and cleared when calling L{terminate}.
"""

_inputTableForLangs: dict[str, str] = dict()  # noqa: C408
"""Maps languages to input L{BrailleTable.fileName}."""

_outputTableForLangs: dict[str, str] = dict()  # noqa: C408
"""Maps languages to output L{BrailleTable.fileName}."""


def _priority(table: __tables.Table):
	# Prefer an uncontracted literary table. Avoid choosing another region's variant
	# just because its file name comes first.
	return (table.contracted, table.computer, bool(table.region), table.name != DEFAULT_TABLE, table.name)


_builtins = {table.name: table for table in sorted(__tables.discover(TABLES_DIR), key=_priority)}
_wrappers = {table.wrapped: table.name for table in _builtins.values() if table.wrapped}
_loadable: dict[str, bool] = {}


def _canLoad(table: BrailleTable) -> bool:
	if table.source != TableSource.BUILTIN or table.fileName not in _builtins:
		return True
	if table.fileName not in _loadable:
		_loadable[table.fileName] = __tables.canLoad(TABLES_DIR, table.fileName)
	return _loadable[table.fileName]


def _candidates(tableType: TableType) -> Iterator[str]:
	match tableType:
		case TableType.INPUT:
			langDict = _inputTableForLangs
		case TableType.OUTPUT:
			langDict = _outputTableForLangs
		case _:
			raise ValueError(f"Unknown tableType: {tableType}")
	lang = languageHandler.getLanguage()
	base = lang.split("_")[0]
	for key in (lang, base):
		if key in langDict:
			yield langDict[key]

	lang, base = lang.lower(), base.lower()
	for table in _builtins.values():
		if lang in table.languages or (table.region == lang and base in table.languages):
			yield table.name
	if lang != base:
		for table in _builtins.values():
			if base in table.languages:
				yield table.name
	yield DEFAULT_TABLE
	yield from _tables


def getConfiguredTable(fileName: str, tableType: TableType) -> BrailleTable:
	"""Use the saved preference if possible, otherwise select a usable table for this direction."""
	for name in itertools.chain((fileName,), _candidates(tableType)):
		if name == "auto":
			continue
		try:
			table = getTable(name)
		except LookupError:
			continue
		supported = table.input if tableType == TableType.INPUT else table.output
		if supported:
			return table
	# Even an installation with no usable braille data must still start and provide speech.
	return BrailleTable("", _("Unavailable"), output=False, input=False)


def getDefaultTableForCurLang(tableType: TableType) -> str:
	"""Get the automatic table for the current interface language and direction."""
	return getConfiguredTable("auto", tableType).fileName


def addTable(
	fileName: str,
	displayName: str,
	contracted: bool = False,
	output: bool = True,
	input: bool = True,
	source: str = TableSource.BUILTIN,
	inputForLangs: set[str] | None = None,
	outputForLangs: set[str] | None = None,
):
	"""Register a braille translation table.
	At least one of C{input} or C{output} must be C{True}.
	:param fileName: The file name of the table.
	:param displayname: The name of the table as displayed to the user. This should be translatable.
	:param contracted: True if the table is contracted, False if uncontracted.
	:param output: True if this table can be used for output, False if not.
	:param input: True if this table can be used for input, False if not.
	:param source: An identifier describing the source of the table.
	:param inputForLangs: A set of languages available in NVDA or C{None}.
	:param outputForLangs: A set of languages available in NVDA or C{None}.
	"""
	if not output and not input:
		raise ValueError("input and output cannot both be False")
	table = BrailleTable(fileName, displayName, contracted, output, input, source)
	_tables[fileName] = table
	if inputForLangs is not None:
		for lang in inputForLangs:
			if lang in _inputTableForLangs:
				log.warning(
					f"input table lang {lang} already set to {_inputTableForLangs[lang]} overwriting to {table.fileName}",
				)
			_inputTableForLangs[lang] = table.fileName
	if outputForLangs is not None:
		for lang in outputForLangs:
			if lang in _outputTableForLangs:
				log.warning(
					f"output table lang {lang} already set to {_outputTableForLangs[lang]} overwriting to {table.fileName}",
				)
			_outputTableForLangs[lang] = table.fileName


def getTable(fileName: str) -> BrailleTable:
	"""Get information about a table given its file name.
	@return: The table information.
	@raise LookupError: If there is no table registered with this file name.
	"""
	if fileName == "auto":
		return getConfiguredTable("auto", TableType.OUTPUT)
	if fileName not in _tables:
		fileName = _wrappers.get(fileName, fileName)
	table = _tables[fileName]
	if not _canLoad(table):
		raise KeyError(fileName)
	return table


def listTables() -> list[BrailleTable]:
	"""List all registered braille tables.
	@return: A list of braille tables.
	"""
	unchecked = [name for name in _builtins if name not in _loadable]
	if unchecked:
		try:
			available = __tables.checkAll(TABLES_DIR, unchecked)
		except (OSError, subprocess.SubprocessError, ValueError):
			# Do not retry a crashed or timed-out compiler in the screen reader.
			log.debugWarning("Could not check installed braille tables", exc_info=True)
		else:
			_loadable.update({name: name in available for name in unchecked})
	return sorted(
		(
			table
			for table in _tables.values()
			if table.source != TableSource.BUILTIN
			or _loadable.get(table.fileName, table.fileName not in _builtins)
		),
		key=lambda table: (table.source != TableSource.BUILTIN, strxfrm(table.displayName)),
	)


#: Maps old table names to new table names for tables renamed in newer versions of liblouis.
RENAMED_TABLES = {
	"No-No-g0.utb": "no-no-g0.utb",
	"No-No-g1.ctb": "no-no-g1.ctb",
	"No-No-g2.ctb": "no-no-g2.ctb",
	"No-No-g3.ctb": "no-no-g3.ctb",
	"Pt-Pt-g1.utb": "pt-pt-g1.utb",
	"Pt-Pt-g2.ctb": "pt-pt-g2.ctb",
	"Se-Se.ctb": "se-se.ctb",
	"ar-fa.utb": "fa-ir-g1.utb",
	"da-dk-g16.utb": "da-dk-g16.ctb",
	"da-dk-g18.utb": "da-dk-g18.ctb",
	"de-de-g0.utb": "de-g0.utb",
	"de-de-g1.ctb": "de-g1.ctb",
	"de-de-g2.ctb": "de-g2.ctb",
	"de-g0-bidi.utb": "de-g0-detailed.utb",
	"de-g1-bidi.ctb": "de-g1-detailed.ctb",
	"en-us-comp8.ctb": "en-us-comp8-ext.utb",
	"fr-ca-g1.utb": "fr-bfu-comp6.utb",
	"Fr-Ca-g2.ctb": "fr-bfu-g2.ctb",
	"gr-bb.ctb": "grc-international-en.utb",
	"gr-gr-g1.utb": "el.ctb",
	"he.ctb": "he-IL-comp8.utb",
	"hr.ctb": "hr-comp8.utb",
	"lt.ctb": "lt-8dot.utb",
	"mn-MN.utb": "mn-MN-g1.utb",
	"nl-BE-g0.utb": "nl-NL-g0.utb",
	"nl-NL-g1.ctb": "nl-NL-g0.utb",
	"no-no.ctb": "no-no-8dot.utb",
	"no-no-comp8.ctb": "no-no-8dot.utb",
	"ru-compbrl.ctb": "ru-comp6.utb",
	"ru.ctb": "ru-comp8.utb",
	"ru-ru-g1.utb": "ru-litbrl-detailed.utb",
	"Se-Se-g1.utb": "sv-g0.utb",
	"sk-sk-g1.utb": "sk-g1.ctb",
	"UEBC-g1.ctb": "en-ueb-g1.ctb",
	"UEBC-g2.ctb": "en-ueb-g2.ctb",
	"vi-g1.ctb": "vi-vn-g1.ctb",
}


for _table in _builtins.values():
	addTable(
		_table.name,
		_table.label,
		contracted=_table.contracted,
		input=_table.direction != "forward",
		output=_table.direction != "backward",
	)

# Add new first maps for the custom tables - provided in the scratchpad directory
# and/or by addons.
_tables = _tables.new_child()
_tablesDirs = _tablesDirs.new_child()


def _loadTablesFromManifestSection(source: str, directory: str, tablesDict: dict):
	for fileName, tableConfig in tablesDict.items():
		addTable(
			fileName=fileName,
			displayName=tableConfig["displayName"],
			contracted=tableConfig["contracted"],
			input=tableConfig["input"],
			output=tableConfig["output"],
			source=source,
		)


def initialize():
	# Install the configured resolver before the input handler tests its saved table.
	import louisHelper

	louisHelper.initialize()
	if config.isAppX or globalVars.appArgs.disableAddons:
		return
	# The builtin tables were added at import time to the parent map.
	# Now, add the custom tables to the first map.
	import addonHandler

	for addon in addonHandler.getRunningAddons():
		try:
			tablesDict = addon.manifest.get("brailleTables")
			if not tablesDict:
				continue
			log.debug(f"Found {len(tablesDict)} braille table entries in manifest for add-on {addon.name!r}")
			directory = os.path.join(addon.path, "brailleTables")
			if os.path.isdir(directory):
				_tablesDirs[addon.name] = directory
			_loadTablesFromManifestSection(addon.name, directory, tablesDict)
		except Exception:
			log.exception(f"Error while applying custom braille tables config from addon {addon.name!r}")

	# Load the custom tables from the scratchpad last so it takes precedence over add-ons
	if not globalVars.appArgs.secure and config.conf["development"]["enableScratchpadDir"]:
		scratchpad = config.getScratchpadDir()
		directory = os.path.join(scratchpad, "brailleTables")
		if os.path.isdir(directory):
			manifestPath = os.path.join(scratchpad, addonHandler.MANIFEST_FILENAME)
			if not os.path.isfile(manifestPath):
				return
			_tablesDirs[TableSource.SCRATCHPAD] = directory
			configspec = {"brailleTables": addonHandler.AddonManifest.configspec["brailleTables"]}
			try:
				with open(manifestPath, "rb") as file:
					manifest = ConfigObj(file, configspec=configspec)
					section = manifest.get("brailleTables")
					if not section:
						return
					if (res := manifest.validate(Validator(), preserve_errors=True)) is not True:
						raise ValueError(f"Errors in scratchpad manifest: {flatten_errors(manifest, res)}")
					log.debug(f"Found {len(section)} braille table entries in manifest for scratchpad")
					_loadTablesFromManifestSection(TableSource.SCRATCHPAD, directory, section)
			except Exception:
				log.exception(
					"Error while applying custom braille tables config from scratchpad manifest: "
					f"{manifestPath}",
				)


def terminate():
	import louisHelper

	louisHelper.terminate()
	# Clear all the custom tables, preserving only the builtin ones.
	_tablesDirs.clear()
	_tables.clear()
	_loadable.clear()
