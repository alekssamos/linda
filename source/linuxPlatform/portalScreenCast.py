"""Wayland screen capture through the XDG ScreenCast portal and PipeWire."""

import os
import time
import uuid
from threading import Event

import wx
from gi.repository import Gio, GLib

from linuxPlatform import sessionLock

_SERVICE = "org.freedesktop.portal.Desktop"
_DESKTOP = "/org/freedesktop/portal/desktop"
_SCREENCAST = "org.freedesktop.portal.ScreenCast"
_REQUEST = "org.freedesktop.portal.Request"
_SESSION = "org.freedesktop.portal.Session"
_MAX_PIXELS = 16_000_000


def _checkCancelled(cancelled):
	if sessionLock.isLocked():
		raise RuntimeError("Screen capture unavailable while locked")
	if cancelled is not None and cancelled.is_set():
		raise RuntimeError("Screen capture cancelled")


class CaptureDependencyError(RuntimeError):
	"""A required screen capture dependency is unavailable."""


class CaptureAuthorizationError(RuntimeError):
	"""Screen capture permission was denied or cancelled."""


class CaptureFrameTimeout(RuntimeError):
	"""The portal authorized the stream but no image arrived before the deadline."""


def _loadGStreamer():
	"""Load optional GStreamer components only when capture is requested."""
	try:
		import gi

		gi.require_version("Gst", "1.0")
		gi.require_version("GstVideo", "1.0")
		from gi.repository import Gst, GstVideo

		Gst.init(None)
	except (ImportError, ValueError, GLib.Error) as error:
		raise CaptureDependencyError(
			"GStreamer or its Gst and GstVideo introspection bindings are unavailable"
		) from error

	for name in ("pipewiresrc", "videoconvert", "appsink"):
		if Gst.ElementFactory.find(name) is None:
			raise CaptureDependencyError(f"Required GStreamer element unavailable: {name}")

	return Gst, GstVideo


