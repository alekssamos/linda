"""Exercise Linda's MathCAT with the Linux runtime: NVDA's MathCAT provider over source/libmathcat_py.py,
which loads the C interface of the build's own MathCAT (engine/crates/mathcat) with ctypes, so that
math is read on any Python version."""

from pathlib import Path

import harness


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
		result["navigationMathML"] = mathcat.GetNavigationMathML()[0]
		result["braille"] = bool(mathcat.GetBraille(node)) and bool(mathcat.GetNavigationBraille())
		try:
			mathcat.SetMathML("<math><mn>1</mn>")
		except OSError:
			result["mathmlError"] = True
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


def test_withoutTheLibraryImportingFailsAndMathIsLeftOut(tmp_path: Path):
	"""Without MathCAT's library, importing libmathcat_py fails as for a binding not installed, and the
	settings dialog leaves out the Math panel it cannot make."""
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
		env={"LINDA_MATHCAT_LIB": str(tmp_path / "missing.so")},
	)
	done.assertClean()
	assert done.value == {"importError": True, "hasMathCAT": False}
