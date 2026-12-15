"""Harness shared by the Wine test modules: fixture compilation, the browse prefix and bridge build,
and a bridge driven directly over its RPC session, without Linda."""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import desktopSession
import harness
import pytest
from desktopSession import DesktopSession

WINE_ENV_DEFAULTS = {
	"WINEDLLOVERRIDES": "mscoree,mshtml=",
	"WINEDEBUG": "-all",
}


def _ensureSourceOnPath() -> None:
	import tempfile

	src = str(harness.SOURCE)
	if src not in sys.path:
		sys.path.insert(0, src)
	from linuxPlatform import bootstrap

	bootstrap.install()
	import globalVars

	globalVars.appDir = src
	if not globalVars.appArgs.configPath:
		globalVars.appArgs.configPath = tempfile.mkdtemp(prefix="linda-unit-wine-browse-")
	import config
	import languageHandler

	if not config.conf:
		config.initialize()
	languageHandler.setLanguage("en")
	import appModuleHandler

	appModuleHandler.initialize()
	import vision

	vision.initialize()
	import characterProcessing

	characterProcessing.initialize()
	import speech  # noqa: F401


def _compileFixture(
	sourceCode: str,
	outExe: Path,
	arch: str,
	*,
	cpp: bool,
	extraLibs: list[str] | None = None,
) -> Path:
	compiler = (
		("x86_64-w64-mingw32-g++" if cpp else "x86_64-w64-mingw32-gcc")
		if arch == "x64"
		else ("i686-w64-mingw32-g++" if cpp else "i686-w64-mingw32-gcc")
	)
	mcfgEnv = "LINDA_MINGW64_MCFGTHREAD_LIB" if arch == "x64" else "LINDA_MINGW32_MCFGTHREAD_LIB"
	mcfgIncEnv = "LINDA_MINGW64_MCFGTHREAD_INC" if arch == "x64" else "LINDA_MINGW32_MCFGTHREAD_INC"
	mcfgDir = os.environ.get(mcfgEnv, "")
	mcfgIncDir = os.environ.get(mcfgIncEnv, "")
	srcPath = outExe.with_suffix(".cpp" if cpp else ".c")
	srcPath.write_text(sourceCode, encoding="utf-8")
	cmd = [
		compiler,
		"-std=c++17" if cpp else "-std=c11",
		"-O2",
		"-Wall",
		"-Wextra",
		"-D_WIN32_WINNT=0x0601",
		"-m64" if arch == "x64" else "-m32",
		"-municode",
		"-static",
		"-static-libgcc",
		"-static-libstdc++",
		str(srcPath),
		"-o",
		str(outExe),
	]
	if mcfgIncDir:
		cmd.extend(["-isystem", mcfgIncDir])
	if mcfgDir:
		cmd.extend(["-L", mcfgDir])
	cmd.extend(extraLibs or ["-luser32", "-lgdi32", "-lole32", "-loleaut32", "-loleacc", "-luuid"])
	res = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
	assert res.returncode == 0, f"Compile failed ({outExe.name}):\n{res.stdout}\n{res.stderr}"
	return outExe


@pytest.fixture(scope="module")
def wineBrowseBuild(tmp_path_factory: pytest.TempPathFactory) -> Path:
	prebuilt = harness.ROOT / "build" / "wine"
	needed = (
		prebuilt / "bin" / "linda_wine_bridge64.exe",
		prebuilt / "bin" / "linda_wine_helper32.exe",
		prebuilt / "bin" / "linda_hook64.dll",
		prebuilt / "bin" / "linda_hook32.dll",
		prebuilt / "bin" / "linda_browse64.dll",
		prebuilt / "bin" / "linda_browse32.dll",
	)
	if all(p.is_file() for p in needed):
		return prebuilt
	for tool in ("make", "wine", "x86_64-w64-mingw32-gcc", "i686-w64-mingw32-gcc"):
		assert shutil.which(tool), f"{tool} must be on PATH inside rig"
	buildDir = tmp_path_factory.mktemp("wine-browse-build")
	res = subprocess.run(
		["make", "-C", str(harness.ROOT / "wine"), f"BUILD_DIR={buildDir}", "browse", "bridge"],
		capture_output=True,
		text=True,
		timeout=180,
		check=False,
	)
	assert res.returncode == 0, f"wine browse/bridge build failed:\n{res.stdout}\n{res.stderr}"
	return buildDir