class ScreenCastSession:
	"""A short-lived, user-authorized screen capture session."""

	def __init__(self, cancelled: Event | None = None):
		self.cancelled = cancelled
		self.context = GLib.MainContext.new()
		self.bus = None
		self.session = None
		self.streams = ()

	def __enter__(self):
		_checkCancelled(self.cancelled)
		self.context.push_thread_default()
		try:
			self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
		except BaseException:
			self.context.pop_thread_default()
			raise
		return self

	def __exit__(self, *args):
		try:
			self.close()
		finally:
			self.context.pop_thread_default()

	def _call(self, interface, method, parameters, replyType, path=_DESKTOP):
		return self.bus.call_sync(
			_SERVICE,
			path,
			interface,
			method,
			parameters,
			GLib.VariantType.new(replyType) if replyType else None,
			Gio.DBusCallFlags.NONE,
			5000,
			None,
		)

	def _request(self, method, signature, args, options, *, interface=_SCREENCAST):
		_checkCancelled(self.cancelled)
		token = "linda_" + uuid.uuid4().hex
		sender = self.bus.get_unique_name()[1:].replace(".", "_")
		handle = f"{_DESKTOP}/request/{sender}/{token}"
		options = dict(options)
		options["handle_token"] = GLib.Variant("s", token)

		responses = []
		loop = GLib.MainLoop.new(self.context, False)
		deadline = time.monotonic() + 120

		def response(connection, sender, path, interface, signal, parameters):
			responses.append(parameters.unpack())
			loop.quit()

		def poll(*args):
			if (
				sessionLock.isLocked()
				or (self.cancelled is not None and self.cancelled.is_set())
				or time.monotonic() >= deadline
			):
				loop.quit()
				return False
			return True

		subscription = self.bus.signal_subscribe(
			_SERVICE,
			_REQUEST,
			"Response",
			handle,
			None,
			Gio.DBusSignalFlags.NONE,
			response,
		)
		timer = GLib.timeout_source_new(100)
		timer.set_callback(poll)
		timer.attach(self.context)

		try:
			reply = self._call(
				interface,
				method,
				GLib.Variant(signature, (*args, options)),
				"(o)",
			)
			if reply.unpack()[0] != handle:
				raise RuntimeError("Unexpected portal request handle")

			if not responses:
				loop.run()

			if not responses:
				_checkCancelled(self.cancelled)
				raise RuntimeError("Screen capture authorization timed out")

			code, result = responses[0]
			if code != 0:
				raise CaptureAuthorizationError("Screen capture authorization denied or cancelled")

			return result
		finally:
			timer.destroy()
			self.bus.signal_unsubscribe(subscription)
			if not responses:
				try:
					self._call(_REQUEST, "Close", None, None, handle)
				except GLib.Error:
					pass

	def start(self, *, multiple=False):
		"""Request permission to capture one or more monitors."""
		if self.session is not None:
			raise RuntimeError("Screen capture session already started")

		result = self._request(
			"CreateSession",
			"(a{sv})",
			(),
			{"session_handle_token": GLib.Variant("s", "linda_" + uuid.uuid4().hex)},
		)
		self.session = result["session_handle"]

		options = {
			"types": GLib.Variant("u", 1),
			"multiple": GLib.Variant("b", multiple),
			"cursor_mode": GLib.Variant("u", 1),
		}

		self._request(
			"SelectSources",
			"(oa{sv})",
			(self.session,),
			options,
		)
		result = self._request(
			"Start",
			"(osa{sv})",
			(self.session, ""),
			{},
		)
		self.streams = result.get("streams", ())
		_checkCancelled(self.cancelled)

		if not self.streams or (not multiple and len(self.streams) != 1):
			raise RuntimeError("Unexpected number of monitor streams")

	def capture(self, streamIndex=0):
		"""Return one RGB image from the authorized PipeWire stream."""
		_checkCancelled(self.cancelled)

		Gst, GstVideo = _loadGStreamer()

		if not 0 <= streamIndex < len(self.streams):
			raise RuntimeError("No authorized monitor stream")

		nodeID, _properties = self.streams[streamIndex]
		reply, fdList = self.bus.call_with_unix_fd_list_sync(
			_SERVICE,
			_DESKTOP,
			_SCREENCAST,
			"OpenPipeWireRemote",
			GLib.Variant("(oa{sv})", (self.session, {})),
			GLib.VariantType.new("(h)"),
			Gio.DBusCallFlags.NONE,
			5000,
			None,
			None,
		)
		fd = fdList.get(reply.unpack()[0])
		pipeline = None

		try:
			pipeline = Gst.parse_launch(
				f"pipewiresrc fd={fd} path={int(nodeID)} "
				"! videoconvert ! video/x-raw,format=RGB "
				"! appsink name=sink max-buffers=1 drop=true sync=false"
			)
			sink = pipeline.get_by_name("sink")
			if pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
				raise RuntimeError("Unable to start PipeWire capture")

			deadline = time.monotonic() + 10
			sample = None
			while sample is None and time.monotonic() < deadline:
				_checkCancelled(self.cancelled)
				sample = sink.emit("try-pull-sample", 100 * Gst.MSECOND)

			if sample is None:
				raise CaptureFrameTimeout("No PipeWire video frame received")

			info = GstVideo.VideoInfo.new_from_caps(sample.get_caps())
			width, height = info.width, info.height
			if min(width, height) <= 0 or width * height > _MAX_PIXELS:
				raise RuntimeError("Invalid screen capture dimensions")

			buffer = sample.get_buffer()
			meta = GstVideo.buffer_get_video_meta(buffer)
			stride = meta.stride[0] if meta else info.stride[0]
			offset = meta.offset[0] if meta else info.offset[0]

			ok, mapped = buffer.map(Gst.MapFlags.READ)
			if not ok:
				raise RuntimeError("Unable to map PipeWire video frame")

			try:
				_checkCancelled(self.cancelled)
				return _decodeFrame(mapped.data, width, height, stride, offset)
			finally:
				buffer.unmap(mapped)
		finally:
			if pipeline is not None:
				pipeline.set_state(Gst.State.NULL)
			try:
				os.close(fd)
			except OSError:
				pass

	def close(self):
		"""Release screen capture permission for this session."""
		if self.session is None:
			return

		session = self.session
		self.session = None
		self.streams = ()

		try:
			self._call(_SESSION, "Close", None, None, session)
		except GLib.Error:
			pass


