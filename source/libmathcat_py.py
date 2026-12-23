"""Expose the MathCATForPython calls NVDA uses through DAISY's MathCATForC.

The shared library works across Python versions. MathCAT state, including the last error,
is local to the calling thread. All returned strings belong to MathCAT until we free them.
"""

import ctypes
import os
from ctypes import c_bool, c_char_p, c_size_t, c_uint32, c_void_p

from linuxPlatform import installSettings


class _NavigationLocation(ctypes.Structure):
	_fields_ = (("id", c_void_p), ("offset", c_uint32))


def _load() -> ctypes.CDLL:
	path = installSettings.get("LINDA_MATHCAT_LIB")
	if not path or not os.path.isabs(path):
		raise ImportError("No absolute MathCATForC library path configured", name=__name__)
	try:
		library = ctypes.CDLL(path)
		for name, arguments in {
			"GetMathCATVersion": (),
			"SetRulesDir": (c_char_p,),
			"SetMathML": (c_char_p,),
			"GetSpokenText": (),
			"SetPreference": (c_char_p, c_char_p),
			"GetPreference": (c_char_p,),
			"GetBraille": (c_char_p,),
			"GetNavigationBraille": (),
			"DoNavigateKeyPress": (c_size_t, c_bool, c_bool, c_bool, c_bool),
			"DoNavigateCommand": (c_char_p,),
			"GetNavigationMathML": (),
			"GetError": (),
		}.items():
			function = getattr(library, name)
			function.argtypes = arguments
			# c_char_p would lose the address needed to free the string.
			function.restype = c_void_p
		library.GetNavigationLocation.argtypes = ()
		library.GetNavigationLocation.restype = _NavigationLocation
		library.GetNavigationMathMLOffset.argtypes = ()
		library.GetNavigationMathMLOffset.restype = c_uint32
		library.FreeMathCATString.argtypes = (c_void_p,)
		library.FreeMathCATString.restype = None
	except (AttributeError, OSError) as error:
		raise ImportError(f"Cannot load MathCATForC at {path}: {error}", name=__name__) from error
	return library


_library = _load()


def _takeString(address: int | None) -> str:
	if not address:
		raise OSError("MathCATForC returned a null string")
	try:
		return ctypes.string_at(address).decode("utf-8")
	finally:
		_library.FreeMathCATString(address)


def _checkError() -> None:
	"""GetError reads and clears the error. An empty result alone can also mean success."""
	if error := _takeString(_library.GetError()):
		raise OSError(error)


def _call(name: str, *arguments: object) -> str:
	encoded = [argument.encode("utf-8") if isinstance(argument, str) else argument for argument in arguments]
	result = _takeString(getattr(_library, name)(*encoded))
	if not result:
		_checkError()
	return result


def GetVersion() -> str:
	return _call("GetMathCATVersion")


if GetVersion() != "0.7.2":
	raise ImportError("This binding requires MathCATForC 0.7.2", name=__name__)


def SetRulesDir(rules_dir_location: str) -> None:
	"""Name MathCAT's Rules directory, which must come before any call but GetVersion."""
	_call("SetRulesDir", rules_dir_location)


def SetMathML(mathml_str: str) -> str:
	"""Set the MathML to speak, braille or navigate and return it with an id on each node."""
	return _call("SetMathML", mathml_str)


def GetSpokenText() -> str:
	return _call("GetSpokenText")


def SetPreference(name: str, value: str) -> None:
	_call("SetPreference", name, value)


def GetPreference(name: str) -> str:
	return _call("GetPreference", name)


def GetBraille(nav_node_id: str) -> str:
	"""The braille for the MathML set, with the node of that id, when not empty, marked."""
	return _call("GetBraille", nav_node_id)


def GetNavigationBraille() -> str:
	return _call("GetNavigationBraille")


def DoNavigateKeyPress(
	key: int,
	shift_key: bool,
	control_key: bool,
	alt_key: bool,
	meta_key: bool,
) -> str:
	return _call("DoNavigateKeyPress", key, shift_key, control_key, alt_key, meta_key)


def DoNavigateCommand(command: str) -> str:
	return _call("DoNavigateCommand", command)


def GetNavigationMathMLId() -> tuple[str, int]:
	"""The id of the node navigated to, and the offset in it."""
	location = _library.GetNavigationLocation()
	node = _takeString(location.id)
	if not node:
		_checkError()
	return node, location.offset


def GetNavigationMathML() -> tuple[str, int]:
	"""The MathML of the node navigated to, and the offset in it."""
	mathml = _call("GetNavigationMathML")
	offset = _library.GetNavigationMathMLOffset()
	if not offset:
		_checkError()
	return mathml, offset
