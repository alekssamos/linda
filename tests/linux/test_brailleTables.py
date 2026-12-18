"""Discover distro-provided translation tables and recover from obsolete saved preferences."""

from pathlib import Path

import harness
from inputChild import BRAILLE_DOWN, BRAILLE_UP, PRELUDE


def test_installedTablesAndDirections(tmp_path: Path):
	tables = tmp_path / "tables"
	tables.mkdir()
	(tables / "braille-patterns.cti").write_text("sign \\x2801 1\n")
	(tables / "letters.uti").write_text("letter a 1\nletter b 12\n")
	(tables / "new.tbl").write_text(
		"#-display-name: Local output\n#+language:de\n#+language:en\n"
		"#+direction: forward\n#+contraction:partial\ninclude letters.uti\n",
	)
	(tables / "input.utb").write_text(
		"#-index-name: Local input\n#+language:en\n#+direction:backward\ninclude letters.uti\n",
	)
	(tables / "other.ctb").write_text("#+language:pl\ninclude letters.uti\n")
	(tables / "broken.ctb").write_text("#+language:en\ninclude missing.uti\n")
	(tables / "invalid.ctb").write_text("#+language:en\nbadOpcode a 1\n")
	(tables / "internal.ctb").write_text("letter c 14\n")
	done = harness.runChild(
		tmp_path,
		PRELUDE
		+ """
import config
config.conf["braille"]["display"] = "noBraille"
config.conf["braille"]["translationTable"] = "gone.utb"
config.conf["braille"]["inputTable"] = "broken.ctb"
"""
		+ BRAILLE_UP
		+ """
import louisHelper
def selected():
	return [handler.table.fileName, braille.input.handler.table.fileName]

first = selected()
config.conf["braille"]["translationTable"] = "input.utb"
config.conf["braille"]["inputTable"] = "new.tbl"
handler.handlePostConfigProfileSwitch()
braille.input.handler.handlePostConfigProfileSwitch()
result = {
	"first": first,
	"second": selected(),
	"saved": config.conf["braille"]["inputTable"],
	"tables": {
		t.fileName: [t.displayName, t.contracted, t.output, t.input] for t in brailleTables.listTables()
	},
	"cells": louisHelper.translate([handler.table.fileName], "ab")[0],
	"text": louisHelper.backTranslate([braille.input.handler.table.fileName], [1, 3]),
}
"""
		+ BRAILLE_DOWN,
		env={"LINDA_LOUIS_TABLES_DIR": str(tables), "LINDA_KEYS": "off"},
	)
	done.assertClean()
	assert done.value == {
		"first": ["new.tbl", "input.utb"],
		"second": ["new.tbl", "input.utb"],
		"saved": "new.tbl",
		"tables": {
			"new.tbl": ["Local output", True, True, False],
			"input.utb": ["Local input", False, False, True],
			"other.ctb": ["other.ctb", False, True, True],
		},
		"cells": [1, 3],
		"text": "ab",
	}


def test_wrapperAndMissingInputDirection(tmp_path: Path):
	tables = tmp_path / "tables"
	tables.mkdir()
	(tables / "braille-patterns.cti").write_text("sign \\x2801 1\n")
	(tables / "previous.ctb").write_text("letter a 1\n")
	(tables / "local.tbl").write_text(
		"#+language:pl\n#+direction:forward\ninclude previous.ctb\ninclude braille-patterns.cti\n",
	)
	done = harness.runChild(
		tmp_path,
		PRELUDE
		+ """
import config
config.conf["braille"]["display"] = "noBraille"
config.conf["braille"]["translationTable"] = "previous.ctb"
"""
		+ BRAILLE_UP
		+ """
result = [
	handler.table.fileName,
	config.conf["braille"]["translationTable"],
	braille.input.handler.table.input,
	[t.fileName for t in brailleTables.listTables() if t.input],
]
"""
		+ BRAILLE_DOWN,
		env={"LINDA_LOUIS_TABLES_DIR": str(tables), "LINDA_KEYS": "off"},
	)
	done.assertClean()
	assert done.value == ["local.tbl", "previous.ctb", False, []]


def test_noUsableTablesKeepsBrailleInitializationAndUpdatesSafe(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		PRELUDE
		+ """
import config
config.conf["braille"]["display"] = "noBraille"
"""
		+ BRAILLE_UP
		+ """
from braille.regions.base import TextRegion

region = TextRegion("example")
region.update()
result = [brailleTables.listTables(), region.brailleCells, braille.input.handler.table.input]
"""
		+ BRAILLE_DOWN,
		env={"LINDA_LOUIS_TABLES_DIR": str(tmp_path / "missing"), "LINDA_KEYS": "off"},
	)
	done.assertClean()
	assert done.value == [[], [], False]