@pytest.fixture(scope="module")
def wineBrowsePrefix(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
	prefix = tmp_path_factory.mktemp("wineprefix-browse")
	env = {**os.environ, **WINE_ENV_DEFAULTS, "WINEPREFIX": str(prefix)}
	boot = subprocess.run(
		["wineboot", "--init"],
		env=env,
		capture_output=True,
		text=True,
		timeout=90,
		check=False,
	)
	assert boot.returncode == 0, f"wineboot failed:\n{boot.stdout}\n{boot.stderr}"
	try:
		yield prefix
	finally:
		subprocess.run(["wineserver", "-k"], env=env, capture_output=True, timeout=15, check=False)


@contextlib.contextmanager
def _browseSession(directory: Path) -> Iterator[DesktopSession]:
	if desktopSession.compositor() is None:
		with DesktopSession(directory / "desktop") as desktop:
			yield desktop
		return
	import keydStandIn

	sockDir = Path(tempfile.mkdtemp(prefix="keyd", dir="/tmp"))
	try:
		sink = keydStandIn.compositorSink()
		with (
			keydStandIn.StandIn(sockDir / "socket", sink=sink) as keyboard,
			DesktopSession(directory / "desktop", standIn=keyboard) as desktop,
		):
			yield desktop
	finally:
		shutil.rmtree(sockDir, ignore_errors=True)


class _DirectWineBridge:
	def __init__(
		self,
		directory: Path,
		winePrefix: Path,
		wineBuildDir: Path,
	) -> None:
		_ensureSourceOnPath()
		from linuxPlatform.wine import server as wineServer

		self.directory = directory
		self.prefix = winePrefix
		self.buildDir = wineBuildDir
		self.infoFile = directory / "direct-bridge.json"
		self.srv = wineServer.WineBridgeServer(infoPath=str(self.infoFile))
		self.srv.registerRequestHandler("vbuf.allocShm", self._onAllocShm)
		self.vbufUpdates: list[dict[str, Any]] = []
		self.a11yEvents: list[dict[str, Any]] = []
		self.srv.registerEventListener("vbuf.update", lambda _s, _m, p: self.vbufUpdates.append(dict(p)))
		self.srv.registerEventListener("a11y.event", lambda _s, _m, p: self.a11yEvents.append(dict(p)))
		self.srv.registerEventListener("a11y.focus", lambda _s, _m, p: self.a11yEvents.append(dict(p)))
		self.srv.registerEventListener(
			"a11y.foregroundWindow",
			lambda _s, _m, p: self.a11yEvents.append({"kind": "foregroundWindow", **p}),
		)
		self.srv.start()
		self._procs: list[subprocess.Popen[str]] = []

	def _onAllocShm(
		self,
		sess: Any,
		_method: str,
		params: dict[str, Any],
		respond: Any,
	) -> None:
		minBytes = int(params.get("minBytes") or 0)
		if minBytes <= 0:
			respond(False, None, 400, "minBytes must be > 0")
			return
		docHandle = int(params.get("docHandle") or 0)
		shmPath = self.srv.createShmFile(minBytes, tag=f"vbuf-{sess.sessionId}-{docHandle}")
		if not shmPath:
			respond(False, None, 500, "Failed to create SHM file")
			return
		respond(True, {"shmPath": shmPath, "shmBytes": minBytes}, 0, "")

	def spawn(self, exe: Path, *args: str) -> subprocess.Popen[str]:
		env = {
			**os.environ,
			**WINE_ENV_DEFAULTS,
			"WINEPREFIX": str(self.prefix),
			"LINDA_WINE_BRIDGE_INFO": str(self.infoFile),
		}
		proc = subprocess.Popen(
			["wine", str(exe), *args],
			env=env,
			stdout=subprocess.PIPE,
			stderr=subprocess.PIPE,
			text=True,
		)
		self._procs.append(proc)
		return proc

	def waitSession(self, timeout: float = 20.0) -> Any:
		self.spawn(self.buildDir / "bin" / "linda_wine_bridge64.exe")
		deadline = time.monotonic() + timeout
		while time.monotonic() < deadline:
			self.srv.pumpAll()
			sessions = self.srv.getSessions()
			if sessions and any(e.get("kind") == "bridgeReady" for e in self.a11yEvents):
				return sessions[0]
			time.sleep(0.05)
		raise AssertionError("Wine bridge session did not connect in time")

	def pumpUntil(self, predicate, timeout: float = 15.0) -> Any:
		deadline = time.monotonic() + timeout
		while time.monotonic() < deadline:
			self.srv.pumpAll()
			val = predicate()
			if val:
				return val
			time.sleep(0.05)
		raise AssertionError("DirectWineBridge condition timed out")

	def close(self) -> None:
		for p in reversed(self._procs):
			if p.poll() is None:
				p.terminate()
				try:
					p.wait(3)
				except subprocess.TimeoutExpired:
					p.kill()
					p.wait()
		self.srv.stop()


# An MSAA/IA2 document, browsed by test_wine_browse and read by test_wine_bridgeObjects
BROWSE_IA2_DEMO_C = r"""
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <oleacc.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const GUID MY_IID_IAccessible2 =
	{0xE89F726E, 0xC4F4, 0x4c19, {0xBB, 0x19, 0xB6, 0x47, 0xD7, 0xFA, 0x84, 0x78}};

#ifndef IA2_ROLE_HEADING
#define IA2_ROLE_HEADING 0x413
#endif
#ifndef IA2_ROLE_SECTION
#define IA2_ROLE_SECTION 0x421
#endif
#ifndef IA2_ROLE_BLOCK_QUOTE
#define IA2_ROLE_BLOCK_QUOTE 0x42E
#endif
#ifndef IA2_ROLE_LANDMARK
#define IA2_ROLE_LANDMARK 0x429
#endif
#ifndef NAVDIR_FIRSTCHILD
#define NAVDIR_FIRSTCHILD 7
#endif

static HWND g_hwnd = NULL;
static BOOL g_checked = FALSE;
static wchar_t g_status[128] = L"IA2 Ready";

typedef struct DemoAcc DemoAcc;

typedef struct {
	HRESULT (STDMETHODCALLTYPE *QueryInterface)(void *This, REFIID riid, void **ppv);
	ULONG (STDMETHODCALLTYPE *AddRef)(void *This);
	ULONG (STDMETHODCALLTYPE *Release)(void *This);
	HRESULT (STDMETHODCALLTYPE *QueryService)(void *This, REFGUID guidService, REFIID riid, void **ppv);
} MyServiceProviderVtbl;

typedef struct {
	HRESULT (STDMETHODCALLTYPE *QueryInterface)(void *This, REFIID riid, void **ppv);
	ULONG (STDMETHODCALLTYPE *AddRef)(void *This);
	ULONG (STDMETHODCALLTYPE *Release)(void *This);
	HRESULT (STDMETHODCALLTYPE *GetTypeInfoCount)(void *This, UINT *pctinfo);
	HRESULT (STDMETHODCALLTYPE *GetTypeInfo)(void *This, UINT i, LCID lcid, ITypeInfo **ppTInfo);
	HRESULT (STDMETHODCALLTYPE *GetIDsOfNames)(void *This, REFIID, LPOLESTR *, UINT, LCID, DISPID *);
	HRESULT (STDMETHODCALLTYPE *Invoke)(
		void *This, DISPID, REFIID, LCID, WORD, DISPPARAMS *, VARIANT *, EXCEPINFO *, UINT *
	);
	HRESULT (STDMETHODCALLTYPE *get_accParent)(void *This, IDispatch **ppdispParent);
	HRESULT (STDMETHODCALLTYPE *get_accChildCount)(void *This, long *pcountChildren);
	HRESULT (STDMETHODCALLTYPE *get_accChild)(void *This, VARIANT varChild, IDispatch **ppdispChild);
	HRESULT (STDMETHODCALLTYPE *get_accName)(void *This, VARIANT varChild, BSTR *pszName);
	HRESULT (STDMETHODCALLTYPE *get_accValue)(void *This, VARIANT varChild, BSTR *pszValue);
	HRESULT (STDMETHODCALLTYPE *get_accDescription)(void *This, VARIANT varChild, BSTR *pszDesc);
	HRESULT (STDMETHODCALLTYPE *get_accRole)(void *This, VARIANT varChild, VARIANT *pvarRole);
	HRESULT (STDMETHODCALLTYPE *get_accState)(void *This, VARIANT varChild, VARIANT *pvarState);
	HRESULT (STDMETHODCALLTYPE *get_accHelp)(void *This, VARIANT varChild, BSTR *pszHelp);
	HRESULT (STDMETHODCALLTYPE *get_accHelpTopic)(void *This, BSTR *, VARIANT, long *);
	HRESULT (STDMETHODCALLTYPE *get_accKeyboardShortcut)(void *This, VARIANT, BSTR *);
	HRESULT (STDMETHODCALLTYPE *get_accFocus)(void *This, VARIANT *pvarChild);
	HRESULT (STDMETHODCALLTYPE *get_accSelection)(void *This, VARIANT *pvarChildren);
	HRESULT (STDMETHODCALLTYPE *get_accDefaultAction)(void *This, VARIANT varChild, BSTR *pszDefaultAction);
	HRESULT (STDMETHODCALLTYPE *accSelect)(void *This, long flagsSelect, VARIANT varChild);
	HRESULT (STDMETHODCALLTYPE *accLocation)(
		void *This, long *pxLeft, long *pyTop, long *pcxWidth, long *pcyHeight, VARIANT varChild
	);
	HRESULT (STDMETHODCALLTYPE *accNavigate)(void *This, long navDir, VARIANT varStart, VARIANT *pvarEnd);
	HRESULT (STDMETHODCALLTYPE *accHitTest)(void *This, long xLeft, long yTop, VARIANT *pvarChild);
	HRESULT (STDMETHODCALLTYPE *accDoDefaultAction)(void *This, VARIANT varChild);
	HRESULT (STDMETHODCALLTYPE *put_accName)(void *This, VARIANT varChild, BSTR szName);
	HRESULT (STDMETHODCALLTYPE *put_accValue)(void *This, VARIANT varChild, BSTR szValue);
	HRESULT (STDMETHODCALLTYPE *get_nRelations)(void *This, long *nRelations);
	HRESULT (STDMETHODCALLTYPE *get_relation)(void *This, long, IUnknown **);
	HRESULT (STDMETHODCALLTYPE *get_relations)(void *This, long, IUnknown **, long *);
	HRESULT (STDMETHODCALLTYPE *role)(void *This, long *role);
	HRESULT (STDMETHODCALLTYPE *scrollTo)(void *This, long scrollType);
	HRESULT (STDMETHODCALLTYPE *scrollToPoint)(void *This, long coordinateType, long x, long y);
	HRESULT (STDMETHODCALLTYPE *get_groupPosition)(void *This, long *, long *, long *);
	HRESULT (STDMETHODCALLTYPE *get_states)(void *This, long *states);
	HRESULT (STDMETHODCALLTYPE *get_extendedRole)(void *This, BSTR *);
	HRESULT (STDMETHODCALLTYPE *get_localizedExtendedRole)(void *This, BSTR *);
	HRESULT (STDMETHODCALLTYPE *get_nExtendedStates)(void *This, long *);
	HRESULT (STDMETHODCALLTYPE *get_extendedStates)(void *This, long, BSTR **, long *);
	HRESULT (STDMETHODCALLTYPE *get_localizedExtendedStates)(void *This, long, BSTR **, long *);
	HRESULT (STDMETHODCALLTYPE *get_uniqueID)(void *This, long *uniqueID);
	HRESULT (STDMETHODCALLTYPE *get_windowHandle)(void *This, HWND *windowHandle);
	HRESULT (STDMETHODCALLTYPE *get_indexInParent)(void *This, long *indexInParent);
	HRESULT (STDMETHODCALLTYPE *get_locale)(void *This, void *locale);
	HRESULT (STDMETHODCALLTYPE *get_attributes)(void *This, BSTR *attributes);
} MyIA2Vtbl;

struct DemoAcc {
	const MyIA2Vtbl *lpVtbl;
	const MyServiceProviderVtbl *spVtbl;
	LONG ref_count;
	int id;
	long msaa_role;
	long ia2_role;
	long state;
	const wchar_t *name;
	wchar_t value[256];
	const wchar_t *attrs;
	const wchar_t *def_action;
	int action_kind; /* 1=status link, 2=toggle chk */
	DemoAcc *parent;
	DemoAcc *children[16];
	int child_count;
};

static DemoAcc *g_nodes[32];
static int g_node_count = 0;

static DemoAcc *acc_from_sp(void *sp) {
	return (DemoAcc *)((char *)sp - offsetof(DemoAcc, spVtbl));
}

static HRESULT STDMETHODCALLTYPE sp_qi(void *This, REFIID riid, void **ppv) {
	DemoAcc *d = acc_from_sp(This);
	return d->lpVtbl->QueryInterface(d, riid, ppv);
}
static ULONG STDMETHODCALLTYPE sp_addref(void *This) {
	DemoAcc *d = acc_from_sp(This);
	return d->lpVtbl->AddRef(d);
}
static ULONG STDMETHODCALLTYPE sp_release(void *This) {
	DemoAcc *d = acc_from_sp(This);
	return d->lpVtbl->Release(d);
}
static HRESULT STDMETHODCALLTYPE sp_query_service(
	void *This, REFGUID guidService, REFIID riid, void **ppv
) {
	DemoAcc *d = acc_from_sp(This);
	if (!ppv) return E_POINTER;
	*ppv = NULL;
	if (IsEqualGUID(guidService, &MY_IID_IAccessible2) || IsEqualGUID(guidService, &IID_IAccessible) ||
		IsEqualGUID(riid, &MY_IID_IAccessible2)) {
		return d->lpVtbl->QueryInterface(d, riid, ppv);
	}
	return E_NOINTERFACE;
}

static const MyServiceProviderVtbl g_sp_vtbl = {sp_qi, sp_addref, sp_release, sp_query_service};

static HRESULT STDMETHODCALLTYPE acc_qi(void *This, REFIID riid, void **ppv) {
	DemoAcc *d = (DemoAcc *)This;
	if (!ppv) return E_POINTER;
	*ppv = NULL;
	if (IsEqualIID(riid, &IID_IUnknown) || IsEqualIID(riid, &IID_IDispatch) ||
		IsEqualIID(riid, &IID_IAccessible) || IsEqualIID(riid, &MY_IID_IAccessible2)) {
		*ppv = d;
		d->lpVtbl->AddRef(d);
		return S_OK;
	}
	if (IsEqualIID(riid, &IID_IServiceProvider)) {
		*ppv = &d->spVtbl;
		d->lpVtbl->AddRef(d);
		return S_OK;
	}
	return E_NOINTERFACE;
}
static ULONG STDMETHODCALLTYPE acc_addref(void *This) {
	DemoAcc *d = (DemoAcc *)This;
	return (ULONG)InterlockedIncrement(&d->ref_count);
}
static ULONG STDMETHODCALLTYPE acc_release(void *This) {
	DemoAcc *d = (DemoAcc *)This;
	return (ULONG)InterlockedDecrement(&d->ref_count);
}
static HRESULT STDMETHODCALLTYPE acc_gtic(void *This, UINT *p) { (void)This; *p = 0; return S_OK; }
static HRESULT STDMETHODCALLTYPE acc_gti(void *This, UINT i, LCID l, ITypeInfo **p) {
	(void)This; (void)i; (void)l; *p = NULL; return E_NOTIMPL;
}
static HRESULT STDMETHODCALLTYPE acc_gidon(
	void *This, REFIID r, LPOLESTR *n, UINT c, LCID l, DISPID *d
) {
	(void)This; (void)r; (void)n; (void)c; (void)l; (void)d; return E_NOTIMPL;
}
static HRESULT STDMETHODCALLTYPE acc_invoke(
	void *This, DISPID d, REFIID r, LCID l, WORD w, DISPPARAMS *p, VARIANT *v, EXCEPINFO *e, UINT *u
) {
	(void)This; (void)d; (void)r; (void)l; (void)w; (void)p; (void)v; (void)e; (void)u; return E_NOTIMPL;
}
static HRESULT STDMETHODCALLTYPE acc_parent(void *This, IDispatch **pp) {
	DemoAcc *d = (DemoAcc *)This;
	if (!pp) return E_POINTER;
	*pp = NULL;
	if (d->parent) {
		*pp = (IDispatch *)d->parent;
		d->parent->lpVtbl->AddRef(d->parent);
		return S_OK;
	}
	return S_FALSE;
}
static HRESULT STDMETHODCALLTYPE acc_child_count(void *This, long *pc) {
	DemoAcc *d = (DemoAcc *)This;
	*pc = d->child_count;
	return S_OK;
}
static HRESULT STDMETHODCALLTYPE acc_child(void *This, VARIANT v, IDispatch **pp) {
	DemoAcc *d = (DemoAcc *)This;
	*pp = NULL;
	if (v.vt == VT_I4 && v.lVal >= 1 && v.lVal <= d->child_count) {
		DemoAcc *c = d->children[v.lVal - 1];
		*pp = (IDispatch *)c;
		c->lpVtbl->AddRef(c);
		return S_OK;
	}
	return E_INVALIDARG;
}
static HRESULT STDMETHODCALLTYPE acc_name(void *This, VARIANT v, BSTR *pb) {
	DemoAcc *d = (DemoAcc *)This;
	(void)v;
	if (!d->name || !d->name[0]) return S_FALSE;
	*pb = SysAllocString(d->name);
	return S_OK;
}
static HRESULT STDMETHODCALLTYPE acc_value(void *This, VARIANT v, BSTR *pb) {
	DemoAcc *d = (DemoAcc *)This;
	(void)v;
	if (!d->value[0]) return S_FALSE;
	*pb = SysAllocString(d->value);
	return S_OK;
}
static HRESULT STDMETHODCALLTYPE acc_desc(void *This, VARIANT v, BSTR *pb) {
	(void)This; (void)v; *pb = NULL; return S_FALSE;
}
static HRESULT STDMETHODCALLTYPE acc_role(void *This, VARIANT v, VARIANT *pv) {
	DemoAcc *d = (DemoAcc *)This;
	(void)v;
	VariantInit(pv);
	pv->vt = VT_I4;
	pv->lVal = d->msaa_role;
	return S_OK;
}
static HRESULT STDMETHODCALLTYPE acc_state(void *This, VARIANT v, VARIANT *pv) {
	DemoAcc *d = (DemoAcc *)This;
	(void)v;
	VariantInit(pv);
	pv->vt = VT_I4;
	long st = d->state;
	if (d->action_kind == 2 && g_checked) st |= STATE_SYSTEM_CHECKED;
	pv->lVal = st;
	return S_OK;
}
static HRESULT STDMETHODCALLTYPE acc_help(void *This, VARIANT v, BSTR *pb) {
	(void)This; (void)v; *pb = NULL; return S_FALSE;
}
static HRESULT STDMETHODCALLTYPE acc_help_topic(void *This, BSTR *pb, VARIANT v, long *pl) {
	(void)This; (void)pb; (void)v; (void)pl; return S_FALSE;
}
static HRESULT STDMETHODCALLTYPE acc_shortcut(void *This, VARIANT v, BSTR *pb) {
	(void)This; (void)v; *pb = NULL; return S_FALSE;
}
static HRESULT STDMETHODCALLTYPE acc_focus(void *This, VARIANT *pv) {
	(void)This;
	VariantInit(pv);
	pv->vt = VT_I4;
	pv->lVal = CHILDID_SELF;
	return S_OK;
}
static HRESULT STDMETHODCALLTYPE acc_selection(void *This, VARIANT *pv) {
	(void)This; VariantInit(pv); return S_FALSE;
}
static HRESULT STDMETHODCALLTYPE acc_def_action(void *This, VARIANT v, BSTR *pb) {
	DemoAcc *d = (DemoAcc *)This;
	(void)v;
	if (!d->def_action) return S_FALSE;
	*pb = SysAllocString(d->def_action);
	return S_OK;
}
static HRESULT STDMETHODCALLTYPE acc_select(void *This, long f, VARIANT v) {
	(void)This; (void)f; (void)v; return S_OK;
}
static HRESULT STDMETHODCALLTYPE acc_loc(
	void *This, long *x, long *y, long *w, long *h, VARIANT v
) {
	(void)This; (void)v;
	RECT r = {20, 20, 420, 80};
	if (g_hwnd) GetWindowRect(g_hwnd, &r);
	*x = r.left + 10; *y = r.top + 30; *w = 200; *h = 24;
	return S_OK;
}
static HRESULT STDMETHODCALLTYPE acc_nav(void *This, long dir, VARIANT start, VARIANT *end) {
	DemoAcc *d = (DemoAcc *)This;
	VariantInit(end);
	if (dir != NAVDIR_FIRSTCHILD || start.vt != VT_I4) return S_FALSE;
	DemoAcc *target = NULL;
	if (start.lVal == CHILDID_SELF) {
		if (d->child_count > 0) target = d->children[0];
	} else if (start.lVal >= 1 && start.lVal <= d->child_count) {
		DemoAcc *parentChild = d->children[start.lVal - 1];
		if (parentChild->child_count > 0) target = parentChild->children[0];
	}
	if (!target) return S_FALSE;
	target->lpVtbl->AddRef(target);
	end->vt = VT_DISPATCH;
	end->pdispVal = (IDispatch *)target;
	return S_OK;
}
static HRESULT STDMETHODCALLTYPE acc_hittest(void *This, long x, long y, VARIANT *pv) {
	(void)This; (void)x; (void)y; VariantInit(pv); pv->vt = VT_I4; pv->lVal = CHILDID_SELF; return S_OK;
}
static HRESULT STDMETHODCALLTYPE acc_do_def(void *This, VARIANT v) {
	DemoAcc *d = (DemoAcc *)This;
	(void)v;
	if (d->action_kind == 1) {
		wcsncpy(g_status, L"IA2 Clicked", 127);
		return S_OK;
	}
	if (d->action_kind == 2) {
		g_checked = !g_checked;
		return S_OK;
	}
	return S_FALSE;
}
static HRESULT STDMETHODCALLTYPE acc_put_name(void *This, VARIANT v, BSTR b) {
	(void)This; (void)v; (void)b; return E_NOTIMPL;
}
static HRESULT STDMETHODCALLTYPE acc_put_value(void *This, VARIANT v, BSTR b) {
	DemoAcc *d = (DemoAcc *)This;
	(void)v;
	if (b) wcsncpy(d->value, b, 255);
	return S_OK;
}
static HRESULT STDMETHODCALLTYPE ia2_nrel(void *This, long *p) { (void)This; *p = 0; return S_OK; }
static HRESULT STDMETHODCALLTYPE ia2_rel(void *This, long i, IUnknown **p) {
	(void)This; (void)i; *p = NULL; return E_NOTIMPL;
}
static HRESULT STDMETHODCALLTYPE ia2_rels(void *This, long m, IUnknown **p, long *n) {
	(void)This; (void)m; (void)p; *n = 0; return S_OK;
}
static HRESULT STDMETHODCALLTYPE ia2_role(void *This, long *pr) {
	DemoAcc *d = (DemoAcc *)This;
	*pr = d->ia2_role ? d->ia2_role : d->msaa_role;
	return S_OK;
}
static HRESULT STDMETHODCALLTYPE ia2_scroll(void *This, long t) { (void)This; (void)t; return S_OK; }
static HRESULT STDMETHODCALLTYPE ia2_scroll_pt(void *This, long c, long x, long y) {
	(void)This; (void)c; (void)x; (void)y; return S_OK;
}
static HRESULT STDMETHODCALLTYPE ia2_grp(void *This, long *a, long *b, long *c) {
	(void)This; *a = 0; *b = 0; *c = 0; return S_FALSE;
}
static HRESULT STDMETHODCALLTYPE ia2_states(void *This, long *p) {
	DemoAcc *d = (DemoAcc *)This;
	*p = (d->msaa_role == ROLE_SYSTEM_TEXT && (d->state & STATE_SYSTEM_FOCUSABLE)) ? 0x00000040L : 0;
	return S_OK;
}
static HRESULT STDMETHODCALLTYPE ia2_er(void *This, BSTR *p) { (void)This; *p = NULL; return S_FALSE; }
static HRESULT STDMETHODCALLTYPE ia2_ler(void *This, BSTR *p) { (void)This; *p = NULL; return S_FALSE; }
static HRESULT STDMETHODCALLTYPE ia2_nes(void *This, long *p) { (void)This; *p = 0; return S_OK; }
static HRESULT STDMETHODCALLTYPE ia2_es(void *This, long m, BSTR **p, long *n) {
	(void)This; (void)m; (void)p; *n = 0; return S_OK;
}
static HRESULT STDMETHODCALLTYPE ia2_les(void *This, long m, BSTR **p, long *n) {
	(void)This; (void)m; (void)p; *n = 0; return S_OK;
}
static HRESULT STDMETHODCALLTYPE ia2_uid(void *This, long *p) {
	DemoAcc *d = (DemoAcc *)This;
	*p = d->id;
	return S_OK;
}
static HRESULT STDMETHODCALLTYPE ia2_hwnd(void *This, HWND *p) { (void)This; *p = g_hwnd; return S_OK; }
static HRESULT STDMETHODCALLTYPE ia2_idx(void *This, long *p) { (void)This; *p = 0; return S_OK; }
static HRESULT STDMETHODCALLTYPE ia2_loc(void *This, void *loc) {
	(void)This; (void)loc; return E_NOTIMPL;
}
static HRESULT STDMETHODCALLTYPE ia2_attrs(void *This, BSTR *pb) {
	DemoAcc *d = (DemoAcc *)This;
	if (!d->attrs || !d->attrs[0]) return S_FALSE;
	*pb = SysAllocString(d->attrs);
	return S_OK;
}

static const MyIA2Vtbl g_ia2_vtbl = {
	acc_qi, acc_addref, acc_release, acc_gtic, acc_gti, acc_gidon, acc_invoke,
	acc_parent, acc_child_count, acc_child, acc_name, acc_value, acc_desc, acc_role,
	acc_state, acc_help, acc_help_topic, acc_shortcut, acc_focus, acc_selection,
	acc_def_action, acc_select, acc_loc, acc_nav, acc_hittest, acc_do_def,
	acc_put_name, acc_put_value,
	ia2_nrel, ia2_rel, ia2_rels, ia2_role, ia2_scroll, ia2_scroll_pt, ia2_grp,
	ia2_states, ia2_er, ia2_ler, ia2_nes, ia2_es, ia2_les, ia2_uid, ia2_hwnd, ia2_idx,
	ia2_loc, ia2_attrs
};

static DemoAcc *mk(
	long msaa_role,
	long ia2_role,
	long state,
	const wchar_t *name,
	const wchar_t *attrs,
	const wchar_t *def_act,
	int action_kind
) {
	DemoAcc *d = (DemoAcc *)calloc(1, sizeof(DemoAcc));
	d->lpVtbl = &g_ia2_vtbl;
	d->spVtbl = &g_sp_vtbl;
	d->ref_count = 1;
	d->id = g_node_count + 1;
	d->msaa_role = msaa_role;
	d->ia2_role = ia2_role;
	d->state = state;
	d->name = name;
	d->attrs = attrs;
	d->def_action = def_act;
	d->action_kind = action_kind;
	g_nodes[g_node_count++] = d;
	return d;
}

static void add_child(DemoAcc *p, DemoAcc *c) {
	c->parent = p;
	p->children[p->child_count++] = c;
}

static DemoAcc *build_ia2_tree(void) {
	DemoAcc *doc = mk(
		ROLE_SYSTEM_DOCUMENT, ROLE_SYSTEM_DOCUMENT, STATE_SYSTEM_FOCUSABLE | STATE_SYSTEM_FOCUSED,
		L"Wine Browse IA2 Demo", NULL, NULL, 0
	);
	DemoAcc *h1 = mk(ROLE_SYSTEM_TEXT, IA2_ROLE_HEADING, 0, L"IA2 Title", L"level:1;", NULL, 0);
	DemoAcc *main_sec = mk(ROLE_SYSTEM_GROUPING, IA2_ROLE_LANDMARK, 0, L"Main Section", L"xml-roles:main;", NULL, 0);
	DemoAcc *bq = mk(ROLE_SYSTEM_GROUPING, IA2_ROLE_BLOCK_QUOTE, 0, NULL, L"tag:blockquote;", NULL, 0);
	add_child(bq, mk(ROLE_SYSTEM_STATICTEXT, ROLE_SYSTEM_STATICTEXT, 0, L"IA2 Quote text.", NULL, NULL, 0));
	add_child(main_sec, bq);
	add_child(main_sec, mk(ROLE_SYSTEM_GRAPHIC, ROLE_SYSTEM_GRAPHIC, 0, L"IA2 Icon", NULL, NULL, 0));

	DemoAcc *lnk = mk(
		ROLE_SYSTEM_LINK, ROLE_SYSTEM_LINK, STATE_SYSTEM_LINKED | STATE_SYSTEM_FOCUSABLE,
		L"IA2 Link", NULL, L"jump", 1
	);
	DemoAcc *btn = mk(
		ROLE_SYSTEM_PUSHBUTTON, ROLE_SYSTEM_PUSHBUTTON, STATE_SYSTEM_FOCUSABLE,
		L"IA2 Button", NULL, L"press", 1
	);
	DemoAcc *edt = mk(
		ROLE_SYSTEM_TEXT, ROLE_SYSTEM_TEXT, STATE_SYSTEM_FOCUSABLE,
		L"IA2 Input", NULL, NULL, 0
	);
	DemoAcc *chk = mk(
		ROLE_SYSTEM_CHECKBUTTON, ROLE_SYSTEM_CHECKBUTTON, STATE_SYSTEM_FOCUSABLE,
		L"IA2 Agree", NULL, L"check", 2
	);
	DemoAcc *lst = mk(ROLE_SYSTEM_LIST, ROLE_SYSTEM_LIST, STATE_SYSTEM_READONLY, L"IA2 List", NULL, NULL, 0);
	add_child(lst, mk(ROLE_SYSTEM_LISTITEM, ROLE_SYSTEM_LISTITEM, STATE_SYSTEM_READONLY, L"IA2 Alpha", NULL, NULL, 0));
	add_child(lst, mk(ROLE_SYSTEM_LISTITEM, ROLE_SYSTEM_LISTITEM, STATE_SYSTEM_READONLY, L"IA2 Beta", NULL, NULL, 0));

	DemoAcc *tbl = mk(ROLE_SYSTEM_TABLE, ROLE_SYSTEM_TABLE, 0, L"IA2 Table", NULL, NULL, 0);
	DemoAcc *r0 = mk(ROLE_SYSTEM_ROW, ROLE_SYSTEM_ROW, 0, NULL, NULL, NULL, 0);
	add_child(r0, mk(ROLE_SYSTEM_COLUMNHEADER, ROLE_SYSTEM_COLUMNHEADER, 0, L"Col1", NULL, NULL, 0));
	add_child(r0, mk(ROLE_SYSTEM_COLUMNHEADER, ROLE_SYSTEM_COLUMNHEADER, 0, L"Col2", NULL, NULL, 0));
	DemoAcc *r1 = mk(ROLE_SYSTEM_ROW, ROLE_SYSTEM_ROW, 0, NULL, NULL, NULL, 0);
	add_child(r1, mk(ROLE_SYSTEM_CELL, ROLE_SYSTEM_CELL, 0, L"Cell A1", NULL, NULL, 0));
	add_child(r1, mk(ROLE_SYSTEM_CELL, ROLE_SYSTEM_CELL, 0, L"Cell B1", NULL, NULL, 0));
	add_child(tbl, r0);
	add_child(tbl, r1);

	/* What Gecko exposes inside an HTML link: a link whose text child is ROLE_SYSTEM_TEXT with
	   no IAccessibleText, accName the visible label, accValue the target URL, and only the
	   read-only state. */
	DemoAcc *linkWithText = mk(
		ROLE_SYSTEM_LINK, ROLE_SYSTEM_LINK, STATE_SYSTEM_LINKED | STATE_SYSTEM_FOCUSABLE,
		L"Example Docs", NULL, L"jump", 1
	);
	DemoAcc *linkText = mk(
		ROLE_SYSTEM_TEXT, ROLE_SYSTEM_TEXT, STATE_SYSTEM_READONLY,
		L"Example Docs", NULL, NULL, 0
	);
	wcsncpy(linkText->value, L"https://example.org/docs", 255);
	linkText->value[255] = L'\0';
	add_child(linkWithText, linkText);

	add_child(doc, h1);
	add_child(doc, main_sec);
	add_child(doc, lnk);
	add_child(doc, btn);
	add_child(doc, edt);
	add_child(doc, chk);
	add_child(doc, lst);
	add_child(doc, tbl);
	add_child(doc, linkWithText);
	return doc;
}

static LRESULT CALLBACK wnd_proc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
	if (msg == WM_GETOBJECT && (LONG)lParam == OBJID_CLIENT && g_nodes[0]) {
		return LresultFromObject(&IID_IAccessible, wParam, (LPUNKNOWN)g_nodes[0]);
	}
	if (msg == WM_SETFOCUS) {
		NotifyWinEvent(EVENT_OBJECT_FOCUS, hwnd, OBJID_CLIENT, CHILDID_SELF);
		return 0;
	}
	if (msg == WM_DESTROY) {
		PostQuitMessage(0);
		return 0;
	}
	return DefWindowProcW(hwnd, msg, wParam, lParam);
}

int WINAPI wWinMain(HINSTANCE hInst, HINSTANCE hPrev, LPWSTR lpCmdLine, int nCmdShow) {
	(void)hPrev; (void)lpCmdLine;
	CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
	build_ia2_tree();

	WNDCLASSEXW wc;
	memset(&wc, 0, sizeof(wc));
	wc.cbSize = sizeof(wc);
	wc.lpfnWndProc = wnd_proc;
	wc.hInstance = hInst;
	wc.lpszClassName = L"LindaBrowseIa2Demo";
	RegisterClassExW(&wc);

	g_hwnd = CreateWindowExW(
		0, L"LindaBrowseIa2Demo", L"Wine Browse IA2 Demo Window",
		WS_OVERLAPPEDWINDOW, 40, 40, 720, 520, NULL, NULL, hInst, NULL
	);
	ShowWindow(g_hwnd, nCmdShow);
	UpdateWindow(g_hwnd);

	MSG msg;
	while (GetMessageW(&msg, NULL, 0, 0) > 0) {
		TranslateMessage(&msg);
		DispatchMessageW(&msg);
	}
	CoUninitialize();
	return 0;
}
"""
