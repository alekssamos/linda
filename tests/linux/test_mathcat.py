"""Exercise the NVDA MathCAT provider over the separately packaged MathCATForC runtime."""

import os
from pathlib import Path

import harness
import pytest


def test_mathcatRegistersAndPresentsMath(tmp_path: Path):
	done = harness.runChild(
		tmp_path,
		"""
		import NVDAHelper
		import gui
		import mathPres
		import libmathcat_py
		from mathPres._navNodeMapping import prepareMathMlForNavigation
		from mathPres.MathCAT import localization

		mathPres.initialize()
		assert mathPres.speechProvider
		assert mathPres.brailleProvider
		assert mathPres.interactionProvider
		assert localization.getSpeechStyles("en")
		math = "<math><mn>2</mn><mo>+</mo><mn>3</mn></math>"
		assert prepareMathMlForNavigation(math, object()) == (math, {})
		braille = mathPres.brailleProvider.getBrailleForMathMl(math)
		libmathcat_py.SetPreference("TTS", "None")
		libmathcat_py.SetMathML(math)
		result = {"speech": libmathcat_py.GetSpokenText(), "braille": braille}
		""",
	)
	done.assertClean()
	assert "2 plus 3" in done.value["speech"]
	assert done.value["braille"].strip()


def test_theInterfaceIsMathCATForPythons(tmp_path: Path):
	"""What NVDA's code relies on in MathCATForPython's module: errors as OSError, navigation as an id or
	MathML with an offset, preferences read back, and text in and out as str, beyond ASCII too."""
	done = harness.runChild(
		tmp_path,
		"""
		import libmathcat_py as mathcat
		from NVDAState import ReadPaths

		result = {"version": mathcat.GetVersion()}
		mathcat.SetRulesDir(ReadPaths.mathCATDir + "/Rules")
		try:
			mathcat.SetRulesDir("/nonexistent/Rules")
		except OSError as error:
			result["rulesError"] = str(error)
		mathcat.SetRulesDir(ReadPaths.mathCATDir + "/Rules")
		mathcat.SetPreference("TTS", "None")
		mathcat.SetPreference("Language", "en")
		result["language"] = mathcat.GetPreference("Language")
		annotated = mathcat.SetMathML("<math><mi>π</mi><mo>+</mo><mn>1</mn></math>")
		result["ids"] = "id='" in annotated
		result["speech"] = mathcat.GetSpokenText()
		result["zoomIn"] = mathcat.DoNavigateCommand("ZoomIn")
		node, offset = mathcat.GetNavigationMathMLId()
		result["navigation"] = [type(node).__name__, type(offset).__name__, bool(node)]
		markup, markupOffset = mathcat.GetNavigationMathML()
		assert offset == markupOffset
		assert node in markup
		result["navigationMathML"] = markup
		result["braille"] = bool(mathcat.GetBraille(node)) and bool(mathcat.GetNavigationBraille())
		try:
			mathcat.SetMathML("<math><mn>1</mn>")
		except OSError:
			result["mathmlError"] = True
		# GetError must be consumed so a failed parse cannot poison subsequent operations.
		mathcat.SetMathML("<math><mn>9</mn></math>")
		result["recovered"] = mathcat.GetSpokenText()
		""",
	)
	done.assertClean()
	assert done.value["version"] == "0.7.2"
	assert done.value["rulesError"]
	assert done.value["language"] == "en"
	assert done.value["ids"]
	assert "pi plus 1" in done.value["speech"]
	assert "pi" in done.value["zoomIn"]
	assert done.value["navigation"] == ["str", "int", True]
	assert "π" in done.value["navigationMathML"]
	assert done.value["braille"]
	assert done.value.get("mathmlError")
	assert done.value["recovered"] == "9"


def test_ownedStringsAndNonzeroOffsets(tmp_path: Path):
	"""Real rules usually return zero offsets. Exercise nonzero offsets and both error strings."""
	done = harness.runChild(
		tmp_path,
		"""
		import ctypes
		from unittest.mock import Mock
		import libmathcat_py as mathcat

		buffers = [ctypes.create_string_buffer(value) for value in (b"node", b"<mi>x</mi>", b"", b"bad")]
		node, markup, empty, error = map(ctypes.addressof, buffers)
		library = mathcat._library = Mock()
		library.GetNavigationLocation.return_value = mathcat._NavigationLocation(node, 7)
		library.GetNavigationMathML.return_value = markup
		library.GetNavigationMathMLOffset.return_value = 7
		library.GetPreference.return_value = empty
		library.GetError.return_value = error
		assert mathcat.GetNavigationMathMLId() == ("node", 7)
		assert mathcat.GetNavigationMathML() == ("<mi>x</mi>", 7)
		try:
			mathcat.GetPreference("missing")
		except OSError as exc:
			assert str(exc) == "bad"
		else:
			raise AssertionError("MathCAT failure went unreported")
		result = [call.args[0] for call in library.FreeMathCATString.call_args_list] == [
			node, markup, empty, error
		]
		""",
	)
	done.assertClean()
	assert done.value


@pytest.mark.parametrize("missing", [True, False], ids=["missing", "incompatible"])
def test_withoutTheLibraryImportingFailsAndMathIsLeftOut(tmp_path: Path, missing: bool):
	"""Without MathCAT's library, importing libmathcat_py fails as for a binding not installed, and the
	settings dialog leaves out the Math panel it cannot make."""
	path = tmp_path / "mathcat.so"
	if not missing:
		# A library that loads but does not implement the C interface.
		path = Path(os.environ["LINDA_VBUF_LIB"])
	done = harness.runChild(
		tmp_path,
		"""
		try:
			import libmathcat_py
		except ImportError:
			result = {"importError": True}
		import gui
		from linuxPlatform import ownGui

		result["hasMathCAT"] = ownGui._hasMathCAT()
		""",
		env={"LINDA_MATHCAT_LIB": str(path)},
	)
	done.assertClean()
	assert done.value == {"importError": True, "hasMathCAT": False}
