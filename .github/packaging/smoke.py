#!/usr/bin/env python3
"""Checks an installed Linda the way the program starts: every import it makes, and each library it
carries opened the way it opens it.

Run by the build against the staged install, and by the workflow against a package installed into a
clean container, with the package's own interpreter:

    /usr/lib/linda/venv/bin/python3.13 smoke.py [--source /usr/share/linda] [--root /staging]

Nothing here needs a display or a session bus, so it says whether the installation is whole rather
than whether the desktop under it is up.
"""

import argparse
import ast
import ctypes
import importlib
import os
import sys
from collections.abc import Iterator

#: What source/linuxPlatform imports at start-up besides the standard library; the list meson.build
#: probes the build environment for.
MODULES = (
	"bleak",
	"configobj",
	"cryptography",
	"detect_secrets",
	"fast_diff_match_patch",
	"fuzzysearch",
	"l2m4m",
	"louis",
	"lxml",
	"markdown",
	"markdown_link_attr_modifier",
	"mdx_gh_links",
	"mdx_truly_sane_lists",
	"nh3",
	"pymdownx",
	"pyphen",
	"regex",
	"requests",
	"rpyc",
	"schedule",
	"serial",
	"url_normalize",
	"xkbcommon",
	"Xlib",
)

#: The typelibs the AT-SPI layer asks gi for.
NAMESPACES = (("Atspi", "2.0"), ("Gdk", "3.0"), ("GdkX11", "3.0"), ("Gtk", "3.0"))


def staged(root: str, path: str) -> str:
	"""Where a path the installation names lives while its tree is staged under root."""
	return os.path.join(root, path.lstrip("/")) if root else path


def _atspiChain(node: ast.AST) -> list[str] | None:
	"""The parts of an Atspi.X.Y access, or None if the node is not one."""
	parts: list[str] = []
	while isinstance(node, ast.Attribute):
		parts.append(node.attr)
		node = node.value
	if not parts or not isinstance(node, ast.Name) or node.id != "Atspi":
		return None
	parts.reverse()
	return parts


def _hasattrName(node: ast.AST) -> str | None:
	"""The Atspi name a hasattr(Atspi.X, "Y") call tests for, as Atspi.X.Y."""
	if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id != "hasattr":
		return None
	if len(node.args) != 2:
		return None
	attribute = node.args[1]
	if not isinstance(attribute, ast.Constant) or not isinstance(attribute.value, str):
		return None
	chain = _atspiChain(node.args[0])
	if chain is None:
		return None
	return "Atspi." + ".".join(chain) + "." + attribute.value


def _guards(node: ast.AST, when: bool) -> set[str]:
	"""The Atspi names an if condition, true or false, promises the taken branch can rely on."""
	name = _hasattrName(node)
	if name is not None:
		return {name} if when else set()
	if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
		return _guards(node.operand, not when)
	if isinstance(node, ast.BoolOp):
		parts = [_guards(value, when) for value in node.values]
		if not parts:
			return set()
		andTrue = isinstance(node.op, ast.And) == when
		return set.union(*parts) if andTrue else set.intersection(*parts)
	return set()


def _atspiAccesses(
	node: ast.AST, guarded: frozenset[str] = frozenset()
) -> Iterator[tuple[str, ast.AST, bool]]:
	"""Every Atspi.X.Y access in node, with whether an enclosing hasattr guard covers it."""
	chain = _atspiChain(node)
	if chain is not None:
		name = "Atspi." + ".".join(chain)
		yield name, node, name in guarded
	if isinstance(node, ast.If):
		yield from _atspiAccesses(node.test, guarded)
		bodyGuards = guarded | _guards(node.test, True)
		elseGuards = guarded | _guards(node.test, False)
		for statement in node.body:
			yield from _atspiAccesses(statement, bodyGuards)
		for statement in node.orelse:
			yield from _atspiAccesses(statement, elseGuards)
		return
	for child in ast.iter_child_nodes(node):
		yield from _atspiAccesses(child, guarded)


def atspiNamesMissing(source: str, atspi) -> list[str]:
	"""Atspi names the sources ask for that this system's typelib does not have.

	The AT-SPI layer calls methods a newer libatspi added: atspi_accessible_is_collection, new in
	2.54, is absent from the 2.52 an older distribution ships, and reaching for it raises only when
	a focus event first arrives at that line. The sources are parsed here rather than imported for
	this, so the check needs no bus and no desktop. An access behind a hasattr(Atspi.X, "Y") test is
	skipped: the program only reaches it when the typelib has the name.
	"""
	missing: dict[str, str] = {}
	problems: list[str] = []
	for directory, _dirnames, filenames in os.walk(source):
		for filename in filenames:
			if not filename.endswith(".py"):
				continue
			path = os.path.join(directory, filename)
			try:
				with open(path, encoding="utf-8") as file:
					tree = ast.parse(file.read(), filename=path)
			except (OSError, SyntaxError) as error:
				problems.append(f"{path} does not parse: {error}")
				continue
			for name, node, guarded in _atspiAccesses(tree):
				if guarded or name in missing:
					continue
				chain = name.removeprefix("Atspi.").split(".")
				target = atspi
				for part in chain:
					if not hasattr(target, part):
						missing[name] = f"{path}:{node.lineno}"
						break
					target = getattr(target, part)
	problems.extend(
		f"{name}, asked for at {where}, is not in this system's AT-SPI"
		for name, where in sorted(missing.items())
	)
	return problems


