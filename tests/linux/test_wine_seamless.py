"""End-to-end and unit tests for M5 seamless Wine/Proton UX inside tests/linux/rig.

Runs on both X11 (marco) and Wayland (sway with keydStandIn) without manual
LINDA_WINE_BRIDGE_INFO wiring in zero-setup tests, verifying:
- PE asset resolution (paths.py) and discovery gating
- Automatic fresh-prefix activation (64-bit & 32-bit UIA/MSAA, Browse Mode; 64-bit Controller Client)
- Single-step setup (linda --setup-wine, --unsetup-wine, SERVICE_AUTO_START, system32/syswow64 shims)
- Custom WINELOADER & pressure-vessel container simulation (--wine-exec & ProgramData fallback)
- Spaces + Unicode prefix, stale /tmp/.wine-<uid>/server-* + zombie resilience, dual prefixes,
  pure win32 prefix handling, and clean shutdown.

	LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_wine_seamless.py
	LINDA_RIG_COMPOSITOR=sway nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_wine_seamless.py
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import desktopSession
import harness
import pytest
import webSession
from desktopSession import DesktopSession

SESSION_CONFIG = harness.HERE / "fixtures" / "sessionConfig" / "nvda.ini"
WINE_ENV_DEFAULTS = {
	"WINEDLLOVERRIDES": "mscoree,mshtml=",
	"WINEDEBUG": "-all",
}
TIMED_SPEECH = {"LINDA_TRANSCRIPT_MODE": "timed", "LINDA_TRANSCRIPT_MS_PER_CHAR": "8"}

INSPECT_PLUGIN = '''\
"""Test globalPlugin recording braille cells and exposing WineBridgeServer session count."""

import json
import os
import threading
import time
from pathlib import Path

import braille
import braille.extensions
import globalPluginHandler
from braille.display import DisplayDimensions
from linuxPlatform.wine import manager as wineManager
from linuxPlatform.wine import server as wineServer


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def __init__(self) -> None:
		super().__init__()
		self._braillePath = Path(p) if (p := os.environ.get("LINDA_BRAILLE_FILE")) else None
		self._statusPath = Path(p) if (p := os.environ.get("LINDA_SEAMLESS_STATUS")) else None
		self._lock = threading.Lock()
		self._stop = threading.Event()
		if self._braillePath is not None:
			self._braillePath.parent.mkdir(parents=True, exist_ok=True)
			braille.extensions.filter_displayDimensions.register(self._filterDisplayDimensions)
			braille.extensions.pre_writeCells.register(self._onPreWriteCells)
		if self._statusPath is not None:
			self._statusPath.parent.mkdir(parents=True, exist_ok=True)
			threading.Thread(target=self._writeLoop, name="seamlessStatus", daemon=True).start()

	def _filterDisplayDimensions(self, dimensions: DisplayDimensions) -> DisplayDimensions:
		if dimensions.displaySize > 0:
			return dimensions
		return DisplayDimensions(numRows=1, numCols=80)

	def _onPreWriteCells(self, cells: list[int], rawText: str, currentCellCount: int) -> None:
		if self._braillePath is None:
			return
		with self._lock:
			with open(self._braillePath, "a", encoding="utf-8") as f:
				f.write(json.dumps({"rawText": rawText}) + "\\n")

	def _writeLoop(self) -> None:
		while not self._stop.is_set():
			sessions = []
			for s in wineServer.getSessions():
				if s.isClosed():
					continue
				st = wineManager._sessions.get(s.sessionId)
				sessions.append(
					{
						"sessionId": s.sessionId,
						"prefixId": s.prefixId,
						"arch": s.arch,
						"exeName": s.exeName,
						"winePid": s.winePid,
						"foregroundHwnd": st.foregroundHwnd if st is not None else 0,
						"foregroundActive": st.foregroundActive if st is not None else False,
					}
				)
			tmp = self._statusPath.with_suffix(".tmp")
			try:
				tmp.write_text(json.dumps({"sessions": sessions}), encoding="utf-8")
				os.replace(tmp, self._statusPath)
			except OSError:
				pass
			self._stop.wait(0.2)

	def terminate(self) -> None:
		self._stop.set()
		if self._braillePath is not None:
			braille.extensions.filter_displayDimensions.unregister(self._filterDisplayDimensions)
			braille.extensions.pre_writeCells.unregister(self._onPreWriteCells)
		super().terminate()
'''

WIN32_UI_C = r"""
#define UNICODE
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>

#define ID_BTN_APPLY 101
#define ID_CHK_OPT 102

static HWND g_btn = NULL;
static HWND g_chk = NULL;

static LRESULT CALLBACK wnd_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
	switch (msg) {
	case WM_CREATE: {
		HINSTANCE inst = ((CREATESTRUCTW *)lp)->hInstance;
		g_btn = CreateWindowW(
			L"BUTTON", L"Apply Action",
			WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_DEFPUSHBUTTON,
			20, 20, 140, 30, hwnd, (HMENU)ID_BTN_APPLY, inst, NULL
		);
		g_chk = CreateWindowW(
			L"BUTTON", L"Enable Option",
			WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_AUTOCHECKBOX,
			20, 60, 160, 28, hwnd, (HMENU)ID_CHK_OPT, inst, NULL
		);
		return 0;
	}
	case WM_SETFOCUS:
		if (g_btn) SetFocus(g_btn);
		return 0;
	case WM_CLOSE:
		DestroyWindow(hwnd);
		return 0;
	case WM_DESTROY:
		PostQuitMessage(0);
		return 0;
	}
	return DefWindowProcW(hwnd, msg, wp, lp);
}

int WINAPI wWinMain(HINSTANCE hInst, HINSTANCE prev, LPWSTR cmd, int show) {
	(void)prev;
	(void)cmd;
	WNDCLASSW wc = {0};
	wc.lpfnWndProc = wnd_proc;
	wc.hInstance = hInst;
	wc.lpszClassName = L"LindaSeamlessWin32Class";
	wc.hbrBackground = (HBRUSH)(COLOR_WINDOW + 1);
	if (!RegisterClassW(&wc)) return 1;

	HWND hwnd = CreateWindowExW(
		0, wc.lpszClassName, L"Seamless Win32 Demo",
		WS_OVERLAPPEDWINDOW | WS_VISIBLE,
		100, 100, 320, 200, NULL, NULL, hInst, NULL
	);
	if (!hwnd) return 2;
	ShowWindow(hwnd, show ? show : SW_SHOW);
	UpdateWindow(hwnd);
	SetForegroundWindow(hwnd);
	if (g_btn) SetFocus(g_btn);

	MSG msg;
	while (GetMessageW(&msg, NULL, 0, 0) > 0) {
		if (!IsDialogMessageW(hwnd, &msg)) {
			TranslateMessage(&msg);
			DispatchMessageW(&msg);
		}
	}
	return 0;
}
"""

BROWSE_UIA_MINIMAL_CPP = r"""
#define UNICODE
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <uiautomation.h>
#include <cstdlib>
#include <cstring>

#ifndef UIA_HeadingLevelPropertyId
#define UIA_HeadingLevelPropertyId 30173
#endif

static HWND g_hwnd = NULL;

enum class Kind { Doc, H1, H2, Link };

struct Node : public IRawElementProviderSimple, public IRawElementProviderFragment, public IRawElementProviderFragmentRoot {
	LONG refs = 1;
	int id;
	Kind kind;
	wchar_t name[128];
	int heading_level = 0;
	Node *parent = nullptr;
	Node *children[4] = {};
	int nchildren = 0;
	int sibling_idx = 0;