def _decodeFrame(data, width, height, stride, offset=0):
	"""Decode a packed RGB frame, respecting row padding and buffer offset."""
	if min(width, height) <= 0 or width * height > _MAX_PIXELS:
		raise RuntimeError("Invalid screen capture dimensions")

	rowBytes = width * 3
	if stride < rowBytes or offset < 0 or offset + (height - 1) * stride + rowBytes > len(data):
		raise RuntimeError("Invalid PipeWire video buffer")

	rgb = bytearray(rowBytes * height)
	for row in range(height):
		start = offset + row * stride
		rgb[row * rowBytes : (row + 1) * rowBytes] = data[start : start + rowBytes]

	return wx.Image(width, height, bytes(rgb))


def composeDesktop(captures):
	"""Compose monitor images using their logical desktop geometry."""
	import math

	if not captures:
		raise RuntimeError("No monitor images available")

	monitors = []
	scale = 1.0

	for image, properties in captures:
		position = properties.get("position")
		size = properties.get("size")

		if len(captures) == 1:
			position = position or (0, 0)
			size = size or (image.GetWidth(), image.GetHeight())

		if position is None or size is None:
			raise RuntimeError("Missing monitor geometry")

		x, y = position
		width, height = size

		if min(width, height) <= 0:
			raise RuntimeError("Invalid monitor geometry")

		scale = max(
			scale,
			image.GetWidth() / width,
			image.GetHeight() / height,
		)
		monitors.append((image, x, y, width, height))

	left = min(x for _, x, _, _, _ in monitors)
	top = min(y for _, _, y, _, _ in monitors)
	right = max(x + width for _, x, _, width, _ in monitors)
	bottom = max(y + height for _, _, y, _, height in monitors)

	width = right - left
	height = bottom - top

	scale = min(scale, math.sqrt(_MAX_PIXELS / (width * height)))

	canvasSize = (
		max(1, int(width * scale)),
		max(1, int(height * scale)),
	)

	if canvasSize[0] * canvasSize[1] > _MAX_PIXELS:
		raise RuntimeError("Desktop image exceeds size limit")

	canvas = wx.Image(*canvasSize, clear=True)

	for image, x, y, width, height in monitors:
		x1 = int((x - left) * scale)
		y1 = int((y - top) * scale)
		x2 = int((x + width - left) * scale)
		y2 = int((y + height - top) * scale)
		targetSize = (x2 - x1, y2 - y1)

		if min(targetSize) <= 0:
			raise RuntimeError("Invalid composed monitor dimensions")

		if (image.GetWidth(), image.GetHeight()) != targetSize:
			image = image.Scale(*targetSize, wx.IMAGE_QUALITY_BICUBIC)
		canvas.Paste(image, x1, y1)

	return canvas


def captureDesktop(cancelled=None):
	"""Capture the monitors explicitly authorized by the user."""
	_checkCancelled(cancelled)
	_loadGStreamer()
	captures = []

	with ScreenCastSession(cancelled) as session:
		session.start(multiple=True)
		for index, (_, properties) in enumerate(session.streams):
			_checkCancelled(cancelled)
			captures.append((session.capture(index), properties))

		_checkCancelled(cancelled)
		image = composeDesktop(captures)
		_checkCancelled(cancelled)
		return image
