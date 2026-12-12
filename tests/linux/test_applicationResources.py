"""Resource lookup checks that need neither a desktop nor a test rig."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "source"))
import applicationResources


class ResourcePathsTest(unittest.TestCase):
	def test_dataRootsAreSearchedInOrder(self):
		with tempfile.TemporaryDirectory() as temporary:
			first, second = (Path(temporary) / name for name in ("first", "second"))
			for root in (first, second):
				root.mkdir()
				(root / "asset").touch()
			with patch.dict(os.environ, {"LINDA_DATA_DIRS": os.pathsep.join(map(str, (first, second)))}):
				self.assertEqual(applicationResources.dataPath("asset"), str(first / "asset"))
				(first / "asset").unlink()
				self.assertEqual(applicationResources.dataPath("asset"), str(second / "asset"))
				with self.assertRaisesRegex(FileNotFoundError, "missing.*first.*second"):
					applicationResources.dataPath("missing")
		with patch.dict(os.environ, {"LINDA_DATA_DIRS": ""}), self.assertRaises(FileNotFoundError):
			applicationResources.dataPath("message.html")

	def test_documentationFallsBackWithinTheSelectedRoot(self):
		with tempfile.TemporaryDirectory() as temporary:
			root = Path(temporary)
			for locale in ("en", "pt"):
				(root / locale).mkdir()
				(root / locale / "userGuide.html").touch()
			with patch.dict(os.environ, {"LINDA_DOC_DIR": str(root)}):
				self.assertEqual(
					applicationResources.documentationPath("userGuide", "pt_BR"),
					str(root / "pt/userGuide.html"),
				)
				self.assertEqual(
					applicationResources.documentationPath("userGuide", "es"), str(root / "en/userGuide.html")
				)
				self.assertIsNone(applicationResources.documentationPath("changes", "en"))
		with (
			patch.dict(os.environ, {"LINDA_DOC_DIR": "relative"}),
			self.assertRaisesRegex(ValueError, "LINDA_DOC_DIR.*absolute"),
		):
			applicationResources.documentationPath("userGuide", "en")

	def test_cldrUsesOnlyTheConfiguredRoot(self):
		with tempfile.TemporaryDirectory() as temporary:
			root = Path(temporary)
			with patch.dict(os.environ, {"LINDA_CLDR_DIR": temporary}):
				self.assertEqual(applicationResources.cldrDictionaries(), {})
				(root / "pt_pt").mkdir()
				(root / "pt_pt" / "cldr.dic").touch()
				self.assertEqual(
					applicationResources.cldrDictionaries(), {"pt_PT": str(root / "pt_pt" / "cldr.dic")}
				)
				(root / "en.dic").touch()
				self.assertEqual(applicationResources.cldrDictionaries(), {"en": str(root / "en.dic")})


if __name__ == "__main__":
	unittest.main()
