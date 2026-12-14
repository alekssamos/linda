"""Linda's own unit tests for the speech module.

They live apart from upstream's test_speech.py, so that NVDA's changes to it merge without conflicts.
"""

import unittest

import config


class TestPresentationalTableControlFieldSpeech(unittest.TestCase):
	def _normalize(self, raw: dict) -> dict:
		import textInfos
		from virtualBuffers import VirtualBufferTextInfo

		info = VirtualBufferTextInfo.__new__(VirtualBufferTextInfo)
		return info._normalizeControlField(textInfos.ControlField(raw))

	def test_presentationalTableCountsConvertToIntAndPassStrictNgettext(self):
		import builtins
		from unittest.mock import patch

		import controlTypes
		from speech.speech import getControlFieldSpeech

		def strictNgettext(singular: str, plural: str, n: int) -> str:
			if not isinstance(n, int):
				raise TypeError(f"Plural value must be an integer, got {type(n).__name__}")
			return singular if n == 1 else plural

		attrs = self._normalize(
			{
				"role": controlTypes.Role.TABLE,
				"table-id": "1",
				"table-rowcount": "2",
				"table-columncount": "2",
				"table-rowcount-presentational": "1",
				"table-columncount-presentational": "3",
			},
		)
		self.assertEqual(attrs["table-rowcount-presentational"], 1)
		self.assertEqual(attrs["table-columncount-presentational"], 3)

		with patch.object(builtins, "ngettext", strictNgettext):
			seq = getControlFieldSpeech(
				attrs,
				[],
				"start_addedToControlFieldStack",
				config.conf["documentFormatting"].copy(),
				extraDetail=False,
				reason=controlTypes.OutputReason.CARET,
			)
		spoken = " ".join(s for s in seq if isinstance(s, str))
		self.assertIn("with 1 row and 3 columns", spoken)

	def test_unknownNegativePresentationalRowCountNotSpokenAsNegative(self):
		import builtins
		from unittest.mock import patch

		import controlTypes
		from speech.speech import getControlFieldSpeech

		def strictNgettext(singular: str, plural: str, n: int) -> str:
			if not isinstance(n, int):
				raise TypeError(f"Plural value must be an integer, got {type(n).__name__}")
			return singular if n == 1 else plural

		attrs = self._normalize(
			{
				"role": controlTypes.Role.TABLE,
				"table-id": "2",
				"table-rowcount": "5",
				"table-columncount": "3",
				"table-rowcount-presentational": "-1",
				"table-columncount-presentational": "3",
			},
		)
		self.assertEqual(attrs["table-rowcount-presentational"], -1)
		with patch.object(builtins, "ngettext", strictNgettext):
			seq = getControlFieldSpeech(
				attrs,
				[],
				"start_addedToControlFieldStack",
				config.conf["documentFormatting"].copy(),
				extraDetail=False,
				reason=controlTypes.OutputReason.CARET,
			)
		spoken = " ".join(s for s in seq if isinstance(s, str))
		self.assertNotIn("-1", spoken)
		self.assertIn("with 3 columns", spoken)

	def test_presentationalCellCoordsWithSpanAndInvalidFallback(self):
		import controlTypes
		from speech.speech import getControlFieldSpeech

		table = self._normalize(
			{
				"role": controlTypes.Role.TABLE,
				"table-id": "3",
				"table-rowcount": "20",
				"table-columncount": "3",
			},
		)
		attrs = self._normalize(
			{
				"role": controlTypes.Role.TABLECELL,
				"table-id": "3",
				"table-rownumber": "1",
				"table-columnnumber": "1",
				"table-rowsspanned": "2",
				"table-columnsspanned": "2",
				"table-rownumber-presentational": "10",
				"table-columnnumber-presentational": "not-an-int",
			},
		)
		self.assertEqual(attrs["table-rownumber-presentational"], 10)
		self.assertIsNone(attrs["table-columnnumber-presentational"])

		seq = getControlFieldSpeech(
			attrs,
			[table],
			"start_addedToControlFieldStack",
			config.conf["documentFormatting"].copy(),
			extraDetail=False,
			reason=controlTypes.OutputReason.CARET,
		)
		spoken = " ".join(s for s in seq if isinstance(s, str))
		self.assertIn("row 10", spoken)
		self.assertIn("column 1", spoken)
		self.assertIn("through row 11 column 2", spoken)