def main() -> int:
	parser = argparse.ArgumentParser()
	parser.add_argument("--source", default="/usr/share/linda")
	parser.add_argument(
		"--root", default="", help="the directory the installation is staged under, as DESTDIR gives it"
	)
	arguments = parser.parse_args()

	sys.path.insert(0, arguments.source)
	problems = []

	import gi

	for namespace, version in NAMESPACES:
		gi.require_version(namespace, version)
	atspi = importlib.import_module("gi.repository.Atspi")
	importlib.import_module("gi.repository.Gtk")

	# Every Atspi name the sources reach for, against the typelib installed here: a name a newer
	# AT-SPI has and this system's lacks imports as an ordinary module and fails only when the screen
	# reader first asks libatspi for it, so every other check here can pass on a package that crashes
	# on a desktop of this release.
	problems.extend(atspiNamesMissing(arguments.source, atspi))

	for name in MODULES:
		importlib.import_module(name)

	import wx

	print("wxPython", wx.version())

	from linuxPlatform import espeakFiles, installSettings, quitSignals

	# The quit signals the program gives GLib before it takes the lock. The function carrying them
	# goes by names that differ between the GLib releases a system may have, so this is where a
	# package built and checked on one release and started on another is found not to run.
	quitSignals.install()

	# eSpeak NG, opened from the path the installation names and with the data it carried.
	ctypes.CDLL(espeakFiles.libraryPath())
	print("eSpeak NG", espeakFiles.dataDir())

	# liblouis, as louisHelper opens it: the binding loads the library by the path it was built with.
	import louis

	print("liblouis", louis.version())

	# MathCATForC, the runtime the math speech, braille and navigation open: its library and the
	# matching rules are named by the installation, and the interface loads them the way the
	# program does.
	mathcat_library = installSettings.get("LINDA_MATHCAT_LIB")
	mathcat_data = installSettings.get("LINDA_MATHCAT_DIR")
	if not mathcat_library or not mathcat_data:
		problems.append("the installation names no MathCAT runtime")
	else:
		mathcat_library = staged(arguments.root, mathcat_library)
		mathcat_data = staged(arguments.root, mathcat_data)
		if not os.path.isfile(mathcat_library):
			problems.append(f"{mathcat_library} is missing")
		elif not os.path.isfile(os.path.join(mathcat_data, "Rules", "prefs.yaml")):
			problems.append(f"{mathcat_data} holds no MathCAT rules")
		else:
			os.environ["LINDA_MATHCAT_LIB"] = mathcat_library
			os.environ["LINDA_MATHCAT_DIR"] = mathcat_data
			import libmathcat_py

			libmathcat_py.SetRulesDir(os.path.join(mathcat_data, "Rules"))
			print("MathCATForC", libmathcat_py.GetVersion())

	# ICU, whose two libraries the program loads from its own directory.
	lib_dir = installSettings.get("LINDA_ICU_LIB_DIR")
	major = installSettings.get("LINDA_ICU_VERSION_MAJOR")
	if not lib_dir or not major:
		problems.append("the installation names no ICU directory")
	else:
		for name in ("libicuuc", "libicui18n"):
			path = os.path.join(lib_dir, f"{name}.so.{major}")
			if not os.path.isfile(path):
				problems.append(f"{path} is missing")
			else:
				ctypes.CDLL(path)
		print("ICU", major)

	# The Wine bridge's PE binaries, which the program stages into a Wine prefix. Without them a
	# Windows application under Wine or Proton has no accessibility at all, and the installation
	# still starts and looks whole, so the names are checked one by one. The installation names them
	# where the package puts them, which the build's staged tree carries under its root only.
	wine_dir = installSettings.get("LINDA_WINE_DIR")
	if not wine_dir:
		problems.append("the installation names no Wine bridge directory")
	else:
		for name in (
			"linda_wine_bridge64.exe",
			"linda_wine_helper32.exe",
			"linda_hook64.dll",
			"linda_hook32.dll",
			"linda_browse64.dll",
			"linda_browse32.dll",
			"linda_ncalrpc_host64.exe",
			"linda_ncalrpc_host32.exe",
			"nvdaControllerClient64.dll",
			"nvdaControllerClient32.dll",
		):
			path = staged(arguments.root, os.path.join(wine_dir, "bin", name))
			if not os.path.isfile(path):
				problems.append(f"{path} is missing")
		for arch in ("bin64", "bin32"):
			path = staged(arguments.root, os.path.join(wine_dir, arch, "nvdaControllerClient.dll"))
			if not os.path.isfile(path):
				problems.append(f"{path} is missing")
		print("Wine bridge", wine_dir)

	# BrlAPI's Python binding, which the braille driver imports at start-up: without it the driver
	# reports itself unavailable and the program runs with no braille, so a package that left it out
	# would still start and still look whole.
	try:
		import brlapi
	except ImportError as error:
		problems.append(f"brlapi does not import: {error}")
	else:
		print("BrlAPI", brlapi.__file__)
		if not hasattr(brlapi, "KEY_CMD_ROUTE"):
			problems.append("brlapi has no KEY_CMD_ROUTE")

	for problem in problems:
		print(f"error: {problem}", file=sys.stderr)
	return 1 if problems else 0


if __name__ == "__main__":
	sys.exit(main())
