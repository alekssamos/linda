# A part of NonVisual Desktop Access (NVDA)
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.

"""The tesseract program and its languages, which contentRecog.tesseractOcr recognizes with.

The program and its language data are the system's, as Windows OCR's are Windows': installing a
distribution's language package adds the language. LINDA_TESSERACT names another program to run, as
an installation that was given one has fixed it.

The settings dialog imports this as NVDA starts, so nothing here may import NVDA's objects.
"""

import os
import shutil
import subprocess

import config
import languageHandler
from logHandler import log

from linuxPlatform import installSettings

PROGRAM_VARIABLE = "LINDA_TESSERACT"
#: Seconds one recognition may take.
TIMEOUT = 60
#: Data files tesseract lists as languages that recognize no language.
_NOT_LANGUAGES = frozenset({"osd", "equ", "snum"})
#: Tesseract's name for a language: NVDA's.
_NVDA_LANGUAGES = {
	"afr": "af",
	"amh": "am",
	"ara": "ar",
	"asm": "as",
	"aze": "az",
	"bel": "be",
	"ben": "bn",
	"bod": "bo",
	"bos": "bs",
	"bre": "br",
	"bul": "bg",
	"cat": "ca",
	"ces": "cs",
	"chi_sim": "zh_CN",
	"chi_tra": "zh_TW",
	"cym": "cy",
	"dan": "da",
	"deu": "de",
	"ell": "el",
	"eng": "en",
	"epo": "eo",
	"est": "et",
	"eus": "eu",
	"fas": "fa",
	"fin": "fi",
	"fra": "fr",
	"gle": "ga",
	"glg": "gl",
	"guj": "gu",
	"heb": "he",
	"hin": "hi",
	"hrv": "hr",
	"hun": "hu",
	"hye": "hy",
	"ind": "id",
	"isl": "is",
	"ita": "it",
	"jpn": "ja",
	"kan": "kn",
	"kat": "ka",
	"kaz": "kk",
	"khm": "km",
	"kir": "ky",
	"kor": "ko",
	"lao": "lo",
	"lat": "la",
	"lav": "lv",
	"lit": "lt",
	"mal": "ml",
	"mar": "mr",
	"mkd": "mk",
	"mlt": "mt",
	"mon": "mn",
	"msa": "ms",
	"mya": "my",
	"nep": "ne",
	"nld": "nl",
	"nor": "nb_NO",
	"pan": "pa",
	"pol": "pl",
	"por": "pt",
	"ron": "ro",
	"rus": "ru",
	"sin": "si",
	"slk": "sk",
	"slv": "sl",
	"spa": "es",
	"sqi": "sq",
	"srp": "sr",
	"swa": "sw",
	"swe": "sv",
	"tam": "ta",
	"tel": "te",
	"tha": "th",
	"tur": "tr",
	"ukr": "uk",
	"urd": "ur",
	"uzb": "uz",
	"vie": "vi",
	"yid": "yi",
}


def findProgram() -> str | None:
	"""The tesseract program: the one LINDA_TESSERACT names, or the installation fixed, or the first on
	PATH; None when there is none, which is also what a name that is no program gives.

	Asked every time, so that installing tesseract needs no restart: looking is cheap.
	"""
	named = installSettings.get(PROGRAM_VARIABLE)
	if named:
		return named if os.path.isfile(named) and os.access(named, os.X_OK) else None
	return shutil.which("tesseract")


#: The languages tesseract listed last, kept because asking runs the program; None before the first
#: time. Only a list with something in it is kept, so that installing a language needs no restart.
_languages: list[str] | None = None


def getLanguages(refresh: bool = False) -> list[str]:
	"""The languages tesseract has data for, as its -l option takes them; none without tesseract.

	:param refresh: Ask tesseract again instead of repeating what it listed before, as the settings
		panel does when it opens, in case a language has been installed since.
	"""
	global _languages
	if _languages and not refresh:
		return _languages
	program = findProgram()
	if program is None:
		_languages = None
		return []
	try:
		done = subprocess.run(
			[program, "--list-langs"],
			capture_output=True,
			encoding="utf-8",
			errors="replace",
			timeout=TIMEOUT,
			check=True,
		)
	except (OSError, subprocess.SubprocessError):
		log.error("Listing tesseract's languages failed", exc_info=True)  # noqa: G201
		return []
	# The first line says where the data is.
	languages = sorted(
		lang
		for lang in done.stdout.splitlines()[1:]
		if lang and lang not in _NOT_LANGUAGES and "/" not in lang
	)
	_languages = languages or None
	return languages


def getUnavailableReason() -> str | None:
	"""What to tell a person who cannot use OCR for want of tesseract or of its language data, or None
	when they can. Asks tesseract for its languages if it has not been asked."""
	if findProgram() is None:
		# Translators: Reported when OCR is used, but the tesseract program is not installed.
		return _("Tesseract OCR is not available: tesseract is not installed")
	if not getLanguages():
		# Translators: Reported when OCR is used, but tesseract has no language data.
		return _("Tesseract OCR is not available: tesseract has no language data installed")
	return None


def getLanguageDescription(lang: str) -> str:
	nvdaLang = _NVDA_LANGUAGES.get(lang)
	return (nvdaLang and languageHandler.getLanguageDescription(nvdaLang)) or lang


def _getInitialLanguage(nvdaLang: str, ocrLangs: list[str]) -> str:
	"""NVDA's language if there is data for it, else English, else the first there is."""
	primary = nvdaLang.split("_", 1)[0]
	for wanted in (
		lambda lang: _NVDA_LANGUAGES.get(lang) == nvdaLang,
		lambda lang: _NVDA_LANGUAGES.get(lang, "").split("_", 1)[0] == primary,
		lambda lang: lang == "eng",
		lambda lang: True,
	):
		for lang in ocrLangs:
			if wanted(lang):
				return lang
	raise LookupError("No tesseract languages installed")


def getConfigLanguage() -> str:
	"""The user's language for recognition: the one they chose if tesseract has it, else the one that
	suits NVDA's language. Nothing is saved: the choice is the person's to make in the settings.

	:raises LookupError: If there are no languages.
	"""
	languages = getLanguages()
	lang = config.conf["tesseractOcr"]["language"]
	if lang in languages:
		return lang
	return _getInitialLanguage(languageHandler.getLanguage(), languages)