	Node(int nid, Kind k, const wchar_t *nm, int hl = 0) : id(nid), kind(k), heading_level(hl) {
		wcsncpy(name, nm, 127);
		name[127] = L'\0';
	}
	void add(Node *c) {
		c->parent = this;
		c->sibling_idx = nchildren;
		children[nchildren++] = c;
	}
	HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) override {
		if (!ppv) return E_POINTER;
		*ppv = nullptr;
		if (riid == IID_IUnknown || riid == IID_IRawElementProviderSimple) {
			*ppv = static_cast<IRawElementProviderSimple *>(this);
		} else if (riid == IID_IRawElementProviderFragment) {
			*ppv = static_cast<IRawElementProviderFragment *>(this);
		} else if (riid == IID_IRawElementProviderFragmentRoot && kind == Kind::Doc) {
			*ppv = static_cast<IRawElementProviderFragmentRoot *>(this);
		} else {
			return E_NOINTERFACE;
		}
		AddRef();
		return S_OK;
	}
	ULONG STDMETHODCALLTYPE AddRef() override { return static_cast<ULONG>(InterlockedIncrement(&refs)); }
	ULONG STDMETHODCALLTYPE Release() override {
		ULONG r = static_cast<ULONG>(InterlockedDecrement(&refs));
		if (r == 0) delete this;
		return r;
	}
	HRESULT STDMETHODCALLTYPE get_ProviderOptions(ProviderOptions *pRet) override {
		if (!pRet) return E_POINTER;
		*pRet = ProviderOptions_ServerSideProvider;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetPatternProvider(PATTERNID, IUnknown **ppRet) override {
		if (!ppRet) return E_POINTER;
		*ppRet = nullptr;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetPropertyValue(PROPERTYID pid, VARIANT *pRet) override {
		if (!pRet) return E_POINTER;
		VariantInit(pRet);
		if (pid == UIA_NamePropertyId) {
			pRet->vt = VT_BSTR;
			pRet->bstrVal = SysAllocString(name);
			return S_OK;
		}
		if (pid == UIA_ControlTypePropertyId) {
			pRet->vt = VT_I4;
			if (kind == Kind::Doc) pRet->lVal = UIA_DocumentControlTypeId;
			else if (kind == Kind::Link) pRet->lVal = UIA_HyperlinkControlTypeId;
			else pRet->lVal = UIA_TextControlTypeId;
			return S_OK;
		}
		if (pid == UIA_HeadingLevelPropertyId && heading_level > 0) {
			pRet->vt = VT_I4;
			pRet->lVal = 80050 + heading_level;
			return S_OK;
		}
		if (pid == UIA_IsContentElementPropertyId || pid == UIA_IsControlElementPropertyId) {
			pRet->vt = VT_BOOL;
			pRet->boolVal = VARIANT_TRUE;
			return S_OK;
		}
		if (pid == UIA_HasKeyboardFocusPropertyId || pid == UIA_IsKeyboardFocusablePropertyId) {
			pRet->vt = VT_BOOL;
			pRet->boolVal = (kind == Kind::Doc || kind == Kind::Link) ? VARIANT_TRUE : VARIANT_FALSE;
			return S_OK;
		}
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_HostRawElementProvider(IRawElementProviderSimple **pRet) override {
		if (!pRet) return E_POINTER;
		*pRet = nullptr;
		if (kind == Kind::Doc && g_hwnd) {
			return UiaHostProviderFromHwnd(g_hwnd, pRet);
		}
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE Navigate(NavigateDirection dir, IRawElementProviderFragment **pRet) override {
		if (!pRet) return E_POINTER;
		*pRet = nullptr;
		Node *target = nullptr;
		if (dir == NavigateDirection_Parent) target = parent;
		else if (dir == NavigateDirection_FirstChild && nchildren > 0) target = children[0];
		else if (dir == NavigateDirection_LastChild && nchildren > 0) target = children[nchildren - 1];
		else if (dir == NavigateDirection_NextSibling && parent && sibling_idx + 1 < parent->nchildren)
			target = parent->children[sibling_idx + 1];
		else if (dir == NavigateDirection_PreviousSibling && parent && sibling_idx > 0)
			target = parent->children[sibling_idx - 1];
		if (target) {
			*pRet = static_cast<IRawElementProviderFragment *>(target);
			target->AddRef();
		}
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetRuntimeId(SAFEARRAY **pRet) override {
		if (!pRet) return E_POINTER;
		*pRet = nullptr;
		if (kind == Kind::Doc) return S_OK;
		SAFEARRAY *sa = SafeArrayCreateVector(VT_I4, 0, 2);
		LONG idx = 0; int v0 = UiaAppendRuntimeId; SafeArrayPutElement(sa, &idx, &v0);
		idx = 1; SafeArrayPutElement(sa, &idx, &id);
		*pRet = sa;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_BoundingRectangle(UiaRect *pRet) override {
		if (!pRet) return E_POINTER;
		pRet->left = 20; pRet->top = 20 + id * 30; pRet->width = 300; pRet->height = 24;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetEmbeddedFragmentRoots(SAFEARRAY **pRet) override {
		if (!pRet) return E_POINTER;
		*pRet = nullptr;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE SetFocus() override { return S_OK; }
	HRESULT STDMETHODCALLTYPE get_FragmentRoot(IRawElementProviderFragmentRoot **pRet) override {
		if (!pRet) return E_POINTER;
		Node *cur = this;
		while (cur->parent) cur = cur->parent;
		*pRet = static_cast<IRawElementProviderFragmentRoot *>(cur);
		cur->AddRef();
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE ElementProviderFromPoint(double, double, IRawElementProviderFragment **pRet) override {
		if (!pRet) return E_POINTER;
		*pRet = static_cast<IRawElementProviderFragment *>(this);
		AddRef();
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetFocus(IRawElementProviderFragment **pRet) override {
		if (!pRet) return E_POINTER;
		*pRet = static_cast<IRawElementProviderFragment *>(this);
		AddRef();
		return S_OK;
	}
};

static Node *g_root = nullptr;

static LRESULT CALLBACK wnd_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
	if (msg == WM_GETOBJECT && (DWORD)lp == (DWORD)UiaRootObjectId && g_root) {
		return UiaReturnRawElementProvider(hwnd, wp, lp, static_cast<IRawElementProviderSimple *>(g_root));
	}
	if (msg == WM_CLOSE) {
		DestroyWindow(hwnd);
		return 0;
	}
	if (msg == WM_DESTROY) {
		PostQuitMessage(0);
		return 0;
	}
	return DefWindowProcW(hwnd, msg, wp, lp);
}

int WINAPI wWinMain(HINSTANCE hInst, HINSTANCE, LPWSTR, int show) {
	CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
	g_root = new Node(1, Kind::Doc, L"Seamless Browse Document");
	g_root->add(new Node(2, Kind::H1, L"Welcome Heading", 1));
	g_root->add(new Node(3, Kind::H2, L"Details Section", 2));
	g_root->add(new Node(4, Kind::Link, L"Open Manual"));

	WNDCLASSW wc = {0};
	wc.lpfnWndProc = wnd_proc;
	wc.hInstance = hInst;
	wc.lpszClassName = L"LindaSeamlessBrowseClass";
	wc.hbrBackground = (HBRUSH)(COLOR_WINDOW + 1);
	if (!RegisterClassW(&wc)) return 1;

	g_hwnd = CreateWindowExW(
		0, wc.lpszClassName, L"Seamless Browse Demo",
		WS_OVERLAPPEDWINDOW | WS_VISIBLE,
		120, 120, 420, 280, NULL, NULL, hInst, NULL
	);
	if (!g_hwnd) return 2;
	ShowWindow(g_hwnd, show ? show : SW_SHOW);
	UpdateWindow(g_hwnd);
	SetForegroundWindow(g_hwnd);
	SetFocus(g_hwnd);
	UiaRaiseAutomationEvent(static_cast<IRawElementProviderSimple *>(g_root), UIA_AutomationFocusChangedEventId);

	MSG msg;
	while (GetMessageW(&msg, NULL, 0, 0) > 0) {
		TranslateMessage(&msg);
		DispatchMessageW(&msg);
	}
	CoUninitialize();
	return 0;
}
"""

CTLR_PROBE_C = r"""
#define UNICODE
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <wchar.h>

typedef unsigned long(__stdcall *fn_testIfRunning_t)(void);
typedef unsigned long(__stdcall *fn_speakText_t)(const wchar_t *);
typedef unsigned long(__stdcall *fn_brailleMessage_t)(const wchar_t *);

int wmain(int argc, wchar_t **argv) {
	if (argc < 4) return 10;
	const wchar_t *dll_name = argv[1];
	const wchar_t *speak_text = argv[2];
	const wchar_t *braille_text = argv[3];
	const wchar_t *out_file = argc >= 5 ? argv[4] : NULL;

	HMODULE mod = NULL;
	fn_testIfRunning_t p_test = NULL;
	fn_speakText_t p_speak = NULL;
	fn_brailleMessage_t p_braille = NULL;

	for (int attempt = 0; attempt < 140; ++attempt) {
		mod = LoadLibraryW(dll_name);
		if (mod) {
			p_test = (fn_testIfRunning_t)(void *)GetProcAddress(mod, "nvdaController_testIfRunning");
			p_speak = (fn_speakText_t)(void *)GetProcAddress(mod, "nvdaController_speakText");
			p_braille = (fn_brailleMessage_t)(void *)GetProcAddress(mod, "nvdaController_brailleMessage");
			if (p_test && p_test() == 0) {
				break;
			}
			FreeLibrary(mod);
			mod = NULL;
		}
		Sleep(250);
	}
	if (!mod || !p_test || !p_speak || !p_braille) {
		if (out_file) {
			FILE *f = _wfopen(out_file, L"w");
			if (f) { fprintf(f, "LOAD_OR_OFFLINE_ERR err=%lu\n", (unsigned long)GetLastError()); fclose(f); }
		}
		return 11;
	}
	unsigned long rc_run = p_test();
	unsigned long rc_spk = p_speak(speak_text);
	unsigned long rc_brl = p_braille(braille_text);
	if (out_file) {
		FILE *f = _wfopen(out_file, L"w");
		if (f) {
			fprintf(f, "run=%lu speak=%lu braille=%lu\n", rc_run, rc_spk, rc_brl);
			fclose(f);
		}
	}
	FreeLibrary(mod);
	return (rc_run == 0 && rc_spk == 0 && rc_brl == 0) ? 0 : 12;
}
"""


SENTINEL_PROBE_C = r"""
#define UNICODE
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>

int wmain(int argc, wchar_t **argv) {
	const wchar_t *out_file = argc >= 2 ? argv[1] : NULL;
	HWND hwnd = FindWindowW(L"wxWindowClassNR", L"NVDA");
	BOOL sr = FALSE;
	BOOL sr_ok = SystemParametersInfoW(SPI_GETSCREENREADER, 0, &sr, 0);
	int found = (hwnd != NULL) ? 1 : 0;
	int sr_val = (sr_ok && sr) ? 1 : 0;
	if (out_file) {
		FILE *f = _wfopen(out_file, L"w");
		if (f) {
			fprintf(f, "hwnd=%d sr=%d\n", found, sr_val);
			fclose(f);
		}
	} else {
		printf("hwnd=%d sr=%d\n", found, sr_val);
	}
	return 0;
}
"""


@dataclass(frozen=True)
class SeamlessApps:
	win32_64: Path
	win32_32: Path
	browse_64: Path
	browse_32: Path
	ctlr_64: Path
	ctlr_32: Path
	sentinel_64: Path
	sentinel_32: Path
	bundled_64_dir: Path
	bundled_32_dir: Path


def _ensureSourceOnPath() -> None:
	src = str(harness.SOURCE)
	if src not in sys.path:
		sys.path.insert(0, src)
	from linuxPlatform import bootstrap

	bootstrap.install()


def _wineBinDir() -> Path:
	_ensureSourceOnPath()
	from linuxPlatform.wine import paths

	assets = paths.resolveWineAssets()
	if assets is not None:
		return assets.binDir
	raise AssertionError("Wine PE assets not built; run 'make -C wine all' or set LINDA_WINE_DIR")


def _compilePe(compiler: str, srcPath: Path, outPath: Path, flags: list[str]) -> None:
	res = subprocess.run(
		[compiler, str(srcPath), "-o", str(outPath), *flags],
		capture_output=True,
		text=True,
		timeout=60.0,
		check=False,
	)
	assert res.returncode == 0, f"compile failed for {outPath.name}:\n{res.stderr}"


@pytest.fixture(scope="module")
def seamlessApps(tmp_path_factory: pytest.TempPathFactory) -> SeamlessApps:
	buildRoot = tmp_path_factory.mktemp("seamless_apps")
	wineBin = _wineBinDir()
	wineRoot = wineBin.parent

	win32C = buildRoot / "win32_ui.c"
	win32C.write_text(WIN32_UI_C, encoding="utf-8")
	browseCpp = buildRoot / "browse_uia.cpp"
	browseCpp.write_text(BROWSE_UIA_MINIMAL_CPP, encoding="utf-8")
	ctlrC = buildRoot / "ctlr_probe.c"
	ctlrC.write_text(CTLR_PROBE_C, encoding="utf-8")
	sentinelC = buildRoot / "sentinel_probe.c"
	sentinelC.write_text(SENTINEL_PROBE_C, encoding="utf-8")

	mcfg64Lib = os.environ.get("LINDA_MINGW64_MCFGTHREAD_LIB", "")
	mcfg32Lib = os.environ.get("LINDA_MINGW32_MCFGTHREAD_LIB", "")
	mcfg64Inc = os.environ.get("LINDA_MINGW64_MCFGTHREAD_INC", "")
	mcfg32Inc = os.environ.get("LINDA_MINGW32_MCFGTHREAD_INC", "")
	ld64 = ["-static", "-static-libgcc", *([f"-L{mcfg64Lib}"] if mcfg64Lib else [])]
	ld32 = ["-static", "-static-libgcc", *([f"-L{mcfg32Lib}"] if mcfg32Lib else [])]
	cxx64 = [
		"-m64",
		"-std=c++17",
		"-municode",
		"-fno-exceptions",
		"-fno-rtti",
		*([f"-isystem{mcfg64Inc}"] if mcfg64Inc else []),
		"-static-libstdc++",
		*ld64,
		"-luser32",
		"-lole32",
		"-loleaut32",
		"-luiautomationcore",
		"-luuid",
	]
	cxx32 = [
		"-m32",
		"-std=c++17",
		"-municode",
		"-fno-exceptions",
		"-fno-rtti",
		*([f"-isystem{mcfg32Inc}"] if mcfg32Inc else []),
		"-static-libstdc++",
		*ld32,
		"-luser32",
		"-lole32",
		"-loleaut32",
		"-luiautomationcore",
		"-luuid",
	]

	win32_64 = buildRoot / "win32_ui_64.exe"
	win32_32 = buildRoot / "win32_ui_32.exe"
	_compilePe(
		"x86_64-w64-mingw32-gcc", win32C, win32_64, ["-m64", "-municode", *ld64, "-luser32", "-lgdi32"]
	)
	_compilePe("i686-w64-mingw32-gcc", win32C, win32_32, ["-m32", "-municode", *ld32, "-luser32", "-lgdi32"])

	browse_64 = buildRoot / "browse_uia_64.exe"
	browse_32 = buildRoot / "browse_uia_32.exe"
	_compilePe("x86_64-w64-mingw32-g++", browseCpp, browse_64, cxx64)
	_compilePe("i686-w64-mingw32-g++", browseCpp, browse_32, cxx32)

	ctlr_64 = buildRoot / "ctlr_probe_64.exe"
	ctlr_32 = buildRoot / "ctlr_probe_32.exe"
	_compilePe("x86_64-w64-mingw32-gcc", ctlrC, ctlr_64, ["-m64", "-municode", *ld64])
	_compilePe("i686-w64-mingw32-gcc", ctlrC, ctlr_32, ["-m32", "-municode", *ld32])

	sentinel_64 = buildRoot / "sentinel_probe_64.exe"
	sentinel_32 = buildRoot / "sentinel_probe_32.exe"
	_compilePe("x86_64-w64-mingw32-gcc", sentinelC, sentinel_64, ["-m64", "-municode", *ld64, "-luser32"])
	_compilePe("i686-w64-mingw32-gcc", sentinelC, sentinel_32, ["-m32", "-municode", *ld32, "-luser32"])

	# Simulate apps shipping their own controller DLL without modifying the Wine prefix.
	bundled64Dir = buildRoot / "bundled64"
	bundled32Dir = buildRoot / "bundled32"
	bundled64Dir.mkdir()
	bundled32Dir.mkdir()
	shutil.copy2(ctlr_64, bundled64Dir / ctlr_64.name)
	shutil.copy2(wineBin / "nvdaControllerClient64.dll", bundled64Dir / "nvdaControllerClient64.dll")
	shutil.copy2(ctlr_32, bundled32Dir / ctlr_32.name)
	shutil.copy2(wineBin / "nvdaControllerClient32.dll", bundled32Dir / "nvdaControllerClient32.dll")
	assert (wineRoot / "bin64" / "nvdaControllerClient.dll").is_file()
	assert (wineRoot / "bin32" / "nvdaControllerClient.dll").is_file()

	return SeamlessApps(
		win32_64=win32_64,
		win32_32=win32_32,
		browse_64=browse_64,
		browse_32=browse_32,
		ctlr_64=ctlr_64,
		ctlr_32=ctlr_32,
		sentinel_64=sentinel_64,
		sentinel_32=sentinel_32,
		bundled_64_dir=bundled64Dir,
		bundled_32_dir=bundled32Dir,
	)


@contextlib.contextmanager
def _desktopSession(directory: Path) -> Iterator[DesktopSession]:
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


def _prepareHooksDir(hooks: Path) -> Path:
	(hooks / "globalPlugins").mkdir(parents=True, exist_ok=True)
	(hooks / "globalPlugins" / "inspect.py").write_text(INSPECT_PLUGIN, encoding="utf-8")
	shutil.copytree(harness.HERE / "synthDrivers", hooks / "synthDrivers", dirs_exist_ok=True)
	return hooks


def _wineWindowTitles() -> list[str]:
	if desktopSession.compositor() == "sway":
		try:
			res = subprocess.run(
				["swaymsg", "-t", "get_tree"],
				capture_output=True,
				text=True,
				timeout=5.0,
				check=False,
			)
			tree = json.loads(res.stdout)
			return [str(w.get("name", "")) for w in desktopSession._swayWindows(tree) if w.get("name")]
		except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
			return []
	res = subprocess.run(["wmctrl", "-l"], capture_output=True, text=True, timeout=5.0, check=False)
	titles: list[str] = []
	for line in res.stdout.splitlines():
		parts = line.split(None, 3)
		if len(parts) == 4:
			titles.append(parts[3])
	return titles


def _activateWineWindow(title: str, timeout: float = 20.0) -> None:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		titles = _wineWindowTitles()
		if title in titles:
			if desktopSession.compositor() == "sway":
				desktopSession._swayFocus(title)
			else:
				subprocess.run(["wmctrl", "-F", "-a", title], check=False, capture_output=True)
			return
		time.sleep(0.15)
	raise AssertionError(
		f"Wine window {title!r} did not appear within {timeout}s; seen={_wineWindowTitles()}"
	)


def _waitForSpoken(desktop: DesktopSession, substring: str, *, since: int, timeout: float = 20.0) -> None:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		spoken = desktop.spokenSince(since)
		if any(substring in line for line in spoken):
			return
		time.sleep(0.1)
	raise AssertionError(
		f"NVDA did not speak {substring!r} within {timeout}s; spoke: {desktop.spokenSince(since)}"
	)


def _waitForBraille(path: Path, substring: str, *, timeout: float = 15.0) -> None:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if path.is_file():
			lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
			for line in lines:
				if substring in line:
					return
		time.sleep(0.1)
	raise AssertionError(f"Braille output {substring!r} not recorded in {path} within {timeout}s")


def _waitForBridgeSession(
	statusPath: Path,
	*,
	minCount: int = 1,
	timeout: float = 25.0,
	exeName: str | None = None,
) -> list[dict]:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if statusPath.is_file():
			try:
				data = json.loads(statusPath.read_text(encoding="utf-8"))
				sessions = data.get("sessions", [])
				matched = (
					[s for s in sessions if s.get("exeName", "").lower() == exeName.lower()]
					if exeName is not None
					else sessions
				)
				if len(matched) >= minCount:
					return sessions
			except (OSError, json.JSONDecodeError):
				pass
		time.sleep(0.1)
	raise AssertionError(f"Timed out waiting for >= {minCount} Wine bridge session(s) in {statusPath}")


def _killWineserver(prefix: Path, env: dict[str, str] | None = None) -> None:
	merged = {**os.environ, **WINE_ENV_DEFAULTS, **(env or {}), "WINEPREFIX": str(prefix)}
	try:
		subprocess.run(
			["wineserver", "-k"],
			env=merged,
			stdin=subprocess.DEVNULL,
			stdout=subprocess.DEVNULL,
			stderr=subprocess.DEVNULL,
			timeout=10.0,
			check=False,
		)
	except (OSError, subprocess.SubprocessError):
		pass


def _stopProc(proc: subprocess.Popen | None) -> None:
	if proc is None:
		return
	if proc.poll() is None:
		proc.terminate()
		try:
			proc.wait(timeout=3.0)
		except subprocess.TimeoutExpired:
			proc.kill()
			proc.wait(timeout=3.0)


def _runCli(
	args: list[str], *, env: dict[str, str] | None = None, timeout: float = 90.0
) -> subprocess.CompletedProcess[str]:
	runEnv = {**os.environ, **(env or {})}
	return subprocess.run(
		[sys.executable, "-I", "-B", str(harness.LAUNCHER), *args],
		env=runEnv,
		stdin=subprocess.DEVNULL,
		capture_output=True,
		text=True,
		timeout=timeout,
		check=False,
	)


# ---------------------------------------------------------------------------
# Unit Tests: paths.py & discovery gate
# ---------------------------------------------------------------------------
def test_resolveWineAssetsPrecedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	_ensureSourceOnPath()
	from linuxPlatform.wine import paths

	realBin = _wineBinDir()
	realRoot = realBin.parent

	# Provide a distinct PE asset tree for the explicit Wine configuration.
	fakeLibDir = tmp_path / "dest" / "usr" / "lib" / "linda"
	fakeWine = fakeLibDir / "wine"
	shutil.copytree(realRoot, fakeWine)
	fakeVbuf = fakeLibDir / "libnvdaVbuf.so"
	fakeVbuf.write_bytes(b"\x7fELF")

	# 1. Explicit "" disables asset resolution
	monkeypatch.setenv("LINDA_WINE_DIR", "")
	monkeypatch.delenv("LINDA_WINE_BIN_DIR", raising=False)
	monkeypatch.delenv("LINDA_WINE_BRIDGE_DIR", raising=False)
	assert paths.resolveWineAssets() is None

	monkeypatch.delenv("LINDA_WINE_DIR", raising=False)
	monkeypatch.setenv("LINDA_WINE_BIN_DIR", "")
	assert paths.resolveWineAssets() is None

	# 2. LINDA_WINE_BIN_DIR pointing directly to bin/ resolves sibling bin64/bin32
	monkeypatch.setenv("LINDA_WINE_BIN_DIR", str(fakeWine / "bin"))
	resolved = paths.resolveWineAssets()
	assert resolved is not None
	assert resolved.rootDir == fakeWine
	assert resolved.binDir == fakeWine / "bin"
	assert resolved.unsuffixedControllerDll64 == fakeWine / "bin64" / "nvdaControllerClient.dll"
	assert resolved.unsuffixedControllerDll32 == fakeWine / "bin32" / "nvdaControllerClient.dll"

	# 3. The Wine root is independent of the location of the private libraries.
	monkeypatch.delenv("LINDA_WINE_BIN_DIR", raising=False)
	monkeypatch.delenv("LINDA_WINE_DIR", raising=False)
	monkeypatch.setenv("LINDA_VBUF_LIB", str(fakeVbuf))
	assert paths.resolveWineAssets() is None
	monkeypatch.setenv("LINDA_WINE_DIR", str(fakeWine))
	resolved = paths.resolveWineAssets()
	assert resolved is not None
	assert resolved.rootDir == fakeWine


def test_discoveryActivationGate(monkeypatch: pytest.MonkeyPatch) -> None:
	_ensureSourceOnPath()
	from linuxPlatform.wine import discovery

	for var in (
		"LINDA_WINE_BRIDGE",
		"LINDA_WINE_DISABLE_DISCOVERY",
		"LINDA_WINE_BRIDGE_INFO",
		"LINDA_WINE_FORCE_DISCOVERY",
	):
		monkeypatch.delenv(var, raising=False)
	assert discovery.shouldEnableDiscovery() is True

	monkeypatch.setenv("LINDA_WINE_BRIDGE", "off")
	assert discovery.shouldEnableDiscovery() is False
	monkeypatch.delenv("LINDA_WINE_BRIDGE", raising=False)

	monkeypatch.setenv("LINDA_WINE_DISABLE_DISCOVERY", "1")
	assert discovery.shouldEnableDiscovery() is False
	monkeypatch.delenv("LINDA_WINE_DISABLE_DISCOVERY", raising=False)

	monkeypatch.setenv("LINDA_WINE_BRIDGE_INFO", "/tmp/test-bridge.json")
	assert discovery.shouldEnableDiscovery() is False

	monkeypatch.setenv("LINDA_WINE_FORCE_DISCOVERY", "1")
	assert discovery.shouldEnableDiscovery() is True


def test_onlyUnbridgedWineSetupGetsTheX11Fallback(tmp_path: Path) -> None:
	done = harness.runChild(
		tmp_path,
		r"""
		from unittest.mock import patch, mock_open
		from linuxPlatform.wine import arbitrator

		def identify(program, *args):
			command = b"\0".join([b"C:\\windows\\system32\\" + program.encode(), *args]) + b"\0\0"
			with patch.object(arbitrator, "open", mock_open(read_data=command), create=True):
				return arbitrator.unbridgedSetupDialog(42, (program,))

		with (
			patch.object(arbitrator, "_procExeBasename", return_value="wine-preloader") as loader,
			patch.object(arbitrator.manager, "getWineProcessInfo", return_value=None) as bridge,
		):
			assert identify("wineboot.exe", b"--init") == "wineboot"
			assert identify("control.exe", b"appwiz.cpl", b"install_gecko") == "gecko"
			assert identify("control.exe", b"appwiz.cpl") is None
			assert identify("game.exe", b"appwiz.cpl", b"install_mono") is None
			loader.return_value = "native"
			assert identify("control.exe", b"appwiz.cpl", b"install_mono") is None
			loader.return_value = "wine"
			bridge.return_value = object()
			assert identify("control.exe", b"appwiz.cpl", b"install_mono") is None
		result = True
		""",
		prepare="config",
	)
	done.assertClean()
	assert done.value


# ---------------------------------------------------------------------------
# Live Seamless Tests: Fresh Prefix Zero-Wiring (x64 & x86, Marco & Sway)
# ---------------------------------------------------------------------------
@pytest.mark.rigSession("x11")
def test_wineMonoPromptBeforeBridgeStarts(tmp_path: Path, desktop: DesktopSession) -> None:
	"""Wine waits for this prompt to close before starting the bridge in a fresh prefix."""
	prefix = tmp_path / "new"
	env = {**os.environ, "WINEPREFIX": str(prefix), "WINEDLLOVERRIDES": "mshtml=", "WINEDEBUG": "-all"}
	nvda = desktop.startNVDA(SESSION_CONFIG)
	nvda.waitForLog("NVDA initialized", 60)
	mark = desktop.mark()
	proc = subprocess.Popen(["wine", "wineboot", "--init"], env=env)
	try:
		deadline = time.monotonic() + 30
		while "Wine Mono Installer" not in _wineWindowTitles():
			if proc.poll() == 0:
				pytest.skip("This Wine installation initializes without prompting for Mono")
			assert proc.poll() is None and time.monotonic() < deadline, _wineWindowTitles()
			time.sleep(0.1)
		_waitForSpoken(desktop, "Wine Mono Installer dialog", since=mark, timeout=6)
		_waitForSpoken(
			desktop, "Install is the default button. Press Escape to cancel", since=mark, timeout=3
		)
		desktop.press("Escape")
		assert proc.wait(timeout=30) == 0
	finally:
		_killWineserver(prefix, env)
		_stopProc(proc)
	desktop.close()
	nvda.assertClean()


@pytest.mark.parametrize("arch", ["x64", "x86"])
def test_freshPrefixZeroWiringAccessibilityAndBrowse(
	arch: str,
	tmp_path: Path,
	seamlessApps: SeamlessApps,
) -> None:
	"""Fresh empty WINEPREFIX activates UIA/Win32 accessibility + Browse Mode with zero setup."""
	webSession.requireBrowseLibraries()
	d = tmp_path / f"zero-a11y-{arch}"
	d.mkdir()
	prefix = tmp_path / f"fresh-pfx-{arch}"
	statusPath = d / "status.json"
	hooks = _prepareHooksDir(d / "hooks")

	win32Exe = seamlessApps.win32_64 if arch == "x64" else seamlessApps.win32_32
	browseExe = seamlessApps.browse_64 if arch == "x64" else seamlessApps.browse_32

	wineEnv = {**os.environ, **WINE_ENV_DEFAULTS, "WINEPREFIX": str(prefix)}
	with _desktopSession(d) as desktop:
		nvda = desktop.startNVDA(
			SESSION_CONFIG,
			env={
				**TIMED_SPEECH,
				"LINDA_TEST_HOOKS_DIR": str(hooks),
				"LINDA_SEAMLESS_STATUS": str(statusPath),
			},
		)
		uiProc: subprocess.Popen | None = None
		browseProc: subprocess.Popen | None = None
		try:
			# Order 1: Linda started first, then Win32 app launched in brand-new empty prefix
			mark = desktop.mark()
			uiProc = subprocess.Popen(
				["wine", str(win32Exe)],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
			)
			_waitForBridgeSession(statusPath, minCount=1, timeout=30.0)
			_activateWineWindow("Seamless Win32 Demo")
			_waitForSpoken(desktop, "Apply Action", since=mark, timeout=15.0)

			markTab = desktop.mark()
			desktop.press("Tab")
			_waitForSpoken(desktop, "Enable Option", since=markTab, timeout=10.0)
			_stopProc(uiProc)
			uiProc = None

			# Launch Browse Mode UIA document in the same prefix
			markBrowse = desktop.mark()
			browseProc = subprocess.Popen(
				["wine", str(browseExe)],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
			)
			_activateWineWindow("Seamless Browse Demo")
			_waitForSpoken(desktop, "Seamless Browse Document", since=markBrowse, timeout=15.0)

			markHome = desktop.mark()
			desktop.press("Control_L+Home")
			_waitForSpoken(desktop, "Welcome Heading", since=markHome, timeout=10.0)
			markH = desktop.mark()
			desktop.press("h")
			_waitForSpoken(desktop, "Details Section", since=markH, timeout=10.0)
			markK = desktop.mark()
			desktop.press("k")
			_waitForSpoken(desktop, "Open Manual", since=markK, timeout=10.0)
			_stopProc(browseProc)
			browseProc = None
		finally:
			_stopProc(uiProc)
			_stopProc(browseProc)
			_killWineserver(prefix)
			desktop.close()
			nvda.assertClean()


@pytest.mark.parametrize("proton", [False, True])
def test_freshPrefixAppFirstThenLindaAttaches(
	tmp_path: Path, seamlessApps: SeamlessApps, proton: bool
) -> None:
	"""Starting Linda while a 32-bit Wine app is already running discovers and bridges it."""
	d = tmp_path / "app-first"
	d.mkdir()
	prefix = tmp_path / "app-first-pfx"
	if proton:
		prefix = tmp_path / "compatdata" / "629730" / "pfx"
		prefix.parent.mkdir(parents=True)
	statusPath = d / "status.json"
	hooks = _prepareHooksDir(d / "hooks")

	wineEnv = {**os.environ, **WINE_ENV_DEFAULTS, "WINEPREFIX": str(prefix)}
	with _desktopSession(d) as desktop:
		nvda = None
		uiProc = subprocess.Popen(
			["wine", str(seamlessApps.win32_32)],
			env=wineEnv,
			stdin=subprocess.DEVNULL,
			stdout=subprocess.DEVNULL,
			stderr=subprocess.DEVNULL,
		)
		try:
			_activateWineWindow("Seamless Win32 Demo")
			nvda = desktop.startNVDA(
				SESSION_CONFIG,
				env={
					"LINDA_TEST_HOOKS_DIR": str(hooks),
					"LINDA_SEAMLESS_STATUS": str(statusPath),
				},
			)
			_waitForBridgeSession(statusPath, minCount=1, timeout=30.0)
			_activateWineWindow("Seamless Win32 Demo")
			mark = desktop.mark()
			desktop.press("Tab")
			_waitForSpoken(desktop, "Enable Option", since=mark, timeout=12.0)
			if proton:
				# Keep Linda running while the last client exits, as Steam does between launches.
				_stopProc(uiProc)
				subprocess.run(["wineserver", "-w"], env=wineEnv, timeout=20, check=True)
		finally:
			_stopProc(uiProc)
			_killWineserver(prefix)
			desktop.close()
			if nvda is not None:
				nvda.assertClean()


def test_freshPrefixZeroWiringControllerClient(
	tmp_path: Path,
	seamlessApps: SeamlessApps,
) -> None:
	"""Both an app-bundled and an unbundled 64-bit controller app work in a fresh prefix.

	The 32-bit DLLs are held by test_setupWineIdempotencyAndServiceAutoStart and by
	test_wine_controller's live shim test."""
	arch = "x64"
	d = tmp_path / f"zero-ctlr-{arch}"
	d.mkdir()
	prefix = tmp_path / f"ctlr-pfx-{arch}"
	brailleFile = d / "braille.jsonl"
	hooks = _prepareHooksDir(d / "hooks")

	bundledExe = seamlessApps.bundled_64_dir / seamlessApps.ctlr_64.name
	unbundledExe = seamlessApps.ctlr_64
	dllName = "nvdaControllerClient64.dll"
	archWord = "sixtyfour"

	wineEnv = {**os.environ, **WINE_ENV_DEFAULTS, "WINEPREFIX": str(prefix)}
	with _desktopSession(d) as desktop:
		nvda = desktop.startNVDA(
			SESSION_CONFIG,
			env={
				"LINDA_TEST_HOOKS_DIR": str(hooks),
				"LINDA_BRAILLE_FILE": str(brailleFile),
			},
		)
		try:
			# 1. App-bundled DLL
			outBundled = d / f"out-bundled-{arch}.txt"
			mark1 = desktop.mark()
			res1 = subprocess.run(
				[
					"wine",
					str(bundledExe),
					dllName,
					f"Bundled {archWord} speak",
					f"Bundled {archWord} braille",
					str(outBundled),
				],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
				timeout=60.0,
				check=False,
			)
			assert res1.returncode == 0, (
				outBundled.read_text() if outBundled.is_file() else f"rc={res1.returncode}"
			)
			_waitForSpoken(desktop, f"Bundled {archWord} speak", since=mark1, timeout=15.0)
			_waitForBraille(brailleFile, f"Bundled {archWord} braille", timeout=15.0)

			# 2. Unbundled app relying on discovery-staged system32/syswow64 DLL
			outUnbundled = d / f"out-unbundled-{arch}.txt"
			mark2 = desktop.mark()
			res2 = subprocess.run(
				[
					"wine",
					str(unbundledExe),
					dllName,
					f"Staged {archWord} speak",
					f"Staged {archWord} braille",
					str(outUnbundled),
				],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
				timeout=60.0,
				check=False,
			)
			assert res2.returncode == 0, (
				outUnbundled.read_text() if outUnbundled.is_file() else f"rc={res2.returncode}"
			)
			_waitForSpoken(desktop, f"Staged {archWord} speak", since=mark2, timeout=15.0)
			_waitForBraille(brailleFile, f"Staged {archWord} braille", timeout=15.0)
		finally:
			_killWineserver(prefix)
			desktop.close()
			nvda.assertClean()


# ---------------------------------------------------------------------------
# --setup-wine Idempotency & SERVICE_AUTO_START (with Discovery Disabled)
# ---------------------------------------------------------------------------
def test_setupWineIdempotencyAndServiceAutoStart(
	tmp_path: Path,
	seamlessApps: SeamlessApps,
) -> None:
	"""--setup-wine works headless beside a running Linda and is idempotent, and SERVICE_AUTO_START
	activates bridge + shims with discovery OFF."""
	prefix = tmp_path / "setup-pfx"
	d = tmp_path / "setup-run"
	d.mkdir()
	brailleFile = d / "braille.jsonl"
	statusPath = d / "status.json"
	hooks = _prepareHooksDir(d / "hooks")
	sys32 = prefix / "drive_c" / "windows" / "system32"
	syswow64 = prefix / "drive_c" / "windows" / "syswow64"
	thirdParty = sys32 / "custom_third_party.dll"

	wineEnv = {**os.environ, **WINE_ENV_DEFAULTS, "WINEPREFIX": str(prefix)}
	with _desktopSession(d) as desktop:
		nvda = desktop.startNVDA(
			SESSION_CONFIG,
			env={
				"LINDA_WINE_DISABLE_DISCOVERY": "1",
				"LINDA_TEST_HOOKS_DIR": str(hooks),
				"LINDA_BRAILLE_FILE": str(brailleFile),
				"LINDA_SEAMLESS_STATUS": str(statusPath),
			},
		)
		uiProc: subprocess.Popen | None = None
		try:
			# 1. Positional --setup-wine, headless (DISPLAY and WAYLAND_DISPLAY unset), while Linda runs
			headlessEnv = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
			headlessEnv.update(WINE_ENV_DEFAULTS)
			r1 = subprocess.run(
				[sys.executable, "-I", "-B", str(harness.LAUNCHER), "--setup-wine", str(prefix), "--json"],
				env=headlessEnv,
				stdin=subprocess.DEVNULL,
				capture_output=True,
				text=True,
				timeout=90.0,
				check=False,
			)
			assert r1.returncode == 0, f"headless --setup-wine failed:\n{r1.stdout}\n{r1.stderr}"
			p1 = json.loads(r1.stdout)
			assert p1["ok"] is True
			assert p1["servicesUpdated"] is True
			assert nvda.process.poll() is None, "Running Linda instance was unexpectedly terminated"
			assert (prefix / "drive_c" / "Program Files" / "Linda" / "linda_wine_bridge64.exe").is_file()

			# 2. Idempotent second run via --wine-prefix
			t0 = time.monotonic()
			r2 = _runCli(["--setup-wine", "--wine-prefix", str(prefix), "--json"], env=WINE_ENV_DEFAULTS)
			elapsed = time.monotonic() - t0
			assert r2.returncode == 0, r2.stderr
			p2 = json.loads(r2.stdout)
			assert p2["ok"] is True
			assert p2["servicesUpdated"] is False
			assert p2["changedFiles"] == []
			assert elapsed < 5.0

			# Verify both specific and generic shims in system32 and syswow64
			assert (sys32 / "nvdaControllerClient64.dll").is_file()
			assert (sys32 / "nvdaControllerClient.dll").is_file()
			assert (syswow64 / "nvdaControllerClient32.dll").is_file()
			assert (syswow64 / "nvdaControllerClient.dll").is_file()

			# Plant an unrelated third-party DLL and ensure --unsetup-wine does NOT delete it
			thirdParty.write_bytes(b"THIRD_PARTY")

			_killWineserver(prefix)

			# Wait until Linda's Wine bridge server is listening before starting the app
			# (discovery is disabled in this test, so SERVICE_AUTO_START connects on launch).
			_waitForBridgeSession(statusPath, minCount=0, timeout=15.0)
			# Test generic nvdaControllerClient.dll for BOTH x64 and x86 apps via SERVICE_AUTO_START
			for exe, label in (
				(seamlessApps.ctlr_64, "Generic sixtyfour"),
				(seamlessApps.ctlr_32, "Generic thirtytwo"),
			):
				out = d / f"out-{label.replace(' ', '_')}.txt"
				mark = desktop.mark()
				res = subprocess.run(
					[
						"wine",
						str(exe),
						"nvdaControllerClient.dll",
						f"{label} speak",
						f"{label} braille",
						str(out),
					],
					env=wineEnv,
					stdin=subprocess.DEVNULL,
					stdout=subprocess.DEVNULL,
					stderr=subprocess.DEVNULL,
					timeout=60.0,
					check=False,
				)
				assert res.returncode == 0, out.read_text() if out.is_file() else f"rc={res.returncode}"
				_waitForSpoken(desktop, f"{label} speak", since=mark, timeout=15.0)
				_waitForBraille(brailleFile, f"{label} braille", timeout=15.0)

			# Also confirm UI accessibility bridge started via SERVICE_AUTO_START
			uiProc = subprocess.Popen(
				["wine", str(seamlessApps.win32_64)],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
			)
			_waitForBridgeSession(statusPath, minCount=1, timeout=30.0)
			_activateWineWindow("Seamless Win32 Demo")
			markTab = desktop.mark()
			desktop.press("Tab")
			_waitForSpoken(desktop, "Enable Option", since=markTab, timeout=12.0)
			_stopProc(uiProc)
			uiProc = None
		finally:
			_stopProc(uiProc)
			_killWineserver(prefix)
			desktop.close()
			nvda.assertClean()

	# Verify --unsetup-wine cleanly removes Linda files while preserving third-party DLL
	rUn = _runCli(["--unsetup-wine", str(prefix), "--json"], env=WINE_ENV_DEFAULTS)
	assert rUn.returncode == 0, rUn.stderr
	assert not (prefix / "drive_c" / "Program Files" / "Linda").exists()
	assert not (sys32 / "nvdaControllerClient64.dll").exists()
	assert not (syswow64 / "nvdaControllerClient32.dll").exists()
	assert thirdParty.read_bytes() == b"THIRD_PARTY"
	_killWineserver(prefix)


# ---------------------------------------------------------------------------
# Custom WINELOADER & pressure-vessel Container Simulation
# ---------------------------------------------------------------------------
def test_winePrefixSetupFromToolsMenu(tmp_path: Path, desktop: DesktopSession) -> None:
	"""Set up and remove services from the keyboard, using real Wine in the rig."""
	from ownGuiSession import AT_START, startAtFixture

	prefix = tmp_path / "Example"
	env = {**WINE_ENV_DEFAULTS, "WINEPREFIX": str(prefix), "LINDA_WINE_DISABLE_DISCOVERY": "1"}
	for command in (["wine", "wineboot", "--init"], ["wineserver", "-w"]):
		subprocess.run(command, env={**os.environ, **env}, timeout=60, check=True, capture_output=True)
	nvda = startAtFixture(desktop, env=env)
	desktopSession.step(desktop, "Insert+n", "Preferences sub Menu P 1 of 9")
	desktopSession.step(desktop, "t", "View log L 1 of 7")
	desktopSession.step(
		desktop,
		"w",
		"Wine prefix setup dialog…",
		"Prefixes: list",
		"Example, Wine, win 64, Not configured 1 of 1",
	)
	marker = prefix / "drive_c/Program Files/Linda/.linda-setup.json"
	# Bulk setup must default to no.
	mark = desktop.mark()
	desktop.press("Alt+a")
	_waitForSpoken(desktop, "Set up Linda", since=mark, timeout=5)
	desktop.press("Return")
	time.sleep(0.3)
	assert not marker.exists()
	desktop.press("Alt+d")
	mark = desktop.mark()
	desktop.press("Alt+s")
	_waitForSpoken(desktop, "Set up Linda", since=mark, timeout=5)
	desktop.press("Alt+y")
	_waitForSpoken(desktop, "Wine prefix changes complete", since=mark, timeout=60)
	assert json.loads(marker.read_text())["servicesRegistered"]
	assert json.loads(marker.read_text())["installShims"] is False
	assert not (prefix / "drive_c/windows/system32/nvdaControllerClient.dll").exists()
	assert "LindaWineBridge" in (prefix / "system.reg").read_text()
	mark = desktop.mark()
	desktop.press("Alt+r")
	_waitForSpoken(desktop, "Remove Linda", since=mark, timeout=5)
	desktop.press("Alt+y")
	_waitForSpoken(desktop, "Wine prefix changes complete", since=mark, timeout=60)
	assert not marker.exists()
	assert "LindaWineBridge" not in (prefix / "system.reg").read_text()
	desktopSession.step(desktop, "Escape", *AT_START)
	desktop.close()
	nvda.assertClean()


def test_scanInitializedPrefixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	_ensureSourceOnPath()
	from linuxPlatform.wine import prefixes, setup

	home = tmp_path / "home"
	monkeypatch.setenv("HOME", str(home))
	for key in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "STEAM_COMPAT_DATA_PATH", "STEAM_COMPAT_TOOL_PATHS"):
		monkeypatch.delenv(key, raising=False)
	monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
	monkeypatch.setenv("PATH", "")
	monkeypatch.delenv("WINELOADER", raising=False)

	def create(path: Path) -> Path:
		(path / "drive_c").mkdir(parents=True)
		(path / "system.reg").write_text("#arch=win32\n")
		return path

	root, native = setup.bottlesRoots()
	bottle = create(root / "bottles/my-bottle")
	(bottle / "bottle.yml").write_text("Name: 'A bottle'\nRunner: soda\n  Name: Ignore\n")
	runner = root / "runners/soda/bin/wine"
	runner.parent.mkdir(parents=True)
	runner.touch(mode=0o755)
	create(native / "bottles/native")
	# Alias the same bottle via the environment and explicit selection.
	alias = home / "alias"
	alias.symlink_to(bottle, target_is_directory=True)
	monkeypatch.setenv("WINEPREFIX", str(alias))
	steam = home / ".local/share/Steam/steamapps"
	steam.mkdir(parents=True)
	library = tmp_path / "Extra library"
	(steam / "libraryfolders.vdf").write_text(f'"path" "{library}"\n')
	game = create(library / "steamapps/compatdata/1234/pfx")
	(library / "steamapps/appmanifest_1234.acf").write_text('"name" "An Example"\n')
	lutris = home / ".local/share/lutris/games"
	lutris.mkdir(parents=True)
	(lutris / "game.yml").write_text(f"game:\n  prefix: {create(home / 'lutris')}\n")
	heroic = home / ".config/heroic/GamesConfig"
	heroic.mkdir(parents=True)
	(heroic / "game.json").write_text(json.dumps({"game": {"winePrefix": str(create(home / "heroic"))}}))
	(heroic / "broken.json").write_text("{")
	setup.registerKnownPrefix(create(home / "registered"))
	create(home / ".wine")
	custom = create(tmp_path / "Custom")
	empty = home / "Games/Heroic/Prefixes/partial"
	(empty / "drive_c").mkdir(parents=True)
	entries = {e.name: e for e in prefixes.scanPrefixes([alias, custom])}
	assert set(entries) == {
		"A bottle",
		"native",
		"An Example",
		"game",
		"heroic",
		"registered",
		".wine",
		"Custom",
	}
	assert entries["A bottle"].source == "Bottles (com.usebottles.bottles)"
	assert entries["A bottle"].loader == runner
	assert entries["An Example"].path == game
	assert entries["game"].source == "Lutris"
	assert entries["heroic"].source == "Heroic"
	assert all(e.arch == "win32" and not e.configured for e in entries.values())
	(bottle / "bottle.yml").write_text("Runner: ../outside\n")
	with pytest.raises(FileNotFoundError):
		setup.resolveRunner(bottle)


def test_bottlesFlatpakSetupWithSandboxOnlyRunner(tmp_path: Path) -> None:
	"""Run real Wine behind a stand-in Flatpak launcher. Neither runner works on the host."""
	home = tmp_path / "home"
	data = home / ".var/app/com.usebottles.bottles/data/bottles"
	prefix = data / "bottles" / "Test bottle"
	binDir = data / "runners" / "Test runner" / "bin"
	binDir.mkdir(parents=True)
	prefix.mkdir(parents=True)
	bridge = tmp_path / "wine-bridge.json"
	bridge.write_text("{}")
	env = {
		**WINE_ENV_DEFAULTS,
		"HOME": str(home),
		"XDG_STATE_HOME": str(tmp_path / "state"),
		"LINDA_WINE_BRIDGE_INFO": str(bridge),
		"PATH": f"{tmp_path}:{os.environ['PATH']}",
	}
	for name in ("wine", "wineserver"):
		loader = binDir / name
		loader.write_text(
			"#!/bin/sh\n"
			'[ "$FLATPAK_ID" = com.usebottles.bottles ] || exit 99\n'
			"unset WINELOADER WINESERVER\n"
			f'exec {name} "$@"\n',
		)
		loader.chmod(0o755)
	flatpak = tmp_path / "flatpak"
	flatpak.write_text(
		r"""#!/usr/bin/env python3
import os
import sys
from pathlib import Path

args = sys.argv[1:]
assert args.pop(0) == "run"
command = None
for name in ("WINEPREFIX", "WINELOADER", "WINESERVER"):
	os.environ.pop(name, None)
while args[0].startswith("--"):
	option = args.pop(0)
	if option.startswith("--env="):
		key, value = option[6:].split("=", 1)
		os.environ[key] = value
	else:
		assert option.startswith("--command=")
		command = option[10:]
os.environ["FLATPAK_ID"] = args.pop(0)
if "regedit" in args:
	# The sandbox sees the prefix, but not the host's /tmp.
	reg = args[-1]
	assert reg.startswith("C:\\")
	assert (Path(os.environ["WINEPREFIX"]) / "drive_c" / reg[3:]).is_file()
os.execvp(command, [command, *args])
""",
	)
	flatpak.chmod(0o755)
	(prefix / "bottle.yml").write_text("Runner: 'Test runner'\n")
	options = ["--wine-prefix", str(prefix), "--json"]
	try:
		setup = _runCli(["--setup-wine", *options], env=env, timeout=180)
		assert setup.returncode == 0, (setup.stdout, setup.stderr)
		assert json.loads(setup.stdout)["servicesUpdated"]
		assert json.loads(setup.stdout)["wine"] == str(binDir / "wine")
		systemReg = prefix / "system.reg"
		assert "LindaWineBridge" in systemReg.read_text()
		assert (prefix / "drive_c/ProgramData/Linda/wine-bridge.json").read_bytes() == bridge.read_bytes()
		repeat = _runCli(["--setup-wine", *options], env=env)
		assert repeat.returncode == 0, (repeat.stdout, repeat.stderr)
		assert not json.loads(repeat.stdout)["servicesUpdated"]
		(prefix / "bottle.yml").write_text("Runner: missing\n")
		failed = _runCli(["--unsetup-wine", *options], env=env)
		assert failed.returncode != 0
		assert (prefix / "drive_c/Program Files/Linda/.linda-setup.json").is_file()
		remove = _runCli(["--unsetup-wine", *options, "--wine-loader", str(binDir / "wine")], env=env)
		assert remove.returncode == 0, (remove.stdout, remove.stderr)
		assert json.loads(remove.stdout)["removedServices"]
		assert "LindaWineBridge" not in systemReg.read_text()
		assert not list((prefix / "drive_c").glob("linda-wine-*.reg"))
	finally:
		_killWineserver(prefix, env)


def test_customRunnerAndPressureVesselContainerSimulation(
	tmp_path: Path,
	seamlessApps: SeamlessApps,
) -> None:
	"""Simulate Steam pressure-vessel container isolation via --wine-exec and ProgramData fallback."""
	d = tmp_path / "pv"
	d.mkdir()
	prefix = tmp_path / "pv-pfx"
	containerRuntimeDir = tmp_path / "container-xdg-runtime"
	containerRuntimeDir.mkdir(mode=0o700)
	# Note: containerRuntimeDir intentionally has NO linda/wine-bridge.json!
	# On Wayland, expose the compositor socket inside the simulated container runtime dir
	# (as pressure-vessel does for GUI windows) while keeping linda/wine-bridge.json absent.
	hostXdg = os.environ.get("XDG_RUNTIME_DIR", "")
	waylandDisplay = os.environ.get("WAYLAND_DISPLAY", "")
	if hostXdg and waylandDisplay and not os.path.isabs(waylandDisplay):
		hostWaylandSock = Path(hostXdg) / waylandDisplay
		if hostWaylandSock.exists():
			(containerRuntimeDir / waylandDisplay).symlink_to(hostWaylandSock)

	loaderLog = d / "custom-loader.log"
	realWine = shutil.which("wine")
	assert realWine is not None
	customLoader = d / "custom-proton-wine"
	customLoader.write_text(
		f'#!/usr/bin/env bash\necho "INVOKED:$*" >> {json.dumps(str(loaderLog))}\nexec {json.dumps(realWine)} "$@"\n',
		encoding="utf-8",
	)
	customLoader.chmod(0o755)

	brailleFile = d / "braille.jsonl"
	statusPath = d / "status.json"
	hooks = _prepareHooksDir(d / "hooks")

	# Use isolated XDG_STATE_HOME so wine-prefixes.json stays inside tmp_path
	stateHome = tmp_path / "xdg-state"
	stateHome.mkdir()

	# Setup prefix with custom --wine-loader
	rSetup = _runCli(
		["--setup-wine", "--wine-prefix", str(prefix), "--wine-loader", str(customLoader)],
		env={**WINE_ENV_DEFAULTS, "XDG_STATE_HOME": str(stateHome)},
	)
	assert rSetup.returncode == 0, rSetup.stderr
	assert loaderLog.is_file() and "INVOKED:" in loaderLog.read_text(encoding="utf-8")
	_killWineserver(prefix)

	with _desktopSession(d) as desktop:
		nvda = desktop.startNVDA(
			SESSION_CONFIG,
			env={
				"XDG_STATE_HOME": str(stateHome),
				"LINDA_WINE_DISABLE_DISCOVERY": "1",
				"LINDA_TEST_HOOKS_DIR": str(hooks),
				"LINDA_BRAILLE_FILE": str(brailleFile),
				"LINDA_SEAMLESS_STATUS": str(statusPath),
			},
		)
		try:
			# Wait for ProgramData/Linda/wine-bridge.json mirror written by server.start()
			mirrored = prefix / "drive_c" / "ProgramData" / "Linda" / "wine-bridge.json"
			deadline = time.monotonic() + 15.0
			while not mirrored.is_file() and time.monotonic() < deadline:
				time.sleep(0.1)
			assert mirrored.is_file(), "server.start() did not mirror wine-bridge.json to registered prefix"

			# Case A: Isolated container XDG_RUNTIME_DIR (no WINE_HOST_XDG_RUNTIME_DIR) ->
			# SERVICE_AUTO_START bridge connects via ProgramData/Linda/wine-bridge.json fallback
			markA = desktop.mark()
			containerEnvA = {
				**os.environ,
				**WINE_ENV_DEFAULTS,
				"WINEPREFIX": str(prefix),
				"XDG_RUNTIME_DIR": str(containerRuntimeDir),
			}
			containerEnvA.pop("WINE_HOST_XDG_RUNTIME_DIR", None)
			containerEnvA.pop("LINDA_WINE_BRIDGE_INFO", None)
			uiA = subprocess.Popen(
				[str(customLoader), str(seamlessApps.win32_64)],
				env=containerEnvA,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
			)
			try:
				_waitForBridgeSession(statusPath, minCount=1, timeout=30.0)
				_activateWineWindow("Seamless Win32 Demo")
				_waitForSpoken(desktop, "Apply Action", since=markA, timeout=20.0)
				markATab = desktop.mark()
				desktop.press("Tab")
				_waitForSpoken(desktop, "Enable Option", since=markATab, timeout=10.0)
			finally:
				_stopProc(uiA)
			_killWineserver(prefix)

			# Case B: linda --wine-exec wrapping a command before container XDG_RUNTIME_DIR override
			outB = d / "out-wine-exec.txt"
			probeScript = d / "pv-sim.sh"
			probeScript.write_text(
				"#!/usr/bin/env bash\n"
				"set -euo pipefail\n"
				'[[ "${PRESSURE_VESSEL_FILESYSTEMS_RO:-}" == *"/linda"* ]]\n'
				'[[ -n "${WINE_HOST_XDG_RUNTIME_DIR:-}" ]]\n'
				'[[ "${WINEPATH:-}" == *"Z:"* ]]\n'
				# Simulate pressure-vessel swapping XDG_RUNTIME_DIR inside container while preserving WINE_HOST_XDG_RUNTIME_DIR
				f"export XDG_RUNTIME_DIR={json.dumps(str(containerRuntimeDir))}\n"
				'exec "$@"\n',
				encoding="utf-8",
			)
			probeScript.chmod(0o755)
			markB = desktop.mark()
			resB = subprocess.run(
				[
					sys.executable,
					"-I",
					"-B",
					str(harness.LAUNCHER),
					"--wine-exec",
					"--wine-prefix",
					str(prefix),
					"--",
					str(probeScript),
					str(customLoader),
					str(seamlessApps.ctlr_32),
					"nvdaControllerClient32.dll",
					"Wine exec ok",
					"Wine exec braille",
					str(outB),
				],
				env={**os.environ, **WINE_ENV_DEFAULTS, "WINEPREFIX": str(prefix)},
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
				timeout=60.0,
				check=False,
			)
			assert resB.returncode == 0, outB.read_text() if outB.is_file() else f"rc={resB.returncode}"
			_waitForSpoken(desktop, "Wine exec ok", since=markB, timeout=15.0)
			_waitForBraille(brailleFile, "Wine exec braille", timeout=15.0)
		finally:
			_killWineserver(prefix)
			desktop.close()
			nvda.assertClean()


# ---------------------------------------------------------------------------
# Resilience: Spaces + Unicode, Stale Sockets + Zombies, Dual Prefixes, Win32
# ---------------------------------------------------------------------------
def test_unicodeSpacesStaleSocketsZombiesAndDualPrefixes(
	tmp_path: Path,
	seamlessApps: SeamlessApps,
) -> None:
	"""Discovery handles spaces+Unicode prefixes, stale sockets, zombies, and dual concurrent prefixes."""
	d = tmp_path / "resilience"
	d.mkdir()
	prefixA = tmp_path / "My Prefix 日本語"
	prefixB = tmp_path / "Second Prefix"
	statusPath = d / "status.json"
	hooks = _prepareHooksDir(d / "hooks")

	# Create stale /tmp/.wine-<uid>/server-* directory + unawaited zombie process
	uid = os.getuid()
	wineTmp = Path("/tmp") / f".wine-{uid}"
	wineTmp.mkdir(mode=0o700, exist_ok=True)
	wineTmp.chmod(0o700)
	staleDir = wineTmp / "server-dead-beef"
	staleDir.mkdir(exist_ok=True)
	(staleDir / "socket").touch()

	zombieProc = subprocess.Popen(["true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	time.sleep(0.1)  # Do NOT wait() yet so it stays a zombie in /proc during discovery scan

	envA = {**os.environ, **WINE_ENV_DEFAULTS, "WINEPREFIX": str(prefixA)}
	envB = {**os.environ, **WINE_ENV_DEFAULTS, "WINEPREFIX": str(prefixB)}
	with _desktopSession(d) as desktop:
		nvda = desktop.startNVDA(
			SESSION_CONFIG,
			env={
				"LINDA_TEST_HOOKS_DIR": str(hooks),
				"LINDA_SEAMLESS_STATUS": str(statusPath),
			},
		)
		procA: subprocess.Popen | None = None
		procB: subprocess.Popen | None = None
		try:
			procA = subprocess.Popen(
				["wine", str(seamlessApps.win32_64)],
				env=envA,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
			)
			procB = subprocess.Popen(
				["wine", str(seamlessApps.win32_32)],
				env=envB,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
			)
			sessions = _waitForBridgeSession(
				statusPath,
				minCount=2,
				timeout=35.0,
				exeName="linda_wine_bridge64.exe",
			)
			# Verify zero duplicate bridge sessions per prefix
			bridgeSessions = [s for s in sessions if s["exeName"].lower() == "linda_wine_bridge64.exe"]
			prefixIds = [os.path.realpath(s["prefixId"]) for s in bridgeSessions]
			assert len(prefixIds) == len(set(prefixIds)), f"Duplicate bridge sessions: {bridgeSessions}"
			assert os.path.realpath(prefixA) in prefixIds
			assert os.path.realpath(prefixB) in prefixIds

			# Also check controller works in the Unicode/spaces prefix
			outA = d / "out-unicode.txt"
			mark = desktop.mark()
			res = subprocess.run(
				[
					"wine",
					str(seamlessApps.ctlr_64),
					"nvdaControllerClient64.dll",
					"Unicode prefix ok",
					"Unicode braille",
					str(outA),
				],
				env=envA,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
				timeout=60.0,
				check=False,
			)
			assert res.returncode == 0
			_waitForSpoken(desktop, "Unicode prefix ok", since=mark, timeout=15.0)
		finally:
			_stopProc(procA)
			_stopProc(procB)
			_killWineserver(prefixA)
			_killWineserver(prefixB)
			if zombieProc.poll() is None:
				zombieProc.wait(timeout=2.0)
			shutil.rmtree(staleDir, ignore_errors=True)
			desktop.close()
			nvda.assertClean()


# ---------------------------------------------------------------------------
# Regression Tests: --wine-exec, Win32 Prefixes, Proton, Sentinel Window and Service Mode
# ---------------------------------------------------------------------------


def test_wineExecPrefixPrecedenceAndRuntimeDirs(tmp_path: Path) -> None:
	"""--wine-prefix overrides WINEPREFIX and STEAM_COMPAT_DATA_PATH, which otherwise wins over WINEPREFIX;
	the runtime directory given to pressure-vessel prefers WINE_HOST_XDG_RUNTIME_DIR and falls back past
	bad values; and an unusable XDG_RUNTIME_DIR or XDG_CACHE_HOME does not crash --wine-exec."""
	oldPfx = tmp_path / "old-pfx"
	newPfx = tmp_path / "My New Prefix 日本語"
	steamCompat = tmp_path / "steam-compat"
	steamPfx = steamCompat / "pfx"
	for p in (oldPfx, newPfx, steamPfx):
		(p / "drive_c" / "ProgramData" / "Linda").mkdir(parents=True)

	infoFile = tmp_path / "exec-bridge.json"
	infoPayload = {"port": 54321, "token": "tok2", "pid": 23456, "protocolVersion": 1}
	infoFile.write_text(json.dumps(infoPayload), encoding="utf-8")

	pySnippet = (
		"import json, os; print(json.dumps({"
		"'WINEPREFIX': os.environ.get('WINEPREFIX'), "
		"'STEAM_COMPAT_DATA_PATH': os.environ.get('STEAM_COMPAT_DATA_PATH'), "
		"'WINE_HOST_XDG_RUNTIME_DIR': os.environ.get('WINE_HOST_XDG_RUNTIME_DIR'), "
		"'PV_RO': os.environ.get('PRESSURE_VESSEL_FILESYSTEMS_RO')"
		"}))"
	)

	def mirrored(prefix: Path) -> bool:
		return (prefix / "drive_c" / "ProgramData" / "Linda" / "wine-bridge.json").is_file()

	def wineExec(
		extraEnv: dict[str, str], *, explicitPrefix: bool = True, unsetKeys: tuple[str, ...] = ()
	) -> subprocess.CompletedProcess[str]:
		prefixArgs = ["--wine-prefix", str(newPfx)] if explicitPrefix else []
		runEnv = {k: v for k, v in os.environ.items() if k not in unsetKeys}
		runEnv.update(extraEnv)
		runEnv["LINDA_WINE_BRIDGE_INFO"] = str(infoFile)
		res = subprocess.run(
			[
				sys.executable,
				"-I",
				"-B",
				str(harness.LAUNCHER),
				"--wine-exec",
				*prefixArgs,
				"--",
				sys.executable,
				"-c",
				pySnippet,
			],
			env=runEnv,
			stdin=subprocess.DEVNULL,
			capture_output=True,
			text=True,
			timeout=30.0,
			check=False,
		)
		assert res.returncode == 0, res.stderr
		return res

	bothSet = {"STEAM_COMPAT_DATA_PATH": str(steamCompat), "WINEPREFIX": str(oldPfx)}

	# 1. Explicit --wine-prefix (spaces and Unicode) overrides WINEPREFIX and clears STEAM_COMPAT_DATA_PATH,
	#    so Proton wrappers obey WINEPREFIX; wine-bridge.json is mirrored into that prefix alone.
	out = json.loads(wineExec(bothSet).stdout)
	assert out["WINEPREFIX"] == os.path.abspath(newPfx)
	assert out["STEAM_COMPAT_DATA_PATH"] is None
	assert mirrored(newPfx)
	assert not mirrored(oldPfx)
	assert not mirrored(steamPfx)

	# 2. Without --wine-prefix, STEAM_COMPAT_DATA_PATH/pfx wins over WINEPREFIX for the child and the mirror.
	out = json.loads(wineExec(bothSet, explicitPrefix=False).stdout)
	assert out["WINEPREFIX"] == os.path.abspath(steamPfx)
	assert out["STEAM_COMPAT_DATA_PATH"] == str(steamCompat)
	assert mirrored(steamPfx)
	assert not mirrored(oldPfx)

	# 3. When XDG_RUNTIME_DIR is unset and WINE_HOST_XDG_RUNTIME_DIR is set, prefer it in PV_RO
	hostXdg = tmp_path / "preset-host-xdg"
	hostXdg.mkdir(mode=0o700)
	out = json.loads(
		wineExec(
			{"WINE_HOST_XDG_RUNTIME_DIR": str(hostXdg)},
			unsetKeys=("XDG_RUNTIME_DIR", "PRESSURE_VESSEL_FILESYSTEMS_RO"),
		).stdout
	)
	assert out["WINE_HOST_XDG_RUNTIME_DIR"] == str(hostXdg)
	pvParts = (out["PV_RO"] or "").split(":")
	assert str(hostXdg / "linda") in pvParts
	assert not any("linda-runtime" in p for p in pvParts)

	# 4. A file-blocked or read-only XDG_RUNTIME_DIR or XDG_CACHE_HOME must not crash --wine-exec
	for variable, label, unsetKeys in (
		("XDG_RUNTIME_DIR", "xdg", ("WINE_HOST_XDG_RUNTIME_DIR", "PRESSURE_VESSEL_FILESYSTEMS_RO")),
		(
			"XDG_CACHE_HOME",
			"cache",
			("XDG_RUNTIME_DIR", "WINE_HOST_XDG_RUNTIME_DIR", "PRESSURE_VESSEL_FILESYSTEMS_RO"),
		),
	):
		blocked = tmp_path / f"blocked-{label}-file"
		blocked.write_text("not a dir", encoding="utf-8")
		res = wineExec({variable: str(blocked)}, unsetKeys=unsetKeys)
		assert "Traceback" not in res.stderr, res.stderr

		readOnly = tmp_path / f"ro-{label}-dir"
		readOnly.mkdir(mode=0o500)
		try:
			res = wineExec({variable: str(readOnly)}, unsetKeys=unsetKeys)
			assert "Traceback" not in res.stderr, res.stderr
		finally:
			readOnly.chmod(0o700)

	# 5. Relative or empty WINE_HOST_XDG_RUNTIME_DIR is overwritten to match PRESSURE_VESSEL_FILESYSTEMS_RO
	cacheHome = tmp_path / "fallback-cache"
	cacheHome.mkdir(mode=0o700)
	expectedRuntimeParent = cacheHome / "linda-runtime"
	for badHostXdg in ("relative/host_xdg", ""):
		out = json.loads(
			wineExec(
				{"XDG_CACHE_HOME": str(cacheHome), "WINE_HOST_XDG_RUNTIME_DIR": badHostXdg},
				unsetKeys=("XDG_RUNTIME_DIR", "PRESSURE_VESSEL_FILESYSTEMS_RO"),
			).stdout
		)
		assert out["WINE_HOST_XDG_RUNTIME_DIR"] == str(expectedRuntimeParent)
		assert str(expectedRuntimeParent / "linda") in (out["PV_RO"] or "").split(":")

	validXdg = tmp_path / "valid-xdg"
	validXdg.mkdir(mode=0o700)
	out = json.loads(
		wineExec(
			{"XDG_RUNTIME_DIR": str(validXdg), "WINE_HOST_XDG_RUNTIME_DIR": "relative/host_xdg"},
			unsetKeys=("PRESSURE_VESSEL_FILESYSTEMS_RO",),
		).stdout
	)
	assert out["WINE_HOST_XDG_RUNTIME_DIR"] == str(validXdg)
	assert str(validXdg / "linda") in (out["PV_RO"] or "").split(":")


def test_win32PrefixArchDetectionRaceAndSelfHeal(tmp_path: Path) -> None:
	"""Verify win32 arch detection beats stray syswow64, discovery waits for system.reg, and staging self-heals."""
	_ensureSourceOnPath()
	from unittest import mock

	from linuxPlatform.wine import discovery, paths, setup

	# 1. system.reg #arch=win32 takes precedence over a stray syswow64 directory
	polluted = tmp_path / "polluted-win32"
	sys32 = polluted / "drive_c" / "windows" / "system32"
	syswow64 = polluted / "drive_c" / "windows" / "syswow64"
	sys32.mkdir(parents=True)
	syswow64.mkdir(parents=True)
	(polluted / "system.reg").write_text(
		"WINE REGISTRY Version 2\n;; All keys relative to \\\\Machine\n\n#arch=win32\n",
		encoding="utf-8",
	)
	assert setup.detectPrefixArch(polluted) == "win32"

	# 2. 32-bit ELF runnerBin and env={"WINEARCH": "win32"} fallbacks work without #arch=
	noArch = tmp_path / "no-arch-header"
	(noArch / "drive_c" / "windows" / "system32").mkdir(parents=True)
	(noArch / "system.reg").write_text("WINE REGISTRY Version 2\n", encoding="utf-8")
	fakeElf32 = tmp_path / "wineserver32"
	fakeElf32.write_bytes(b"\x7fELF\x01" + b"\x00" * 16)
	fakeElf32.chmod(0o755)
	fakeElf64 = tmp_path / "wineserver64"
	fakeElf64.write_bytes(b"\x7fELF\x02" + b"\x00" * 16)
	fakeElf64.chmod(0o755)
	assert setup.isElf32Binary(fakeElf32) is True
	assert setup.isElf32Binary(fakeElf64) is False
	assert setup.detectPrefixArch(noArch, runnerBin=fakeElf32) == "win32"
	assert setup.detectPrefixArch(noArch, runnerBin=fakeElf64) == "win64"
	assert setup.detectPrefixArch(noArch, env={"WINEARCH": "win32"}) == "win32"

	# 3. _discoverPrefixes waits while system32 is empty without system.reg/syswow64 (no wineboot race),
	#    then immediately detects win32 once system32/kernel32.dll (PE32) lands even before system.reg flushes
	booting = tmp_path / "booting-win32"
	(booting / "drive_c" / "windows" / "system32").mkdir(parents=True)
	fakeWine = tmp_path / "wine"
	fakeWine.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
	fakeWine.chmod(0o755)
	fakeServer = mock.MagicMock()
	fakeServer.infoPath = str(tmp_path / "wine-bridge.json")
	disc = discovery.WinePrefixDiscovery(fakeServer)
	wsEntry = discovery._ProcEntry(
		pid=61001,
		comm="wineserver",
		exe=str(fakeElf32),
		cmdline=[str(fakeElf32)],
		env={"WINEPREFIX": str(booting), "WINELOADER": str(fakeWine)},
		isWineserver=True,
		lindaExe=None,
		mntNs=disc._selfMntNs,
		envReadable=True,
	)
	clientEntry = discovery._ProcEntry(
		pid=61002,
		comm="notepad.exe",
		exe=str(fakeWine),
		cmdline=["C:\\windows\\notepad.exe"],
		env={"WINEPREFIX": str(booting), "WINELOADER": str(fakeWine)},
		isWineserver=False,
		lindaExe=None,
		mntNs=disc._selfMntNs,
		envReadable=True,
	)
	with (
		mock.patch.object(disc, "_scanProc", return_value=[wsEntry, clientEntry]),
		mock.patch("linuxPlatform.wine.discovery._liveWineServerSocketStats", return_value=(set(), {})),
		mock.patch("linuxPlatform.wine.discovery._activeWindowPid", return_value=None),
	):
		assert disc._discoverPrefixes() == []

	# Once a 32-bit PE kernel32.dll exists (before system.reg is flushed), discovery resolves arch="win32"
	assets = paths.resolveWineAssets()
	assert assets is not None
	dll64Bytes = assets.controllerDll64.read_bytes()
	unsuffixed64Bytes = assets.unsuffixedControllerDll64.read_bytes()
	dll32Bytes = assets.controllerDll32.read_bytes()
	unsuffixed32Bytes = assets.unsuffixedControllerDll32.read_bytes()
	(booting / "drive_c" / "windows" / "system32" / "kernel32.dll").write_bytes(dll32Bytes)
	with (
		mock.patch.object(disc, "_scanProc", return_value=[wsEntry, clientEntry]),
		mock.patch("linuxPlatform.wine.discovery._liveWineServerSocketStats", return_value=(set(), {})),
		mock.patch("linuxPlatform.wine.discovery._activeWindowPid", return_value=None),
	):
		discovered = disc._discoverPrefixes()
	assert len(discovered) == 1
	assert discovered[0].arch == "win32"

	# 4. _stageControllerDlls on win32 self-heals Linda's wrongly-staged 64-bit shims & empty syswow64
	(sys32 / "nvdaControllerClient64.dll").write_bytes(dll64Bytes)
	(sys32 / "nvdaControllerClient.dll").write_bytes(unsuffixed64Bytes)
	(syswow64 / "nvdaControllerClient32.dll").write_bytes(dll32Bytes)
	(syswow64 / "nvdaControllerClient.dll").write_bytes(unsuffixed32Bytes)

	disc._stageControllerDlls(polluted, os.path.realpath(polluted), "win32", assets)
	assert not (sys32 / "nvdaControllerClient64.dll").exists()
	assert (sys32 / "nvdaControllerClient32.dll").read_bytes() == dll32Bytes
	assert (sys32 / "nvdaControllerClient.dll").read_bytes() == unsuffixed32Bytes
	assert not syswow64.exists()

	# Third-party files in syswow64 are preserved when cleaning up Linda shims
	syswow64.mkdir()
	thirdParty = syswow64 / "custom_third_party.dll"
	thirdParty.write_bytes(b"not-linda")
	(syswow64 / "nvdaControllerClient32.dll").write_bytes(dll32Bytes)
	disc._stageControllerDlls(polluted, os.path.realpath(polluted), "win32", assets)
	assert not (syswow64 / "nvdaControllerClient32.dll").exists()
	assert thirdParty.read_bytes() == b"not-linda"
	assert syswow64.is_dir()


def test_protonDiscoveryFollowsGameLifetime(tmp_path: Path) -> None:
	"""Steam wrappers and the Wine desktop may outlive the game, including after a failed launch."""
	_ensureSourceOnPath()
	from unittest import mock

	from linuxPlatform.wine import discovery

	prefix = tmp_path / "pfx"
	prefix.mkdir()
	(prefix / "system.reg").write_text("#arch=win64\n", encoding="utf-8")
	server = mock.MagicMock(infoPath=str(tmp_path / "wine-bridge.json"))
	disc = discovery.WinePrefixDiscovery(server)
	env = {"STEAM_COMPAT_DATA_PATH": str(tmp_path), "WINELOADER": sys.executable}
	game = r"Z:\games\BladeAndSorcery.exe"
	entries = []

	def addProcess(comm: str, *args: str) -> None:
		cmdline = list(args) or [comm]
		entries.append(
			discovery._ProcEntry(
				pid=61000 + len(entries),
				comm=comm,
				exe=sys.executable,
				cmdline=cmdline,
				env=env,
				isWineserver=comm == "wineserver",
				lindaExe=discovery._extractLindaExe(cmdline, comm),
				mntNs=disc._selfMntNs,
			)
		)

	addProcess("python3", "python3", "proton", "waitforexitandrun", game)
	addProcess("wineserver")
	addProcess("services.exe")
	addProcess("winedevice.exe")
	addProcess("steam.exe", r"C:\windows\system32\steam.exe", game)
	addProcess("start.exe", "start.exe", "/wait", game)
	addProcess("explorer.exe")
	addProcess("wineboot.exe")
	bridge, host = mock.MagicMock(pid=62000), mock.MagicMock(pid=62001)
	bridge.poll.return_value = host.poll.return_value = None
	with (
		mock.patch.object(disc, "_scanProc", return_value=entries),
		mock.patch.object(discovery, "_liveWineServerSocketStats", return_value=(set(), {})),
		mock.patch.object(discovery, "_activeWindowPid", return_value=None),
		mock.patch.object(discovery.paths, "resolveWineAssets"),
		mock.patch.object(disc, "_stageControllerDlls"),
		mock.patch.object(discovery.subprocess, "Popen", side_effect=[bridge, host]) as spawn,
		mock.patch.object(disc, "_terminateProc") as terminate,
		mock.patch.object(discovery, "time") as clock,
	):
		clock.monotonic.return_value = 10.0
		disc.scanOnce()
		spawn.assert_not_called()
		addProcess("setup.exe")
		disc.scanOnce()
		spawn.assert_not_called()
		entries.pop()
		entries.pop()  # wineboot exits, but no game has started yet.
		disc.scanOnce()
		spawn.assert_not_called()

		addProcess("BladeAndSorcery", game)  # Linux truncates comm to 15 bytes.
		disc.scanOnce()
		assert spawn.call_count == 2
		for call in spawn.call_args_list:
			assert "--system" in call.args[0]
			assert "--stdin-eof" not in call.args[0]
			assert call.kwargs["stdin"] == subprocess.DEVNULL
		entries.pop()
		addProcess("start.exe", "start.exe", "/exec", r"Z:\linda_ncalrpc_host64.exe", "--stdin-eof")
		disc.scanOnce()
		terminate.assert_not_called()
		clock.monotonic.return_value += discovery.IDLE_CLEANUP_GRACE
		disc.scanOnce()
		assert [call.args[0] for call in terminate.call_args_list] == [host, bridge]
		assert not disc._managed
		disc.scanOnce()
		assert spawn.call_count == 2


def test_protonServicesAndSetupWineExitWineserverCleanly(
	tmp_path: Path,
	seamlessApps: SeamlessApps,
) -> None:
	"""SERVICE_AUTO_START (with helper32) must not keep wineserver alive once user Wine apps exit,
	and --setup-wine / --unsetup-wine must not leave a host wineserver running (issue #107)."""
	_ensureSourceOnPath()
	from linuxPlatform.wine import setup

	d = tmp_path / "svc-exit"
	d.mkdir()
	prefix = tmp_path / "proton-svc-pfx"
	stateHome = tmp_path / "xdg-state"
	stateHome.mkdir()
	brailleFile = d / "braille.jsonl"
	statusPath = d / "status.json"
	hooks = _prepareHooksDir(d / "hooks")

	# 1. --setup-wine on a cold prefix must leave NO live wineserver behind (without manual -k).
	rSetup = _runCli(
		["--setup-wine", "--wine-prefix", str(prefix), "--json"],
		env={**WINE_ENV_DEFAULTS, "XDG_STATE_HOME": str(stateHome)},
	)
	assert rSetup.returncode == 0, rSetup.stderr
	assert json.loads(rSetup.stdout)["ok"] is True
	assert not setup._prefixHasLiveWineserver(prefix), "--setup-wine left wineserver running on host"

	wineEnv = {**os.environ, **WINE_ENV_DEFAULTS, "WINEPREFIX": str(prefix)}
	with _desktopSession(d) as desktop:
		nvda = desktop.startNVDA(
			SESSION_CONFIG,
			env={
				"XDG_STATE_HOME": str(stateHome),
				"LINDA_WINE_DISABLE_DISCOVERY": "1",
				"LINDA_TEST_HOOKS_DIR": str(hooks),
				"LINDA_BRAILLE_FILE": str(brailleFile),
				"LINDA_SEAMLESS_STATUS": str(statusPath),
			},
		)
		uiProc: subprocess.Popen | None = None
		try:
			mirrored = prefix / "drive_c" / "ProgramData" / "Linda" / "wine-bridge.json"
			deadline = time.monotonic() + 15.0
			while not mirrored.is_file() and time.monotonic() < deadline:
				time.sleep(0.1)
			assert mirrored.is_file()

			# 2. Simulate Steam's per-launch install-script step: launch a user app so
			#    SERVICE_AUTO_START starts LindaWineBridge (+ helper32) and LindaNcalrpcHost,
			#    confirm bridge64 actually connects to Linda and Tolk-style sentinel detection
			#    (FindWindowW(L"wxWindowClassNR", L"NVDA") + SPI_GETSCREENREADER) works from
			#    both 32-bit and 64-bit processes, then exit the user app and assert
			#    `wineserver -w` completes cleanly WITHOUT `wineserver -k`.
			uiProc = subprocess.Popen(
				["wine", str(seamlessApps.win32_64)],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
			)
			_waitForBridgeSession(statusPath, minCount=1, timeout=30.0)
			for probeExe in (seamlessApps.sentinel_32, seamlessApps.sentinel_64):
				probeOut = d / f"{probeExe.stem}.txt"
				deadline = time.monotonic() + 20.0
				seen = ""
				while time.monotonic() < deadline:
					subprocess.run(
						["wine", str(probeExe), str(probeOut)],
						env=wineEnv,
						stdin=subprocess.DEVNULL,
						stdout=subprocess.DEVNULL,
						stderr=subprocess.DEVNULL,
						timeout=20.0,
						check=False,
					)
					if probeOut.is_file():
						seen = probeOut.read_text(encoding="utf-8", errors="replace").strip()
						if seen == "hwnd=1 sr=1":
							break
					time.sleep(0.3)
				assert seen == "hwnd=1 sr=1", f"{probeExe.name} under --setup-wine saw {seen!r}"
			_stopProc(uiProc)
			uiProc = None

			wsWait = subprocess.run(
				["wineserver", "-w"],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
				timeout=20.0,
				check=False,
			)
			assert wsWait.returncode == 0
			assert not setup._prefixHasLiveWineserver(prefix), (
				"wineserver stayed alive after user app exited (helper32/service deadlock)"
			)
		finally:
			_stopProc(uiProc)
			_killWineserver(prefix)
			desktop.close()
			nvda.assertClean()

	# 3. --unsetup-wine on a cold prefix must also leave NO live wineserver behind.
	rUn = _runCli(
		["--unsetup-wine", "--wine-prefix", str(prefix), "--json"],
		env={**WINE_ENV_DEFAULTS, "XDG_STATE_HOME": str(stateHome)},
	)
	assert rUn.returncode == 0, rUn.stderr
	assert not setup._prefixHasLiveWineserver(prefix), "--unsetup-wine left wineserver running on host"


def test_wineExecProtonRemoteDebugWithoutSetupWine(
	tmp_path: Path,
	seamlessApps: SeamlessApps,
) -> None:
	"""`linda --wine-exec %command%` alone (without --setup-wine) stages binaries/shims and sets
	PROTON_REMOTE_DEBUG_CMD so Proton activates both ncalrpc host and bridge inside pressure-vessel,
	and exits wineserver cleanly when the game terminates (issue #107)."""
	_ensureSourceOnPath()
	from linuxPlatform.wine import setup

	d = tmp_path / "pv-exec-only"
	d.mkdir()
	# Deliberately include a space in the prefix path to exercise shlex quoting of PROTON_REMOTE_DEBUG_CMD.
	prefix = tmp_path / "Proton Game Prefix"
	stateHome = tmp_path / "xdg-state-exec"
	stateHome.mkdir()
	containerRuntimeDir = tmp_path / "container-xdg-empty"
	containerRuntimeDir.mkdir(mode=0o700)
	hostXdg = os.environ.get("XDG_RUNTIME_DIR", "")
	waylandDisplay = os.environ.get("WAYLAND_DISPLAY", "")
	if hostXdg and waylandDisplay and not os.path.isabs(waylandDisplay):
		hostWaylandSock = Path(hostXdg) / waylandDisplay
		if hostWaylandSock.exists():
			(containerRuntimeDir / waylandDisplay).symlink_to(hostWaylandSock)

	# Initialize a bare prefix with wineboot (NO --setup-wine, NO registered services!).
	baseEnv = {**os.environ, **WINE_ENV_DEFAULTS, "WINEPREFIX": str(prefix)}
	subprocess.run(
		["wine", "wineboot", "--init"],
		env=baseEnv,
		stdin=subprocess.DEVNULL,
		stdout=subprocess.DEVNULL,
		stderr=subprocess.DEVNULL,
		timeout=90.0,
		check=True,
	)
	subprocess.run(
		["wineserver", "-w"],
		env=baseEnv,
		stdin=subprocess.DEVNULL,
		stdout=subprocess.DEVNULL,
		stderr=subprocess.DEVNULL,
		timeout=20.0,
		check=False,
	)
	assert "LindaNcalrpcHost" not in (prefix / "system.reg").read_text(encoding="utf-8", errors="replace")

	brailleFile = d / "braille.jsonl"
	statusPath = d / "status.json"
	hooks = _prepareHooksDir(d / "hooks")
	outFile = d / "ctlr-out.txt"

	# Simulated Valve Proton launcher inside pressure-vessel:
	# - swaps XDG_RUNTIME_DIR to empty container dir (isolation)
	# - parses PROTON_REMOTE_DEBUG_CMD with shlex.split and runs `[wine] + cmd` (matching Valve's proton)
	# - runs a 32-bit game calling nvdaControllerClient32.dll (like Skullgirls / Tolk)
	# - waits for wineserver -w to exit cleanly on its own
	protonSim = d / "proton-sim.py"
	protonSim.write_text(
		"import json, os, shlex, subprocess, sys, time\n"
		"debug_cmd = os.environ.get('PROTON_REMOTE_DEBUG_CMD', '')\n"
		"assert debug_cmd, 'PROTON_REMOTE_DEBUG_CMD was not set by --wine-exec'\n"
		"parts = shlex.split(debug_cmd)\n"
		"assert os.path.isabs(parts[0]) and os.path.isfile(parts[0]), parts\n"
		"assert '--system' in parts and '--with-ncalrpc' in parts, parts\n"
		f"os.environ['XDG_RUNTIME_DIR'] = {json.dumps(str(containerRuntimeDir))}\n"
		"os.environ.pop('LINDA_WINE_BRIDGE_INFO', None)\n"
		"remote = subprocess.Popen(['wine'] + parts, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)\n"
		"try:\n"
		"    # Keep a user Win32 app alive (as steam.exe + game does) while helpers connect\n"
		"    ui = subprocess.Popen(['wine', sys.argv[1]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
		"    try:\n"
		"        status_path = sys.argv[4]\n"
		"        deadline = time.monotonic() + 25.0\n"
		"        bridge_connected = False\n"
		"        while time.monotonic() < deadline:\n"
		"            try:\n"
		"                data = json.loads(open(status_path, encoding='utf-8').read())\n"
		"                if any(s.get('exeName', '').lower() == 'linda_wine_bridge64.exe' for s in data.get('sessions', [])):\n"
		"                    bridge_connected = True\n"
		"                    break\n"
		"            except (OSError, ValueError):\n"
		"                pass\n"
		"            if remote.poll() is not None:\n"
		"                break\n"
		"            time.sleep(0.2)\n"
		"        assert bridge_connected, f'bridge64 did not connect; remote rc={remote.poll()} out={remote.communicate(timeout=2) if remote.poll() is not None else None}'\n"
		"        # Verify Tolk-style NVDA sentinel detection (FindWindowW(wxWindowClassNR, NVDA) + SPI_GETSCREENREADER)\n"
		"        sentinel_out = sys.argv[6]\n"
		"        deadline = time.monotonic() + 20.0\n"
		"        sentinel_seen = ''\n"
		"        while time.monotonic() < deadline:\n"
		"            subprocess.run(\n"
		"                ['wine', sys.argv[5], sentinel_out],\n"
		"                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,\n"
		"                timeout=20.0, check=False,\n"
		"            )\n"
		"            if os.path.isfile(sentinel_out):\n"
		"                sentinel_seen = open(sentinel_out, encoding='utf-8').read().strip()\n"
		"                if sentinel_seen == 'hwnd=1 sr=1':\n"
		"                    break\n"
		"            time.sleep(0.3)\n"
		"        assert sentinel_seen == 'hwnd=1 sr=1', f'sentinel probe in Proton saw {sentinel_seen!r}'\n"
		"        # Run bundled 32-bit controller client (upstream-style DLL calling ncalrpc, like Skullgirls/Tolk)\n"
		"        deadline = time.monotonic() + 25.0\n"
		"        rc = 1\n"
		"        while time.monotonic() < deadline:\n"
		"            res = subprocess.run(\n"
		"                ['wine', sys.argv[2], 'nvdaControllerClient32.dll', 'Proton launch ok', 'Proton launch braille', sys.argv[3]],\n"
		"                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,\n"
		"                timeout=30.0, check=False,\n"
		"            )\n"
		"            rc = res.returncode\n"
		"            if rc == 0:\n"
		"                break\n"
		"            time.sleep(0.5)\n"
		"        assert rc == 0, f'bundled ctlr_32 failed with rc={rc}'\n"
		"    finally:\n"
		"        ui.terminate()\n"
		"        try:\n"
		"            ui.wait(timeout=5)\n"
		"        except subprocess.TimeoutExpired:\n"
		"            ui.kill()\n"
		"            ui.wait(timeout=5)\n"
		"finally:\n"
		"    remote.terminate()\n"
		"    try:\n"
		"        remote.wait(timeout=5)\n"
		"    except subprocess.TimeoutExpired:\n"
		"        remote.kill()\n"
		"        remote.wait(timeout=5)\n"
		"ws = subprocess.run(['wineserver', '-w'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20.0, check=False)\n"
		"assert ws.returncode == 0, f'wineserver -w returned {ws.returncode}'\n",
		encoding="utf-8",
	)

	with _desktopSession(d) as desktop:
		nvda = desktop.startNVDA(
			SESSION_CONFIG,
			env={
				"XDG_STATE_HOME": str(stateHome),
				"LINDA_WINE_DISABLE_DISCOVERY": "1",
				"LINDA_TEST_HOOKS_DIR": str(hooks),
				"LINDA_BRAILLE_FILE": str(brailleFile),
				"LINDA_SEAMLESS_STATUS": str(statusPath),
			},
		)
		try:
			_waitForBridgeSession(statusPath, minCount=0, timeout=15.0)
			mark = desktop.mark()
			bundledCtlr32 = seamlessApps.bundled_32_dir / seamlessApps.ctlr_32.name
			res = subprocess.run(
				[
					sys.executable,
					"-I",
					"-B",
					str(harness.LAUNCHER),
					"--wine-exec",
					"--wine-prefix",
					str(prefix),
					"--",
					sys.executable,
					str(protonSim),
					str(seamlessApps.win32_64),
					str(bundledCtlr32),
					str(outFile),
					str(statusPath),
					str(seamlessApps.sentinel_32),
					str(d / "sentinel-proton.txt"),
				],
				env={
					**os.environ,
					**WINE_ENV_DEFAULTS,
					"XDG_STATE_HOME": str(stateHome),
				},
				stdin=subprocess.DEVNULL,
				capture_output=True,
				text=True,
				timeout=90.0,
				check=False,
			)
			assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
			_waitForSpoken(desktop, "Proton launch ok", since=mark, timeout=15.0)
			_waitForBraille(brailleFile, "Proton launch braille", timeout=15.0)
			nvdaLog = nvda.text("nvda.log")
			assert "linda_wine_bridge64.exe" in nvdaLog, (
				"bridge64 did not connect via PROTON_REMOTE_DEBUG_CMD"
			)
			assert "linda_ncalrpc_host64.exe" in nvdaLog, (
				"ncalrpc_host64 did not connect via PROTON_REMOTE_DEBUG_CMD"
			)
			assert not setup._prefixHasLiveWineserver(prefix), (
				"wineserver stayed alive after --wine-exec Proton run exited"
			)
		finally:
			_killWineserver(prefix)
			desktop.close()
			nvda.assertClean()


def test_nvdaSentinelWindowTracksHostLifecycle(
	tmp_path: Path,
	seamlessApps: SeamlessApps,
) -> None:
	"""linda_ncalrpc_host exposes wxWindowClassNR/'NVDA' and SPI_SETSCREENREADER only while
	host Linda is reachable, creating and removing them as Linda starts and stops (issue #107)."""
	d = tmp_path / "sentinel-life"
	d.mkdir()
	prefix = tmp_path / "sentinel-pfx"
	xdgRun = tmp_path / "sentinel-xdg"
	xdgRun.mkdir(mode=0o700)
	hostXdg = os.environ.get("XDG_RUNTIME_DIR", "")
	waylandDisplay = os.environ.get("WAYLAND_DISPLAY", "")
	if hostXdg and waylandDisplay and not os.path.isabs(waylandDisplay):
		hostWaylandSock = Path(hostXdg) / waylandDisplay
		if hostWaylandSock.exists():
			(xdgRun / waylandDisplay).symlink_to(hostWaylandSock)
	wineBin = _wineBinDir()
	host64 = wineBin / "linda_ncalrpc_host64.exe"
	probeOut = d / "probe.txt"
	wineEnv = {
		**os.environ,
		**WINE_ENV_DEFAULTS,
		"WINEPREFIX": str(prefix),
		"XDG_RUNTIME_DIR": str(xdgRun),
	}
	wineEnv.pop("LINDA_WINE_BRIDGE_INFO", None)

	def _pollSentinel(expected: str, timeout: float = 15.0) -> str:
		deadline = time.monotonic() + timeout
		seen = ""
		while time.monotonic() < deadline:
			probeOut.unlink(missing_ok=True)
			subprocess.run(
				["wine", str(seamlessApps.sentinel_32), str(probeOut)],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
				timeout=20.0,
				check=False,
			)
			if probeOut.is_file():
				seen = probeOut.read_text(encoding="utf-8", errors="replace").strip()
				if seen == expected:
					return seen
			time.sleep(0.25)
		return seen

	hostProc = subprocess.Popen(
		["wine", str(host64), "--stdin-eof"],
		env=wineEnv,
		stdin=subprocess.PIPE,
		stdout=subprocess.PIPE,
		stderr=subprocess.PIPE,
		text=True,
		bufsize=1,
	)
	try:
		assert hostProc.stdout is not None
		ready = hostProc.stdout.readline().strip()
		assert ready.startswith("READY "), f"Unexpected host output: {ready!r}"

		# 1. With Linda stopped, neither sentinel window nor SPI_GETSCREENREADER is active.
		assert _pollSentinel("hwnd=0 sr=0", timeout=10.0) == "hwnd=0 sr=0"

		# 2. Once Linda starts, the running host exposes both sentinel window and SPI_GETSCREENREADER.
		with _desktopSession(d) as desktop:
			nvda = desktop.startNVDA(
				SESSION_CONFIG,
				env={
					"XDG_RUNTIME_DIR": str(xdgRun),
					"LINDA_WINE_DISABLE_DISCOVERY": "1",
				},
			)
			try:
				assert _pollSentinel("hwnd=1 sr=1", timeout=20.0) == "hwnd=1 sr=1"
			finally:
				desktop.close()
				nvda.assertClean()

		# 3. After Linda exits, the host tears down the sentinel window and restores SPI_GETSCREENREADER.
		assert _pollSentinel("hwnd=0 sr=0", timeout=15.0) == "hwnd=0 sr=0"
	finally:
		if hostProc.poll() is None and hostProc.stdin is not None:
			try:
				hostProc.stdin.write("quit\n")
				hostProc.stdin.flush()
			except OSError:
				pass
		try:
			hostProc.wait(timeout=5.0)
		except subprocess.TimeoutExpired:
			hostProc.kill()
			hostProc.wait(timeout=5.0)
		_killWineserver(prefix)


def test_serviceModeExposesSentinelWindowOnInteractiveDesktop(
	tmp_path: Path,
	seamlessApps: SeamlessApps,
) -> None:
	"""linda_ncalrpc_host --service spawns its sentinel on WinSta0\\Default even when the service
	runs on a non-interactive service window station (Type=0x10, as under Proton 11.0 services.exe),
	and still lets wineserver -w exit cleanly once user apps exit (issue #107)."""
	prefix = tmp_path / "svc-sentinel-pfx"
	d = tmp_path / "svc-sentinel-run"
	d.mkdir()
	statusPath = d / "status.json"
	hooks = _prepareHooksDir(d / "hooks")

	rSetup = _runCli(["--setup-wine", str(prefix), "--json"], env=WINE_ENV_DEFAULTS)
	assert rSetup.returncode == 0, rSetup.stderr

	wineEnv = {**os.environ, **WINE_ENV_DEFAULTS, "WINEPREFIX": str(prefix)}
	# Force Type=0x10 (non-interactive service) to ensure services.exe places the service process
	# on __wineservice_winstation instead of WinSta0, matching Proton 11.0's service environment.
	rReg = subprocess.run(
		[
			"wine",
			"reg",
			"add",
			r"HKLM\System\CurrentControlSet\Services\LindaNcalrpcHost",
			"/v",
			"Type",
			"/t",
			"REG_DWORD",
			"/d",
			"16",
			"/f",
		],
		env=wineEnv,
		stdin=subprocess.DEVNULL,
		stdout=subprocess.DEVNULL,
		stderr=subprocess.DEVNULL,
		timeout=30.0,
		check=False,
	)
	assert rReg.returncode == 0, f"reg add failed with rc={rReg.returncode}"
	_killWineserver(prefix)

	probeOut = d / "svc-sentinel-probe.txt"
	with _desktopSession(d) as desktop:
		nvda = desktop.startNVDA(
			SESSION_CONFIG,
			env={
				"LINDA_WINE_DISABLE_DISCOVERY": "1",
				"LINDA_TEST_HOOKS_DIR": str(hooks),
				"LINDA_SEAMLESS_STATUS": str(statusPath),
			},
		)
		uiProc: subprocess.Popen | None = None
		try:
			_waitForBridgeSession(statusPath, minCount=0, timeout=15.0)
			# Start an interactive Wine app so services.exe starts LindaNcalrpcHost --service
			# and keeps the prefix alive while we probe WinSta0\Default.
			uiProc = subprocess.Popen(
				["wine", str(seamlessApps.win32_64)],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
			)
			deadline = time.monotonic() + 30.0
			seen = ""
			while time.monotonic() < deadline:
				probeOut.unlink(missing_ok=True)
				subprocess.run(
					["wine", str(seamlessApps.sentinel_32), str(probeOut)],
					env=wineEnv,
					stdin=subprocess.DEVNULL,
					stdout=subprocess.DEVNULL,
					stderr=subprocess.DEVNULL,
					timeout=20.0,
					check=False,
				)
				if probeOut.is_file():
					seen = probeOut.read_text(encoding="utf-8", errors="replace").strip()
					if seen == "hwnd=1 sr=1":
						break
				time.sleep(0.3)
			assert seen == "hwnd=1 sr=1", f"32-bit probe on WinSta0\\Default saw {seen!r}"

			_stopProc(uiProc)
			uiProc = None
			ws = subprocess.run(
				["wineserver", "-w"],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
				timeout=20.0,
				check=False,
			)
			assert ws.returncode == 0, f"wineserver -w hung or failed: rc={ws.returncode}"
		finally:
			_stopProc(uiProc)
			_killWineserver(prefix)
			desktop.close()
			nvda.assertClean()


def test_sentinelWindowSurvivesExplorerRestartAndSystemHostLaunch(
	tmp_path: Path,
	seamlessApps: SeamlessApps,
) -> None:
	"""Reproduce Proton's explorer.exe reload sequence (issue #107): when explorer.exe exits and
	restarts after LindaNcalrpcHost --sentinel created its window, a surviving --sentinel must
	notice that the new WinSta0\\Default lacks wxWindowClassNR/'NVDA', hand off cleanly to a fresh
	sentinel on the new explorer.exe desktop, and coexist with linda_ncalrpc_host --system."""
	prefix = tmp_path / "explorer-restart-pfx"
	d = tmp_path / "explorer-restart-run"
	d.mkdir()
	statusPath = d / "status.json"
	hooks = _prepareHooksDir(d / "hooks")

	rSetup = _runCli(["--setup-wine", str(prefix), "--json"], env=WINE_ENV_DEFAULTS)
	assert rSetup.returncode == 0, rSetup.stderr

	wineEnv = {**os.environ, **WINE_ENV_DEFAULTS, "WINEPREFIX": str(prefix)}
	host64 = prefix / "drive_c" / "Program Files" / "Linda" / "linda_ncalrpc_host64.exe"
	assert host64.is_file(), host64

	firstProbeOut = d / "first-probe.txt"
	restartProbeOut = d / "restart-probe.txt"
	with _desktopSession(d) as desktop:
		nvda = desktop.startNVDA(
			SESSION_CONFIG,
			env={
				"LINDA_WINE_DISABLE_DISCOVERY": "1",
				"LINDA_TEST_HOOKS_DIR": str(hooks),
				"LINDA_SEAMLESS_STATUS": str(statusPath),
			},
		)
		uiProc: subprocess.Popen | None = None
		gameSentinelProc: subprocess.Popen | None = None
		try:
			_waitForBridgeSession(statusPath, minCount=0, timeout=15.0)
			# 1. Start an interactive app so LindaNcalrpcHost --service exposes wxWindowClassNR/"NVDA".
			uiProc = subprocess.Popen(
				["wine", str(seamlessApps.win32_64)],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
			)
			deadline = time.monotonic() + 30.0
			firstSeen = ""
			while time.monotonic() < deadline:
				firstProbeOut.unlink(missing_ok=True)
				subprocess.run(
					["wine", str(seamlessApps.sentinel_32), str(firstProbeOut)],
					env=wineEnv,
					stdin=subprocess.DEVNULL,
					stdout=subprocess.DEVNULL,
					stderr=subprocess.DEVNULL,
					timeout=20.0,
					check=False,
				)
				if firstProbeOut.is_file():
					firstSeen = firstProbeOut.read_text(encoding="utf-8", errors="replace").strip()
					if firstSeen == "hwnd=1 sr=1":
						break
				time.sleep(0.3)
			assert firstSeen == "hwnd=1 sr=1", f"Initial sentinel probe saw {firstSeen!r}"

			# 2. Simulate Proton replacing explorer.exe mid-startup while launching --system alongside.
			_stopProc(uiProc)
			uiProc = None
			subprocess.run(
				["wine", "taskkill", "/f", "/im", "explorer.exe"],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
				timeout=20.0,
				check=False,
			)
			uiProc = subprocess.Popen(
				["wine", str(seamlessApps.win32_64)],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
			)
			gameSentinelProc = subprocess.Popen(
				["wine", str(host64), "--system"],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
			)

			deadline = time.monotonic() + 30.0
			restartSeen = ""
			while time.monotonic() < deadline:
				restartProbeOut.unlink(missing_ok=True)
				subprocess.run(
					["wine", str(seamlessApps.sentinel_32), str(restartProbeOut)],
					env=wineEnv,
					stdin=subprocess.DEVNULL,
					stdout=subprocess.DEVNULL,
					stderr=subprocess.DEVNULL,
					timeout=20.0,
					check=False,
				)
				if restartProbeOut.is_file():
					restartSeen = restartProbeOut.read_text(encoding="utf-8", errors="replace").strip()
					if restartSeen == "hwnd=1 sr=1":
						break
				time.sleep(0.3)
			assert restartSeen == "hwnd=1 sr=1", f"Post-explorer-restart probe saw {restartSeen!r}"

			_stopProc(uiProc)
			uiProc = None
			_stopProc(gameSentinelProc)
			gameSentinelProc = None
			ws = subprocess.run(
				["wineserver", "-w"],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
				timeout=20.0,
				check=False,
			)
			assert ws.returncode == 0, f"wineserver -w hung or failed: rc={ws.returncode}"
		finally:
			_stopProc(gameSentinelProc)
			_stopProc(uiProc)
			_killWineserver(prefix)
			desktop.close()
			nvda.assertClean()


def test_serviceModeSessionSelectionFallsBackToForegroundSession() -> None:
	"""Verify manager selects active foreground sessions over an idle primary session."""
	import builtins
	import gettext
	from unittest import mock

	if not all(k in builtins.__dict__ for k in ("_", "pgettext", "ngettext", "npgettext")):
		gettext.NullTranslations().install(names=["pgettext", "npgettext", "ngettext"])
	_ensureSourceOnPath()
	from linuxPlatform.wine import manager as wineManager

	origSessions = dict(wineManager._sessions)
	origLastActive = wineManager._lastActiveSessionId
	s1 = mock.Mock(sessionId=1, winePid=0, isClosed=lambda: False)
	s2 = mock.Mock(sessionId=2, winePid=0, isClosed=lambda: False)
	try:
		with wineManager._lock:
			wineManager._sessions.clear()
			wineManager._sessions[1] = wineManager.BridgeSessionState(
				sessionId=1,
				session=s1,
				foregroundActive=False,
				foregroundHwnd=0,
				focusedSnapshot=None,
			)
			wineManager._sessions[2] = wineManager.BridgeSessionState(
				sessionId=2,
				session=s2,
				foregroundActive=True,
				foregroundHwnd=0x400F2,
				focusedSnapshot=None,
			)
			wineManager._lastActiveSessionId = 1

		with mock.patch.object(wineManager.wineServer, "getSessions", return_value=[s1, s2]):
			assert wineManager._selectSessionId() == 2

			with wineManager._lock:
				wineManager._sessions[2].foregroundActive = False
				wineManager._sessions[2].foregroundHwnd = 0
				wineManager._lastActiveSessionId = 1

			with mock.patch.object(
				wineManager,
				"_callSession",
				side_effect=lambda sid, _method, _params: (
					{
						"snapshot": {
							"id": "w:400f2:-4:0",
							"hwnd": 0x400F2,
							"role": "BUTTON",
							"name": "Apply Action",
						}
					}
					if sid == 2
					else {"snapshot": None}
				),
			):
				snap = wineManager.getFocusedSnapshot()
			assert snap is not None and snap["hwnd"] == 0x400F2
			assert wineManager._lastActiveSessionId == 2
	finally:
		with wineManager._lock:
			wineManager._sessions.clear()
			wineManager._sessions.update(origSessions)
			wineManager._lastActiveSessionId = origLastActive


def _waitForForegroundSession(statusPath: Path, *, timeout: float = 30.0) -> dict:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if statusPath.is_file():
			try:
				data = json.loads(statusPath.read_text(encoding="utf-8"))
				for s in data.get("sessions", []):
					if s.get("foregroundHwnd") and s.get("foregroundActive"):
						return s
			except (OSError, json.JSONDecodeError):
				pass
		time.sleep(0.1)
	raise AssertionError(f"Timed out waiting for foreground bridge session in {statusPath}")


def test_serviceModeBridgeTracksForegroundAndSurvivesExplorerRestart(
	tmp_path: Path,
	seamlessApps: SeamlessApps,
) -> None:
	"""Verify LindaWineBridge --service runs a desktop worker on WinSta0\\Default, tracks
	foreground windows across explorer.exe restarts, and coexists cleanly with --system
	(issue #167)."""
	prefix = tmp_path / "svc-bridge-pfx"
	d = tmp_path / "svc-bridge-run"
	d.mkdir()
	statusPath = d / "status.json"
	hooks = _prepareHooksDir(d / "hooks")

	rSetup = _runCli(["--setup-wine", str(prefix), "--json"], env=WINE_ENV_DEFAULTS)
	assert rSetup.returncode == 0, rSetup.stderr

	wineEnv = {**os.environ, **WINE_ENV_DEFAULTS, "WINEPREFIX": str(prefix)}
	rReg = subprocess.run(
		[
			"wine",
			"reg",
			"add",
			r"HKLM\System\CurrentControlSet\Services\LindaWineBridge",
			"/v",
			"Type",
			"/t",
			"REG_DWORD",
			"/d",
			"16",
			"/f",
		],
		env=wineEnv,
		stdin=subprocess.DEVNULL,
		stdout=subprocess.DEVNULL,
		stderr=subprocess.DEVNULL,
		timeout=30.0,
		check=False,
	)
	assert rReg.returncode == 0, f"reg add failed with rc={rReg.returncode}"
	_killWineserver(prefix)

	bridge64 = prefix / "drive_c" / "Program Files" / "Linda" / "linda_wine_bridge64.exe"
	assert bridge64.is_file(), bridge64

	with _desktopSession(d) as desktop:
		nvda = desktop.startNVDA(
			SESSION_CONFIG,
			env={
				"LINDA_WINE_DISABLE_DISCOVERY": "1",
				"LINDA_TEST_HOOKS_DIR": str(hooks),
				"LINDA_SEAMLESS_STATUS": str(statusPath),
			},
		)
		uiProc: subprocess.Popen | None = None
		sysBridgeProc: subprocess.Popen | None = None
		try:
			_waitForBridgeSession(statusPath, minCount=0, timeout=15.0)
			mark = desktop.mark()
			uiProc = subprocess.Popen(
				["wine", str(seamlessApps.win32_64)],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
			)
			_activateWineWindow("Seamless Win32 Demo")
			fgSess = _waitForForegroundSession(statusPath, timeout=30.0)
			assert fgSess["foregroundHwnd"] != 0
			assert fgSess["foregroundActive"] is True
			_waitForSpoken(desktop, "Apply Action", since=mark, timeout=15.0)

			_stopProc(uiProc)
			uiProc = None
			subprocess.run(
				["wine", "taskkill", "/f", "/im", "explorer.exe"],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
				timeout=20.0,
				check=False,
			)
			markRestart = desktop.mark()
			uiProc = subprocess.Popen(
				["wine", str(seamlessApps.win32_64)],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
			)
			sysBridgeProc = subprocess.Popen(
				["wine", str(bridge64), "--system"],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
			)
			_activateWineWindow("Seamless Win32 Demo")
			fgRestart = _waitForForegroundSession(statusPath, timeout=30.0)
			assert fgRestart["foregroundHwnd"] != 0
			assert fgRestart["foregroundActive"] is True
			try:
				_waitForSpoken(desktop, "Apply Action", since=markRestart, timeout=15.0)
				markTab = desktop.mark()
				desktop.press("Tab")
				_waitForSpoken(desktop, "Enable Option", since=markTab, timeout=10.0)
			except AssertionError as err:
				statusDump = statusPath.read_text(encoding="utf-8", errors="replace")
				logTail = nvda.text("nvda.log")[-4000:]
				raise AssertionError(f"{err}\nstatus={statusDump}\nnvda.log tail:\n{logTail}") from err

			_stopProc(uiProc)
			uiProc = None
			_stopProc(sysBridgeProc)
			sysBridgeProc = None
			ws = subprocess.run(
				["wineserver", "-w"],
				env=wineEnv,
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
				timeout=20.0,
				check=False,
			)
			assert ws.returncode == 0, f"wineserver -w hung or failed: rc={ws.returncode}"
		finally:
			_stopProc(sysBridgeProc)
			_stopProc(uiProc)
			_killWineserver(prefix)
			desktop.close()
			nvda.assertClean()


def test_discoveryNonWineCacheSkipsEnvironAndSocketScan(monkeypatch: pytest.MonkeyPatch) -> None:
	"""Verify _nonWineCache skips repeated cmdline/environ reads and empty scans skip socket/X11 queries."""
	_ensureSourceOnPath()
	import types
	from unittest import mock

	from linuxPlatform.wine import discovery

	srv = mock.MagicMock()
	srv.infoPath = "/tmp/unused-bridge.json"
	srv.getSessions.return_value = []
	disc = discovery.WinePrefixDiscovery(srv)

	procData: dict[int, dict[str, object]] = {
		200: {
			"uid": os.getuid(),
			"stat": (b"200 (bash) S 1 200 200 0 -1 4194304 1 0 0 0 0 0 0 0 20 0 1 0 1000 1 1 0"),
			"comm": b"bash\n",
			"exe": "/usr/bin/bash",
			"cmdline": b"/usr/bin/bash\x00",
			"environ": b"HOME=/tmp\x00",
		},
		201: {
			"uid": os.getuid(),
			"stat": (b"201 (python3) S 1 201 201 0 -1 4194304 1 0 0 0 0 0 0 0 20 0 1 0 2000 1 1 0"),
			"comm": b"python3\n",
			"exe": "/usr/bin/python3",
			"cmdline": b"python3\x00helper.exe\x00",
			"environ": b"PATH=/usr/bin\x00",
		},
	}
	readCalls: list[str] = []
	origListdir = os.listdir
	origStat = os.stat

	def fakeListdir(path: object = "/proc") -> list[str]:
		if str(path) == "/proc":
			return [str(p) for p in procData]
		return origListdir(path)  # type: ignore[arg-type]

	def fakeStat(path: object, *args: object, **kwargs: object) -> object:
		parts = str(path).split("/")
		if len(parts) == 3 and parts[1] == "proc" and parts[2].isdigit():
			pid = int(parts[2])
			if pid in procData:
				return types.SimpleNamespace(st_uid=procData[pid]["uid"])
			raise FileNotFoundError(str(path))
		return origStat(path, *args, **kwargs)  # type: ignore[arg-type]

	def fakeReadBytes(path: str) -> bytes | None:
		readCalls.append(path)
		parts = path.split("/")
		if len(parts) == 4 and parts[1] == "proc":
			pid = int(parts[2])
			return procData.get(pid, {}).get(parts[3])  # type: ignore[return-value]
		return None

	def fakeReadLinkSafe(path: str) -> str:
		parts = path.split("/")
		if len(parts) == 4 and parts[1] == "proc":
			pid = int(parts[2])
			return str(procData.get(pid, {}).get(parts[3], ""))
		return ""

	monkeypatch.setattr(os, "listdir", fakeListdir)
	monkeypatch.setattr(os, "stat", fakeStat)
	monkeypatch.setattr(discovery, "_readBytes", fakeReadBytes)
	monkeypatch.setattr(discovery, "_readLinkSafe", fakeReadLinkSafe)

	parseCmdlineSpy = mock.MagicMock(wraps=discovery._parseCmdline)
	parseEnvironSpy = mock.MagicMock(wraps=discovery._parseEnviron)
	monkeypatch.setattr(discovery, "_parseCmdline", parseCmdlineSpy)
	monkeypatch.setattr(discovery, "_parseEnviron", parseEnvironSpy)

	# 1. Initial scan: bash does not need environ; python3 with .exe arg checks environ once.
	assert disc._scanProc() == []
	assert set(disc._nonWineCache) == {200, 201}
	assert "/proc/200/environ" not in readCalls
	assert "/proc/201/environ" in readCalls
	assert parseCmdlineSpy.call_count == 2
	assert parseEnvironSpy.call_count == 1

	# 2. Second scan: cached non-Wine processes skip both cmdline and environ reads/parsing.
	readCalls.clear()
	parseCmdlineSpy.reset_mock()
	parseEnvironSpy.reset_mock()
	assert disc._scanProc() == []
	assert not any(p.endswith(("/cmdline", "/environ")) for p in readCalls)
	assert parseCmdlineSpy.call_count == 0
	assert parseEnvironSpy.call_count == 0

	# 3. Changing (startTime, comm, exe) for cached pid 201 invalidates cache and detects Wine.
	procData[201] = {
		"uid": os.getuid(),
		"stat": (b"201 (wine64) S 1 201 201 0 -1 4194304 1 0 0 0 0 0 0 0 20 0 1 0 2000 1 1 0"),
		"comm": b"wine64\n",
		"exe": "/usr/bin/wine64",
		"cmdline": b"wine64\x00app.exe\x00",
		"environ": b"WINEPREFIX=/tmp/pfx\x00",
	}
	entries = disc._scanProc()
	assert [e.pid for e in entries] == [201]
	assert 201 not in disc._nonWineCache
	assert 200 in disc._nonWineCache

	# 4. Exited PIDs are pruned from _nonWineCache.
	procData.clear()
	assert disc._scanProc() == []
	assert disc._nonWineCache == {}

	# 5. _discoverPrefixes returns [] cleanly without querying sockets or X11 when no Wine is running.
	disc._hasActiveWine = True
	socketSpy = mock.MagicMock(side_effect=AssertionError("_liveWineServerSocketStats should not run"))
	activeWinSpy = mock.MagicMock(side_effect=AssertionError("_activeWindowPid should not run"))
	monkeypatch.setattr(discovery, "_liveWineServerSocketStats", socketSpy)
	monkeypatch.setattr(discovery, "_activeWindowPid", activeWinSpy)
	assert disc._discoverPrefixes() == []
	assert disc._hasActiveWine is False
	socketSpy.assert_not_called()
	activeWinSpy.assert_not_called()


def test_noShimsSurvivesDiscoveryAndWrappedLaunch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
	"""A game with its own Controller Client can keep Linda's DLLs off its search path (#221)."""
	_ensureSourceOnPath()
	from unittest import mock

	from linuxPlatform.wine import discovery, paths, setup

	prefix = tmp_path / "pfx"
	system = prefix / "drive_c" / "windows" / "system32"
	system.mkdir(parents=True)
	(prefix / "system.reg").write_text("#arch=win64\n", encoding="utf-8")
	original = system / "nvdaControllerClient64.dll"
	original.write_bytes(b"third party client")
	monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
	monkeypatch.setenv("WINEPATH", "original")
	assets = paths.resolveWineAssets()
	assert assets is not None
	setup.setupPrefix(prefix, installShims=False, registerServices=False)
	disc = discovery.WinePrefixDiscovery(mock.MagicMock())
	entry = discovery.DiscoveredPrefix(
		str(prefix),
		str(prefix),
		"win64",
		"wine",
		None,
		{},
		hasNonLindaClient=True,
		hasUnmanagedBridge=True,
		hasUnmanagedNcalrpc=True,
	)
	with mock.patch.object(disc, "_discoverPrefixes", return_value=[entry]):
		disc.scanOnce()
	assert list(system.iterdir()) == [original]
	with mock.patch.dict(os.environ):
		with mock.patch.object(os, "execvp", side_effect=SystemExit), pytest.raises(SystemExit):
			setup.wrapWineCommand(["wine"], prefix=prefix)
		assert str(assets.binDir) not in os.environ["WINEPATH"]
	assert list(system.iterdir()) == [original]
	assert original.read_bytes() == b"third party client"
	setup.setupPrefix(prefix, installShims=True, registerServices=False)
	assert (system / "nvdaControllerClient.dll").is_file()
	assert original.read_bytes() == b"third party client"
