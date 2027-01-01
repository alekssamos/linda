"""The Linux side of screenBitmap.ScreenBitmap, whose capture goes through GDI: the screen's pixels as
the X server gives them."""

import ctypes
import threading
from dataclasses import dataclass

from linuxPlatform import NoLinuxImplementation


@dataclass(frozen=True)
class RGBQuad:
	"""A pixel as screenBitmap's RGBQUAD names its colours."""

	rgbBlue: int
	rgbGreen: int
	rgbRed: int
	rgbReserved: int = 0


class PixelQuad(ctypes.Structure):
	"""RGBQUAD in memory, as recognizers take pixels."""

	_fields_ = (
		("rgbBlue", ctypes.c_ubyte),
		("rgbGreen", ctypes.c_ubyte),
		("rgbRed", ctypes.c_ubyte),
		("rgbReserved", ctypes.c_ubyte),
	)


_captureLock = threading.Lock()
_captureDisplay = None


def _captureConnection():
	"""The connection the screen is read on, opened at first use; call with _captureLock held."""
	global _captureDisplay
	if _captureDisplay is None:
		from linuxPlatform import displayServer

		if displayServer.kind() != "x11":
			raise NoLinuxImplementation("screen capture", "this is not an X session")
		from Xlib import display

		_captureDisplay = display.Display()
	return _captureDisplay


def _checkDepth(connection) -> None:
	depth = connection.screen().root_depth
	formats = {f.depth: f.bits_per_pixel for f in connection.display.info.pixmap_formats}
	if depth not in (24, 32) or formats.get(depth) != 32:
		raise NoLinuxImplementation("screen capture", f"the X screen's pixels are {depth} bits deep")


class ScreenBitmap:
	"""Takes the place of screenBitmap.ScreenBitmap.

	mouseHandler keeps one for the whole session, and audio coordinates read the brightness under the
	pointer from it on every mouse move when they are set to. The pixels are read from the root
	window, which a compositing window manager draws the screen on as well.
	"""

	def __init__(self, width: int, height: int) -> None:
		self.width = width
		self.height = height

	def captureImage(self, x: int, y: int, w: int, h: int) -> list[list[RGBQuad]]:
		"""The pixels of the screen from (x, y), w wide and h high, scaled to this bitmap's size: rows of
		pixels, top first, each the average of the screen's pixels it covers, as audio coordinates' blur
		factor means the area round the pointer to count."""
		from Xlib import X

		from linuxPlatform import pointer

		with pointer._lock:
			connection = pointer._connection()
			screen = connection.screen()
			_checkDepth(connection)
			# X refuses an area reaching past the screen, which GDI reads as black; the area is cut to
			# the screen, the pointer being on it.
			right = min(x + w, screen.width_in_pixels)
			bottom = min(y + h, screen.height_in_pixels)
			x, y = max(x, 0), max(y, 0)
			w, h = right - x, bottom - y
			if w <= 0 or h <= 0:
				return [[RGBQuad(0, 0, 0)] * self.width for _ in range(self.height)]
			image = screen.root.get_image(x, y, w, h, X.ZPixmap, 0xFFFFFFFF)
		data = image.data
		littleEndian = connection.display.info.image_byte_order == X.LSBFirst

		def pixel(sourceX: int, sourceY: int) -> tuple[int, int, int]:
			offset = (sourceY * w + sourceX) * 4
			b0, b1, b2, b3 = data[offset : offset + 4]
			# Each pixel is 0x00RRGGBB, stored in the server's byte order.
			return (b2, b1, b0) if littleEndian else (b1, b2, b3)

		rows = []
		for row in range(self.height):
			ys = range(row * h // self.height, max(row * h // self.height + 1, (row + 1) * h // self.height))
			pixels = []
			for column in range(self.width):
				xs = range(
					column * w // self.width,
					max(column * w // self.width + 1, (column + 1) * w // self.width),
				)
				covered = [pixel(sx, sy) for sy in ys for sx in xs]
				red, green, blue = (sum(channel) // len(covered) for channel in zip(*covered))
				pixels.append(RGBQuad(blue, green, red))
			rows.append(pixels)
		return rows

	def capturePixels(self, x: int, y: int, w: int, h: int) -> ctypes.Array:
		"""The pixels of the screen from (x, y), w wide and h high, scaled to this bitmap's size, as
		recognition needs them: a ctypes array of rows of PixelQuad, top first, indexed [y][x]. What
		lies past the screen's edges is black.

		This may be called from any thread. It reads the screen on a connection of its own, so that a
		large area does not hold up the pointer, whose connection this is not.
		"""
		from Xlib import X

		left, top = max(x, 0), max(y, 0)
		with _captureLock:
			connection = _captureConnection()
			screen = connection.screen()
			_checkDepth(connection)
			width = min(x + w, screen.width_in_pixels) - left
			height = min(y + h, screen.height_in_pixels) - top
			image = None
			if width > 0 and height > 0:
				image = screen.root.get_image(left, top, width, height, X.ZPixmap, 0xFFFFFFFF).data
			byteOrder = connection.display.info.image_byte_order
		data = bytearray(w * h * 4)
		if image is not None:
			if byteOrder != X.LSBFirst:
				swapped = bytearray(len(image))
				for channel in range(4):
					swapped[channel::4] = image[3 - channel :: 4]
				image = swapped
			for row in range(height):
				start = ((top - y + row) * w + left - x) * 4
				data[start : start + width * 4] = image[row * width * 4 : (row + 1) * width * 4]
		if (self.width, self.height) != (w, h):
			data = _scale(data, w, h, self.width, self.height)
		return ((PixelQuad * self.width) * self.height).from_buffer_copy(data)


def _scale(data: bytearray, width: int, height: int, newWidth: int, newHeight: int) -> bytearray:
	"""BGRX pixels scaled smoothly, which keeps small text's shapes."""
	import wx

	rgb = bytearray(width * height * 3)
	for channel in range(3):
		rgb[channel::3] = data[2 - channel :: 4]
	image = wx.Image(width, height, bytes(rgb))
	image.Rescale(newWidth, newHeight, wx.IMAGE_QUALITY_BICUBIC)
	rgb = image.GetData()
	scaled = bytearray(newWidth * newHeight * 4)
	for channel in range(3):
		scaled[2 - channel :: 4] = rgb[channel::3]
	return scaled


def rgbPixelBrightness(p: RGBQuad) -> int:
	"""Convert an RGBQuad pixel into one grey-scale brightness value."""
	return int((0.3 * p.rgbBlue) + (0.59 * p.rgbGreen) + (0.11 * p.rgbRed))
