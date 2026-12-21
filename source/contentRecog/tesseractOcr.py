# A part of NonVisual Desktop Access (NVDA)
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.

"""Recognition of text with Tesseract, in place of upstream's Windows OCR."""

import math
import os
import subprocess
import threading

import config
import wx
from linuxPlatform import tesseract

from . import ContentRecognizer, LinesWordsResult, RecogImageInfo, onRecognizeResultCallbackT


def _toPgm(pixels, width: int, height: int) -> bytes:
	"""The pixels as a grey PGM image, dark text on light whatever the screen's theme."""
	data = bytes(pixels)
	rgb = bytearray(width * height * 3)
	rgb[0::3] = data[2::4]
	rgb[1::3] = data[1::4]
	rgb[2::3] = data[0::4]
	grey = bytes(wx.Image(width, height, bytes(rgb)).ConvertToGreyscale().GetData()[0::3])
	sample = grey[::97]
	if sum(sample) < 128 * len(sample):
		grey = grey.translate(bytes(range(255, -1, -1)))
	return b"P5\n%d %d\n255\n" % (width, height) + grey


def _parseTsv(tsv: str) -> list[list[dict[str, str | int]]]:
	"""Tesseract's TSV output as LinesWordsResult's lines of words."""
	lines: dict[tuple[str, ...], list[dict[str, str | int]]] = {}
	for row in tsv.splitlines()[1:]:
		# level page block paragraph line word left top width height confidence text
		fields = row.split("\t", 11)
		if len(fields) != 12 or fields[0] != "5" or not fields[11].strip():
			continue
		left, top, width, height = (int(field) for field in fields[6:10])
		lines.setdefault(tuple(fields[1:5]), []).append(
			{"x": left, "y": top, "width": width, "height": height, "text": fields[11]},
		)
	return list(lines.values())


#: The most pixels an image for recognition has, which holds a recognition to a few seconds.
MAX_PIXELS = 6_000_000


class TesseractOcr(ContentRecognizer):
	@classmethod
	def _get_allowAutoRefresh(cls) -> bool:
		return config.conf["tesseractOcr"]["autoRefresh"]

	@classmethod
	def _get_autoRefreshInterval(cls) -> int:
		return config.conf["tesseractOcr"]["autoRefreshInterval"]

	@classmethod
	def _get_autoSayAllOnResult(cls) -> bool:
		return config.conf["tesseractOcr"]["autoSayAllOnResult"]

	def __init__(self, language: str | None = None):
		""":param language: Tesseract's code of the language, None for the user's.
		:raises LookupError: If there are no languages.
		"""
		self.language = language or tesseract.getConfigLanguage()
		self._lock = threading.Lock()
		#: The process of the recognition in progress.
		self._process: subprocess.Popen | None = None
		#: Counts recognitions and cancellations, so that a cancelled one reports nothing.
		self._generation = 0

	def getResizeFactor(self, width: int, height: int) -> int | float:
		# Tesseract is made for print scanned at 300 DPI, and reads the screen's small text badly, so a
		# small image is made larger. A large one is not: the time it takes grows with the pixels, so
		# the image is held to MAX_PIXELS, which for a large window means shrinking it.
		area = width * height
		if area <= 0:
			return 1
		wanted = 3 if area < 500_000 else 2 if area < 4_000_000 else 1
		return min(wanted, math.sqrt(MAX_PIXELS / area))

	def recognize(self, pixels, imageInfo: RecogImageInfo, onResult: onRecognizeResultCallbackT):
		with self._lock:
			self._generation += 1
			generation = self._generation
		threading.Thread(
			target=self._run,
			args=(pixels, imageInfo, onResult, generation),
			name="tesseractOcr",
			daemon=True,
		).start()

	def cancel(self):
		with self._lock:
			self._generation += 1
			if self._process is not None:
				self._process.kill()

	def _run(
		self,
		pixels,
		imageInfo: RecogImageInfo,
		onResult: onRecognizeResultCallbackT,
		generation: int,
	):
		try:
			result = LinesWordsResult(self._recognizeWords(pixels, imageInfo, generation), imageInfo)
		# Whatever goes wrong must reach onResult, or the recognition never ends.
		except Exception as e:  # noqa: BLE001
			result = e
		with self._lock:
			if generation != self._generation:
				return
		onResult(result)

	def _recognizeWords(self, pixels, imageInfo: RecogImageInfo, generation: int):
		program = tesseract.findProgram()
		if program is None:
			raise RuntimeError("tesseract is not installed")
		image = _toPgm(pixels, imageInfo.recogWidth, imageInfo.recogHeight)
		command = [
			program,
			"stdin",
			"stdout",
			"-l",
			self.language,
			"--dpi",
			str(int(96 * imageInfo.resizeFactor)),
			"tsv",
		]
		with self._lock:
			if generation != self._generation:
				return []
			self._process = process = subprocess.Popen(
				command,
				stdin=subprocess.PIPE,
				stdout=subprocess.PIPE,
				stderr=subprocess.PIPE,
				# Tesseract's own threads cost more than they save.
				env={"OMP_THREAD_LIMIT": "1", **os.environ},
			)
		try:
			with process:
				try:
					out, err = process.communicate(image, timeout=tesseract.TIMEOUT)
				except subprocess.TimeoutExpired:
					process.kill()
					raise
		finally:
			with self._lock:
				# Finished, so a later cancel has nothing to kill.
				if self._process is process:
					self._process = None
		if process.returncode != 0:
			raise RuntimeError(
				f"tesseract exited with status {process.returncode}: {err.decode(errors='replace').strip()}",
			)
		return _parseTsv(out.decode("utf-8", errors="replace"))
