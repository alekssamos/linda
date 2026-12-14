"""Early interpreter setup for Linda on Linux.

The launcher and every test runner call install() before importing any NVDA/Linda module.
"""

import builtins
import os
import site
import sys
import warnings

_installed = False


class WindowsError(OSError):
	"""OSError subclass carrying a Windows HRESULT/winerror attribute.

	wasapi raises this with winerror set for nvwave compatibility, while plain Linux OSError
	instances remain distinct from WindowsError.
	"""

	winerror: int | None = None

	def __init__(self, *args: object):
		super().__init__(*args)
		if len(args) >= 4 and args[3] is not None:
			self.winerror = args[3]


def _addPrivateModules() -> None:
	"""Put the installation's private module directory on sys.path, ahead of the interpreter's
	site-packages: a distribution package keeps there what Linda needs newer than the distribution has,
	such as wxPython 4.3.2, whose lists GTK can read, where the distribution's own wxPython is 4.2."""
	from . import installSettings

	directory = installSettings.get("LINDA_PRIVATE_MODULES_DIR")
	if not directory or directory in sys.path:
		return
	sitePackages = {os.path.realpath(path) for path in site.getsitepackages()}
	index = next(
		(index for index, entry in enumerate(sys.path) if entry and os.path.realpath(entry) in sitePackages),
		len(sys.path),
	)
	sys.path.insert(index, directory)


def install() -> None:
	"""Prepare the interpreter for Linda on Linux. Safe to call more than once."""
	global _installed
	if _installed:
		return
	if sys.platform != "linux":
		raise RuntimeError(f"linuxPlatform is for Linux, not {sys.platform}")
	_addPrivateModules()
	# Python 3.14 warns of a return, break or continue in a finally block (PEP 765) as it compiles the
	# module, which, run without bytecode as Linda is, it does at every start. NVDA's own code has a few,
	# each marked noqa: B012 because it means to swallow what the try raised; ruff's B012 still finds
	# any new one.
	warnings.filterwarnings("ignore", r"'(return|break|continue)' in a 'finally' block", SyntaxWarning)
	try:
		import louis  # noqa: F401
	except ImportError as e:
		raise RuntimeError("liblouis's Python binding is missing, and Linda cannot start without it") from e

	if getattr(builtins, "WindowsError", WindowsError) is not WindowsError:
		raise RuntimeError("builtins.WindowsError already exists and is not the Linux one")
	builtins.WindowsError = WindowsError
	from . import xlibErrors

	xlibErrors.install()
	_installed = True
