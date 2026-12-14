"""MathCAT, the math reader NVDA uses, as MathCATForPython's libmathcat_py module offered it, for NVDA's
mathPres.MathCAT to import unchanged. Behind it is Linda's own build of MathCAT, engine/crates/mathcat,
whose C interface is loaded with ctypes: a library loaded so serves any Python version, where
MathCATForPython's module is built for one.

As there, MathCAT's errors are raised as OSError. A panic in MathCAT, which PyO3 raised as its
PanicException, is raised as PanicError. Importing raises ImportError, as for a binding that is not
installed, when no library is found.
"""

import ctypes
import os
from ctypes import POINTER, c_bool, c_char_p, c_int, c_size_t, c_void_p

from linuxPlatform.installSettings import privateLibraryPath

LIBRARY = "liblinda_mathcat.so"
#: Names the library in place of the installation's, as LINDA_VBUF_LIB does browse mode's.
LIB_VARIABLE = "LINDA_MATHCAT_LIB"

_STATUS_ERROR = 1
_STATUS_PANIC = 2


class PanicError(Exception):
	"""MathCAT panicked: a fault in MathCAT rather than in what it was given."""


def _load() -> ctypes.CDLL:
	path = privateLibraryPath(LIBRARY, LIB_VARIABLE)
	if not path or not os.path.isfile(path):
		raise ImportError(f"no MathCAT library at {path or LIB_VARIABLE}", name=__name__)
	library = ctypes.CDLL(path)
	status = POINTER(c_int)
	offset = POINTER(c_size_t)
	signatures = {
		"linda_mathcat_get_version": (status,),
		"linda_mathcat_set_rules_dir": (c_char_p, status),
		"linda_mathcat_set_mathml": (c_char_p, status),
		"linda_mathcat_get_spoken_text": (status,),
		"linda_mathcat_set_preference": (c_char_p, c_char_p, status),
		"linda_mathcat_get_preference": (c_char_p, status),
		"linda_mathcat_get_braille": (c_char_p, status),
		"linda_mathcat_get_navigation_braille": (status,),
		"linda_mathcat_do_navigate_keypress": (c_size_t, c_bool, c_bool, c_bool, c_bool, status),
		"linda_mathcat_do_navigate_command": (c_char_p, status),
		"linda_mathcat_get_navigation_mathml_id": (offset, status),
		"linda_mathcat_get_navigation_mathml": (offset, status),
	}
	for name, arguments in signatures.items():
		function = getattr(library, name)
		function.argtypes = arguments
		# The string is freed here, so it is taken as an address rather than converted.
		function.restype = c_void_p
	library.linda_mathcat_free.argtypes = (c_void_p,)
	library.linda_mathcat_free.restype = None
	return library


_library = _load()


def _call(name: str, *arguments: object) -> str:
	status = c_int()
	encoded = [argument.encode("utf-8") if isinstance(argument, str) else argument for argument in arguments]
	address = getattr(_library, name)(*encoded, ctypes.byref(status))
	try:
		text = ctypes.string_at(address).decode("utf-8") if address else ""
	finally:
		_library.linda_mathcat_free(address)
	if status.value == _STATUS_ERROR:
		raise OSError(text)
	if status.value == _STATUS_PANIC:
		raise PanicError(text)
	return text


def _callWithOffset(name: str) -> tuple[str, int]:
	offset = c_size_t()
	return _call(name, ctypes.byref(offset)), offset.value


def SetRulesDir(rules_dir_location: str) -> None:
	"""Name MathCAT's Rules directory, which must come before any call but GetVersion."""
	_call("linda_mathcat_set_rules_dir", rules_dir_location)


def SetMathML(mathml_str: str) -> str:
	"""Set the MathML to speak, braille or navigate; return it with an id on each node."""
	return _call("linda_mathcat_set_mathml", mathml_str)


def GetVersion() -> str:
	return _call("linda_mathcat_get_version")


def GetSpokenText() -> str:
	return _call("linda_mathcat_get_spoken_text")


def SetPreference(name: str, value: str) -> None:
	_call("linda_mathcat_set_preference", name, value)


def GetPreference(name: str) -> str:
	return _call("linda_mathcat_get_preference", name)


def GetBraille(nav_node_id: str) -> str:
	"""The braille for the MathML set, with the node of that id, when not empty, marked."""
	return _call("linda_mathcat_get_braille", nav_node_id)


def GetNavigationBraille() -> str:
	return _call("linda_mathcat_get_navigation_braille")


def DoNavigateKeyPress(
	key: int,
	shift_key: bool,
	control_key: bool,
	alt_key: bool,
	meta_key: bool,
) -> str:
	return _call("linda_mathcat_do_navigate_keypress", key, shift_key, control_key, alt_key, meta_key)


def DoNavigateCommand(command: str) -> str:
	return _call("linda_mathcat_do_navigate_command", command)


def GetNavigationMathMLId() -> tuple[str, int]:
	"""The id of the node navigated to, and the offset in it."""
	return _callWithOffset("linda_mathcat_get_navigation_mathml_id")


def GetNavigationMathML() -> tuple[str, int]:
	"""The MathML of the node navigated to, and the offset in it."""
	return _callWithOffset("linda_mathcat_get_navigation_mathml")
