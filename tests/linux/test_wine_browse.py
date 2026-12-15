"""End-to-end and unit verification for Wine Browse Mode (Milestone M4: F12 & F13).

Browses a genuine in-proc UIA document under x64 and an MSAA/IA2 one under x86, under both
X11 (marco) and Wayland (sway), plus unit tests for libnvdaVbuf.so stream roundtrips, SHM
path validation and WineBuffer updates.

Run examples:
	LINDA_RIG_WM=marco nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_wine_browse.py
	LINDA_RIG_COMPOSITOR=sway nix develop . -c tests/linux/rig python3 -m pytest -q tests/linux/test_wine_browse.py
"""

from __future__ import annotations

import base64
import json
import os
import signal
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import desktopSession
import harness
import pytest
import webSession
from desktopSession import DesktopSession
from wineRig import (  # noqa: F401
	BROWSE_IA2_DEMO_C,
	WINE_ENV_DEFAULTS,
	_browseSession,
	_compileFixture,
	_DirectWineBridge,
	_ensureSourceOnPath,
	wineBrowseBuild,
	wineBrowsePrefix,
)

STARTUP_TIMEOUT = 60.0
TIMED_SPEECH = {"LINDA_TRANSCRIPT_MODE": "timed", "LINDA_TRANSCRIPT_MS_PER_CHAR": "8"}

WORKSPACE_KEYS_OFF = "[org/mate/marco/global-keybindings]\n" + "".join(
	f"switch-to-workspace-{direction}='disabled'\n" for direction in ("left", "right", "up", "down")
)


def _step(desktop: DesktopSession, key: str, *expected: str, timeout: float = 8.0) -> int:
	mark = desktop.mark()
	desktop.press(key)
	if not expected:
		return mark
	deadline = time.monotonic() + timeout
	while True:
		spoken = desktop.spokenSince(mark)
		joined = "\n".join(spoken)
		pos = 0
		matched = True
		for exp in expected:
			idx = joined.find(exp, pos)
			if idx < 0:
				matched = False
				break
			pos = idx + len(exp)
		if matched:
			return mark
		if time.monotonic() >= deadline:
			raise AssertionError(
				f"NVDA did not speak {list(expected)} in order within {timeout} s; it spoke {spoken}\n"
				f"{desktop.nvda.describe() if desktop.nvda else ''}"
			)
		time.sleep(0.05)


# ---------------------------------------------------------------------------
# C++ UIA Document Fixture
# ---------------------------------------------------------------------------
BROWSE_UIA_DEMO_CPP = r"""
#define UNICODE
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <uiautomation.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>

#ifndef UIA_LandmarkTypePropertyId
#define UIA_LandmarkTypePropertyId 30157
#endif
#ifndef UIA_LocalizedLandmarkTypePropertyId
#define UIA_LocalizedLandmarkTypePropertyId 30158
#endif
#ifndef UIA_HeadingLevelPropertyId
#define UIA_HeadingLevelPropertyId 30173
#endif
#ifndef UIA_LiveSettingPropertyId
#define UIA_LiveSettingPropertyId 30135
#endif
#ifndef UIA_AriaRolePropertyId
#define UIA_AriaRolePropertyId 30101
#endif
#ifndef UIA_AriaPropertiesPropertyId
#define UIA_AriaPropertiesPropertyId 30102
#endif
#ifndef UIA_CustomLandmarkTypeId
#define UIA_CustomLandmarkTypeId 80000
#endif
#ifndef UIA_MainLandmarkTypeId
#define UIA_MainLandmarkTypeId 80002
#endif
#ifndef UIA_NavigationLandmarkTypeId
#define UIA_NavigationLandmarkTypeId 80003
#endif

static HWND g_hwnd = NULL;
static bool g_large_mode = false;
static bool g_mutated = false;

enum class NodeKind {
	Document,
	Heading,
	Landmark,
	Link,
	Group,
	Text,
	Graphic,
	List,
	ListItem,
	Edit,
	CheckBox,
	RadioButton,
	ComboBox,
	Button,
	Application,
	Table,
	Row,
	HeaderCell,
	DataCell,
};

struct DemoNode;
static DemoNode *g_root = nullptr;
static DemoNode *g_live_node = nullptr;
static DemoNode *g_dynamic_parent = nullptr;
static DemoNode *g_focused_node = nullptr;
static DemoNode *g_status_node = nullptr;

class DemoNode final
	: public IRawElementProviderSimple,
	  public IRawElementProviderFragment,
	  public IRawElementProviderFragmentRoot,
	  public IInvokeProvider,
	  public IToggleProvider,
	  public IValueProvider,
	  public IGridProvider,
	  public ITableProvider,
	  public IGridItemProvider,
	  public ITableItemProvider {
public:
	LONG ref_count = 1;
	int id = 0;
	NodeKind kind = NodeKind::Text;
	CONTROLTYPEID control_type = UIA_TextControlTypeId;
	wchar_t name[256] = {};
	wchar_t value[256] = {};
	wchar_t aria_role[64] = {};
	wchar_t aria_props[128] = {};
	int heading_level = 0;
	long landmark_type = 0;
	long live_setting = 0;
	bool focusable = false;
	bool invokable = false;
	bool toggleable = false;
	bool toggled = false;
	bool has_value = false;
	bool is_table = false;
	bool is_cell = false;
	int row_count = 0;
	int col_count = 0;
	int row_idx = 0;
	int col_idx = 0;
	int row_span = 1;
	int col_span = 1;
	int action_tag = 0;
	DemoNode *table_owner = nullptr;
	DemoNode *parent = nullptr;
	size_t sibling_index = 0;
	DemoNode **children = nullptr;
	size_t child_count = 0;
	size_t child_cap = 0;
	DemoNode *col_headers[4] = {};
	size_t col_header_count = 0;
	RECT rect = {20, 20, 400, 60};

	DemoNode(int nid, NodeKind k, CONTROLTYPEID ct, const wchar_t *nm)
		: id(nid), kind(k), control_type(ct) {
		set_name(nm);
	}

	~DemoNode() {
		std::free(children);
	}

	void set_name(const wchar_t *s) {
		if (s) {
			wcsncpy(name, s, 255);
			name[255] = L'\0';
		} else {
			name[0] = L'\0';
		}
	}
	void set_value_str(const wchar_t *s) {
		if (s) {
			wcsncpy(value, s, 255);
			value[255] = L'\0';
		} else {
			value[0] = L'\0';
		}
	}
	void set_aria_role(const wchar_t *s) {
		if (s) {
			wcsncpy(aria_role, s, 63);
			aria_role[63] = L'\0';
		} else {
			aria_role[0] = L'\0';
		}
	}
	void set_aria_props(const wchar_t *s) {
		if (s) {
			wcsncpy(aria_props, s, 127);
			aria_props[127] = L'\0';
		} else {
			aria_props[0] = L'\0';
		}
	}

	void add(DemoNode *child) {
		if (child_count == child_cap) {
			size_t ncap = child_cap ? child_cap * 2 : 16;
			DemoNode **nb = static_cast<DemoNode **>(std::realloc(children, ncap * sizeof(DemoNode *)));
			if (!nb) return;
			children = nb;
			child_cap = ncap;
		}
		child->parent = this;
		child->sibling_index = child_count;
		children[child_count++] = child;
	}

	HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) override {
		if (!ppv) return E_POINTER;
		*ppv = nullptr;
		if (riid == IID_IUnknown || riid == IID_IRawElementProviderSimple) {
			*ppv = static_cast<IRawElementProviderSimple *>(this);
		} else if (riid == IID_IRawElementProviderFragment) {
			*ppv = static_cast<IRawElementProviderFragment *>(this);
		} else if (riid == IID_IRawElementProviderFragmentRoot && kind == NodeKind::Document) {
			*ppv = static_cast<IRawElementProviderFragmentRoot *>(this);
		} else if (riid == IID_IInvokeProvider && invokable) {
			*ppv = static_cast<IInvokeProvider *>(this);
		} else if (riid == IID_IToggleProvider && toggleable) {
			*ppv = static_cast<IToggleProvider *>(this);
		} else if (riid == IID_IValueProvider && has_value) {
			*ppv = static_cast<IValueProvider *>(this);
		} else if (riid == IID_IGridProvider && is_table) {
			*ppv = static_cast<IGridProvider *>(this);
		} else if (riid == IID_ITableProvider && is_table) {
			*ppv = static_cast<ITableProvider *>(this);
		} else if (riid == IID_IGridItemProvider && is_cell) {
			*ppv = static_cast<IGridItemProvider *>(this);
		} else if (riid == IID_ITableItemProvider && is_cell) {
			*ppv = static_cast<ITableItemProvider *>(this);
		} else {
			return E_NOINTERFACE;
		}
		AddRef();
		return S_OK;
	}
	ULONG STDMETHODCALLTYPE AddRef() override { return static_cast<ULONG>(InterlockedIncrement(&ref_count)); }
	ULONG STDMETHODCALLTYPE Release() override {
		ULONG c = static_cast<ULONG>(InterlockedDecrement(&ref_count));
		if (c == 0) delete this;
		return c;
	}

	HRESULT STDMETHODCALLTYPE get_ProviderOptions(ProviderOptions *pRet) override {
		if (!pRet) return E_POINTER;
		*pRet = ProviderOptions_ServerSideProvider;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetPatternProvider(PATTERNID pid, IUnknown **ppRet) override {
		if (!ppRet) return E_POINTER;
		*ppRet = nullptr;
		if (pid == UIA_InvokePatternId && invokable) {
			*ppRet = static_cast<IInvokeProvider *>(this);
			AddRef();
			return S_OK;
		}
		if (pid == UIA_TogglePatternId && toggleable) {
			*ppRet = static_cast<IToggleProvider *>(this);
			AddRef();
			return S_OK;
		}
		if (pid == UIA_ValuePatternId && has_value) {
			*ppRet = static_cast<IValueProvider *>(this);
			AddRef();
			return S_OK;
		}
		if (pid == UIA_GridPatternId && is_table) {
			*ppRet = static_cast<IGridProvider *>(this);
			AddRef();
			return S_OK;
		}
		if (pid == UIA_TablePatternId && is_table) {
			*ppRet = static_cast<ITableProvider *>(this);
			AddRef();
			return S_OK;
		}
		if (pid == UIA_GridItemPatternId && is_cell) {
			*ppRet = static_cast<IGridItemProvider *>(this);
			AddRef();
			return S_OK;
		}
		if (pid == UIA_TableItemPatternId && is_cell) {
			*ppRet = static_cast<ITableItemProvider *>(this);
			AddRef();
			return S_OK;
		}
		return S_OK;
	}

	HRESULT STDMETHODCALLTYPE GetPropertyValue(PROPERTYID pid, VARIANT *pRet) override {
		if (!pRet) return E_POINTER;
		VariantInit(pRet);
		if (pid == UIA_ControlTypePropertyId) {
			pRet->vt = VT_I4;
			pRet->lVal = control_type;
		} else if (pid == UIA_NamePropertyId && name[0]) {
			pRet->vt = VT_BSTR;
			pRet->bstrVal = SysAllocString(name);
		} else if (pid == UIA_AriaRolePropertyId && aria_role[0]) {
			pRet->vt = VT_BSTR;
			pRet->bstrVal = SysAllocString(aria_role);
		} else if (pid == UIA_AriaPropertiesPropertyId && aria_props[0]) {
			pRet->vt = VT_BSTR;
			pRet->bstrVal = SysAllocString(aria_props);
		} else if (pid == UIA_HeadingLevelPropertyId && heading_level > 0) {
			pRet->vt = VT_I4;
			pRet->lVal = 80050 + heading_level;
		} else if (pid == UIA_LandmarkTypePropertyId && landmark_type != 0) {
			pRet->vt = VT_I4;
			pRet->lVal = landmark_type;
		} else if (pid == UIA_LiveSettingPropertyId && live_setting != 0) {
			pRet->vt = VT_I4;
			pRet->lVal = live_setting;
		} else if (pid == UIA_IsKeyboardFocusablePropertyId) {
			pRet->vt = VT_BOOL;
			pRet->boolVal = focusable ? VARIANT_TRUE : VARIANT_FALSE;
		} else if (pid == UIA_HasKeyboardFocusPropertyId) {
			pRet->vt = VT_BOOL;
			pRet->boolVal = (g_focused_node == this) ? VARIANT_TRUE : VARIANT_FALSE;
		} else if (pid == UIA_IsContentElementPropertyId || pid == UIA_IsControlElementPropertyId) {
			pRet->vt = VT_BOOL;
			pRet->boolVal = VARIANT_TRUE;
		} else if (pid == UIA_AutomationIdPropertyId) {
			wchar_t buf[32];
			_snwprintf(buf, 32, L"node_%d", id);
			pRet->vt = VT_BSTR;
			pRet->bstrVal = SysAllocString(buf);
		}
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_HostRawElementProvider(IRawElementProviderSimple **ppRet) override {
		if (!ppRet) return E_POINTER;
		*ppRet = nullptr;
		if (kind == NodeKind::Document && g_hwnd) {
			return UiaHostProviderFromHwnd(g_hwnd, ppRet);
		}
		return S_OK;
	}

	HRESULT STDMETHODCALLTYPE Navigate(NavigateDirection dir, IRawElementProviderFragment **ppRet) override {
		if (!ppRet) return E_POINTER;
		*ppRet = nullptr;
		DemoNode *res = nullptr;
		if (dir == NavigateDirection_Parent) {
			res = parent;
		} else if (dir == NavigateDirection_FirstChild && child_count > 0) {
			res = children[0];
		} else if (dir == NavigateDirection_LastChild && child_count > 0) {
			res = children[child_count - 1];
		} else if (parent && dir == NavigateDirection_NextSibling) {
			if (sibling_index + 1 < parent->child_count) {
				res = parent->children[sibling_index + 1];
			}
		} else if (parent && dir == NavigateDirection_PreviousSibling) {
			if (sibling_index > 0 && sibling_index - 1 < parent->child_count) {
				res = parent->children[sibling_index - 1];
			}
		}
		if (res) {
			*ppRet = static_cast<IRawElementProviderFragment *>(res);
			res->AddRef();
		}
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetRuntimeId(SAFEARRAY **ppRet) override {
		if (!ppRet) return E_POINTER;
		*ppRet = nullptr;
		if (kind == NodeKind::Document) return S_OK;
		SAFEARRAY *sa = SafeArrayCreateVector(VT_I4, 0, 2);
		if (!sa) return E_OUTOFMEMORY;
		LONG idx = 0;
		int v0 = UiaAppendRuntimeId;
		SafeArrayPutElement(sa, &idx, &v0);
		idx = 1;
		SafeArrayPutElement(sa, &idx, &id);
		*ppRet = sa;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_BoundingRectangle(UiaRect *pRet) override {
		if (!pRet) return E_POINTER;
		RECT r = rect;
		if (g_hwnd) MapWindowPoints(g_hwnd, nullptr, reinterpret_cast<POINT *>(&r), 2);
		pRet->left = r.left;
		pRet->top = r.top;
		pRet->width = r.right - r.left;
		pRet->height = r.bottom - r.top;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetEmbeddedFragmentRoots(SAFEARRAY **ppRet) override {
		if (ppRet) *ppRet = nullptr;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE SetFocus() override {
		g_focused_node = this;
		if (g_hwnd) ::SetFocus(g_hwnd);
		UiaRaiseAutomationEvent(static_cast<IRawElementProviderSimple *>(this), UIA_AutomationFocusChangedEventId);
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_FragmentRoot(IRawElementProviderFragmentRoot **ppRet) override {
		if (!ppRet) return E_POINTER;
		*ppRet = static_cast<IRawElementProviderFragmentRoot *>(g_root);
		if (g_root) g_root->AddRef();
		return S_OK;
	}

	HRESULT STDMETHODCALLTYPE ElementProviderFromPoint(double, double, IRawElementProviderFragment **ppRet) override {
		if (!ppRet) return E_POINTER;
		*ppRet = static_cast<IRawElementProviderFragment *>(this);
		AddRef();
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetFocus(IRawElementProviderFragment **ppRet) override {
		if (!ppRet) return E_POINTER;
		DemoNode *f = g_focused_node ? g_focused_node : g_root;
		*ppRet = static_cast<IRawElementProviderFragment *>(f);
		if (f) f->AddRef();
		return S_OK;
	}

	HRESULT STDMETHODCALLTYPE Invoke() override {
		if (action_tag == 1 && g_status_node) {
			g_status_node->set_name(L"Link activated");
			UiaRaiseAutomationEvent(
				static_cast<IRawElementProviderSimple *>(g_status_node), UIA_LiveRegionChangedEventId
			);
		} else if (action_tag == 2 && !g_mutated && g_dynamic_parent) {
			g_mutated = true;
			if (g_status_node) {
				g_status_node->set_name(L"Form submitted");
			}
			DemoNode *dh = new DemoNode(900, NodeKind::Heading, UIA_TextControlTypeId, L"Dynamic Heading");
			dh->heading_level = 2;
			g_dynamic_parent->add(dh);
			UiaRaiseStructureChangedEvent(
				static_cast<IRawElementProviderSimple *>(g_dynamic_parent),
				StructureChangeType_ChildrenInvalidated,
				nullptr,
				0
			);
		}
		return S_OK;
	}

	HRESULT STDMETHODCALLTYPE Toggle() override {
		toggled = !toggled;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_ToggleState(ToggleState *pRet) override {
		if (!pRet) return E_POINTER;
		*pRet = toggled ? ToggleState_On : ToggleState_Off;
		return S_OK;
	}

	HRESULT STDMETHODCALLTYPE SetValue(LPCWSTR val) override {
		set_value_str(val ? val : L"");
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_Value(BSTR *pRet) override {
		if (!pRet) return E_POINTER;
		*pRet = SysAllocString(value);
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_IsReadOnly(BOOL *pRet) override {
		if (!pRet) return E_POINTER;
		*pRet = FALSE;
		return S_OK;
	}

	HRESULT STDMETHODCALLTYPE GetItem(int row, int col, IRawElementProviderSimple **ppRet) override {
		if (!ppRet) return E_POINTER;
		*ppRet = nullptr;
		if (row >= 0 && static_cast<size_t>(row) < child_count) {
			DemoNode *rnode = children[static_cast<size_t>(row)];
			if (col >= 0 && static_cast<size_t>(col) < rnode->child_count) {
				DemoNode *cnode = rnode->children[static_cast<size_t>(col)];
				*ppRet = static_cast<IRawElementProviderSimple *>(cnode);
				cnode->AddRef();
			}
		}
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_RowCount(int *pRet) override {
		if (pRet) *pRet = row_count;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_ColumnCount(int *pRet) override {
		if (pRet) *pRet = col_count;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetRowHeaders(SAFEARRAY **ppRet) override {
		if (ppRet) *ppRet = nullptr;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetColumnHeaders(SAFEARRAY **ppRet) override {
		if (!ppRet) return E_POINTER;
		*ppRet = nullptr;
		if (child_count == 0) return S_OK;
		DemoNode *hdr = children[0];
		SAFEARRAY *sa = SafeArrayCreateVector(VT_UNKNOWN, 0, static_cast<ULONG>(hdr->child_count));
		for (LONG i = 0; i < static_cast<LONG>(hdr->child_count); ++i) {
			IUnknown *unk = static_cast<IRawElementProviderSimple *>(hdr->children[static_cast<size_t>(i)]);
			SafeArrayPutElement(sa, &i, unk);
		}
		*ppRet = sa;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_RowOrColumnMajor(RowOrColumnMajor *pRet) override {
		if (pRet) *pRet = RowOrColumnMajor_RowMajor;
		return S_OK;
	}

	HRESULT STDMETHODCALLTYPE get_Row(int *pRet) override {
		if (pRet) *pRet = row_idx;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_Column(int *pRet) override {
		if (pRet) *pRet = col_idx;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_RowSpan(int *pRet) override {
		if (pRet) *pRet = row_span;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_ColumnSpan(int *pRet) override {
		if (pRet) *pRet = col_span;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_ContainingGrid(IRawElementProviderSimple **ppRet) override {
		if (!ppRet) return E_POINTER;
		*ppRet = static_cast<IRawElementProviderSimple *>(table_owner);
		if (table_owner) table_owner->AddRef();
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetRowHeaderItems(SAFEARRAY **ppRet) override {
		if (ppRet) *ppRet = nullptr;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetColumnHeaderItems(SAFEARRAY **ppRet) override {
		if (!ppRet) return E_POINTER;
		*ppRet = nullptr;
		if (col_header_count == 0) return S_OK;
		SAFEARRAY *sa = SafeArrayCreateVector(VT_UNKNOWN, 0, static_cast<ULONG>(col_header_count));
		for (LONG i = 0; i < static_cast<LONG>(col_header_count); ++i) {
			IUnknown *unk = static_cast<IRawElementProviderSimple *>(col_headers[static_cast<size_t>(i)]);
			SafeArrayPutElement(sa, &i, unk);
		}
		*ppRet = sa;
		return S_OK;
	}
};

static void build_tree() {
	int nid = 1;
	g_root = new DemoNode(nid++, NodeKind::Document, UIA_DocumentControlTypeId, L"Wine Browse UIA Demo");
	g_root->focusable = true;
	g_focused_node = g_root;

	DemoNode *h1 = new DemoNode(nid++, NodeKind::Heading, UIA_TextControlTypeId, L"Main Heading");
	h1->heading_level = 1;
	g_root->add(h1);

	DemoNode *h2 = new DemoNode(nid++, NodeKind::Heading, UIA_TextControlTypeId, L"Sub Heading");
	h2->heading_level = 2;
	g_root->add(h2);

	for (int lvl = 3; lvl <= 6; ++lvl) {
		wchar_t hbuf[32];
		_snwprintf(hbuf, 32, L"Level %d Heading", lvl);
		DemoNode *hl = new DemoNode(nid++, NodeKind::Heading, UIA_TextControlTypeId, hbuf);
		hl->heading_level = lvl;
		g_root->add(hl);
	}

	DemoNode *nav = new DemoNode(nid++, NodeKind::Landmark, UIA_GroupControlTypeId, L"Main Nav");
	nav->landmark_type = UIA_NavigationLandmarkTypeId;
	nav->set_aria_role(L"navigation");
	DemoNode *lnk1 = new DemoNode(nid++, NodeKind::Link, UIA_HyperlinkControlTypeId, L"Example Link");
	lnk1->focusable = true;
	lnk1->invokable = true;
	lnk1->action_tag = 1;
	nav->add(lnk1);
	DemoNode *lnk2 = new DemoNode(nid++, NodeKind::Link, UIA_HyperlinkControlTypeId, L"Visited Link");
	lnk2->focusable = true;
	lnk2->set_aria_props(L"visited=true");
	nav->add(lnk2);
	g_root->add(nav);

	DemoNode *main_lm = new DemoNode(nid++, NodeKind::Landmark, UIA_GroupControlTypeId, L"Article Main");
	main_lm->landmark_type = UIA_MainLandmarkTypeId;
	main_lm->set_aria_role(L"main");
	g_dynamic_parent = main_lm;

	DemoNode *box = new DemoNode(nid++, NodeKind::Group, UIA_GroupControlTypeId, L"Content Box");
	box->set_aria_role(L"group");
	DemoNode *bq = new DemoNode(nid++, NodeKind::Group, UIA_GroupControlTypeId, L"");
	bq->set_aria_role(L"blockquote");
	bq->add(new DemoNode(nid++, NodeKind::Text, UIA_TextControlTypeId, L"Quoted wisdom from the document."));
	box->add(bq);
	box->add(new DemoNode(
		nid++,
		NodeKind::Text,
		UIA_TextControlTypeId,
		L"This paragraph has more than thirty characters of plain text without any links inside it."
	));
	main_lm->add(box);

	main_lm->add(new DemoNode(nid++, NodeKind::Graphic, UIA_ImageControlTypeId, L"Demo Logo"));

	DemoNode *lst = new DemoNode(nid++, NodeKind::List, UIA_ListControlTypeId, L"Demo List");
	lst->add(new DemoNode(nid++, NodeKind::ListItem, UIA_ListItemControlTypeId, L"First item"));
	lst->add(new DemoNode(nid++, NodeKind::ListItem, UIA_ListItemControlTypeId, L"Second item"));
	main_lm->add(lst);
	DemoNode *lnk3 = new DemoNode(nid++, NodeKind::Link, UIA_HyperlinkControlTypeId, L"Footer Link");
	lnk3->focusable = true;
	main_lm->add(lnk3);
	g_root->add(main_lm);

	DemoNode *form = new DemoNode(nid++, NodeKind::Group, UIA_GroupControlTypeId, L"Demo Form");
	form->set_aria_role(L"form");
	DemoNode *edt = new DemoNode(nid++, NodeKind::Edit, UIA_EditControlTypeId, L"Username");
	edt->focusable = true;
	edt->has_value = true;
	form->add(edt);

	DemoNode *chk = new DemoNode(nid++, NodeKind::CheckBox, UIA_CheckBoxControlTypeId, L"Subscribe");
	chk->focusable = true;
	chk->toggleable = true;
	form->add(chk);

	DemoNode *rad = new DemoNode(nid++, NodeKind::RadioButton, UIA_RadioButtonControlTypeId, L"Option A");
	rad->focusable = true;
	rad->set_aria_role(L"radio");
	form->add(rad);

	DemoNode *cmb = new DemoNode(nid++, NodeKind::ComboBox, UIA_ComboBoxControlTypeId, L"Color");
	cmb->focusable = true;
	cmb->has_value = true;
	cmb->set_value_str(L"Blue");
	form->add(cmb);

	DemoNode *btn = new DemoNode(nid++, NodeKind::Button, UIA_ButtonControlTypeId, L"Submit Form");
	btn->focusable = true;
	btn->invokable = true;
	btn->action_tag = 2;
	form->add(btn);

	DemoNode *app = new DemoNode(nid++, NodeKind::Application, UIA_CustomControlTypeId, L"Embedded Widget");
	app->set_aria_role(L"application");
	app->focusable = true;
	form->add(app);
	g_root->add(form);

	/* 3x3 Data Table */
	DemoNode *tbl = new DemoNode(nid++, NodeKind::Table, UIA_TableControlTypeId, L"Rooms");
	tbl->is_table = true;
	tbl->row_count = 3;
	tbl->col_count = 3;
	const wchar_t *headers[3] = {L"Room", L"Monday", L"Tuesday"};
	DemoNode *r0 = new DemoNode(nid++, NodeKind::Row, UIA_CustomControlTypeId, L"");
	for (int c = 0; c < 3; ++c) {
		DemoNode *hc = new DemoNode(nid++, NodeKind::HeaderCell, UIA_HeaderItemControlTypeId, headers[c]);
		hc->is_cell = true;
		hc->table_owner = tbl;
		hc->row_idx = 0;
		hc->col_idx = c;
		r0->add(hc);
	}
	tbl->add(r0);

	const wchar_t *row1[3] = {L"Kitchen", L"Clean", L"Cook"};
	DemoNode *r1 = new DemoNode(nid++, NodeKind::Row, UIA_CustomControlTypeId, L"");
	for (int c = 0; c < 3; ++c) {
		DemoNode *dc = new DemoNode(nid++, NodeKind::DataCell, UIA_DataItemControlTypeId, row1[c]);
		dc->is_cell = true;
		dc->table_owner = tbl;
		dc->row_idx = 1;
		dc->col_idx = c;
		dc->col_headers[0] = r0->children[static_cast<size_t>(c)];
		dc->col_header_count = 1;
		r1->add(dc);
	}
	tbl->add(r1);

	DemoNode *r2 = new DemoNode(nid++, NodeKind::Row, UIA_CustomControlTypeId, L"");
	DemoNode *r2c0 = new DemoNode(nid++, NodeKind::DataCell, UIA_DataItemControlTypeId, L"Hall");
	r2c0->is_cell = true;
	r2c0->table_owner = tbl;
	r2c0->row_idx = 2;
	r2c0->col_idx = 0;
	r2c0->col_headers[0] = r0->children[0];
	r2c0->col_header_count = 1;
	r2->add(r2c0);

	DemoNode *r2c1 = new DemoNode(nid++, NodeKind::DataCell, UIA_DataItemControlTypeId, L"Paint all week");
	r2c1->is_cell = true;
	r2c1->table_owner = tbl;
	r2c1->row_idx = 2;
	r2c1->col_idx = 1;
	r2c1->col_span = 2;
	r2c1->col_headers[0] = r0->children[1];
	r2c1->col_headers[1] = r0->children[2];
	r2c1->col_header_count = 2;
	r2->add(r2c1);
	tbl->add(r2);
	g_root->add(tbl);

	/* 1x2 Layout Table (skipped by t) */
	DemoNode *ltbl = new DemoNode(nid++, NodeKind::Table, UIA_TableControlTypeId, L"Layout");
	ltbl->is_table = true;
	ltbl->set_aria_role(L"presentation");
	ltbl->row_count = 1;
	ltbl->col_count = 2;
	DemoNode *lr0 = new DemoNode(nid++, NodeKind::Row, UIA_CustomControlTypeId, L"");
	DemoNode *lc0 = new DemoNode(nid++, NodeKind::DataCell, UIA_DataItemControlTypeId, L"Layout Left");
	lc0->is_cell = true;
	lc0->table_owner = ltbl;
	lc0->row_idx = 0;
	lc0->col_idx = 0;
	DemoNode *lc1 = new DemoNode(nid++, NodeKind::DataCell, UIA_DataItemControlTypeId, L"Layout Right");
	lc1->is_cell = true;
	lc1->table_owner = ltbl;
	lc1->row_idx = 0;
	lc1->col_idx = 1;
	lr0->add(lc0);
	lr0->add(lc1);
	ltbl->add(lr0);
	g_root->add(ltbl);

	g_status_node = new DemoNode(nid++, NodeKind::Text, UIA_TextControlTypeId, L"Ready");
	g_status_node->live_setting = 1;
	g_root->add(g_status_node);

	g_live_node = new DemoNode(nid++, NodeKind::Text, UIA_TextControlTypeId, L"");
	g_live_node->live_setting = 1;
	g_root->add(g_live_node);

	if (g_large_mode) {
		for (int i = 0; i < 1800; ++i) {
			wchar_t lbuf[160];
			_snwprintf(
				lbuf,
				160,
				L"Large item #%d padding text for Wine browse mode SHM transfer verification over 256 KiB.",
				i + 1
			);
			g_root->add(new DemoNode(nid++, NodeKind::Text, UIA_TextControlTypeId, lbuf));
		}
	}
}

static LRESULT CALLBACK wnd_proc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
	if (msg == WM_GETOBJECT && static_cast<LONG>(lParam) == UiaRootObjectId && g_root) {
		return UiaReturnRawElementProvider(hwnd, wParam, lParam, static_cast<IRawElementProviderSimple *>(g_root));
	}
	if (msg == WM_SETFOCUS) {
		if (g_root) {
			UiaRaiseAutomationEvent(
				static_cast<IRawElementProviderSimple *>(g_focused_node ? g_focused_node : g_root),
				UIA_AutomationFocusChangedEventId
			);
		}
		return 0;
	}
	if (msg == WM_KEYDOWN || msg == WM_SYSKEYDOWN) {
		if (wParam == VK_F9 && g_live_node) {
			g_live_node->set_name(L"Live update ready");
			UiaRaiseAutomationEvent(
				static_cast<IRawElementProviderSimple *>(g_live_node), UIA_LiveRegionChangedEventId
			);
			return 0;
		}
		if (wParam == VK_F10 && !g_mutated && g_dynamic_parent) {
			g_mutated = true;
			DemoNode *dh = new DemoNode(901, NodeKind::Heading, UIA_TextControlTypeId, L"Dynamic Heading");
			dh->heading_level = 2;
			g_dynamic_parent->add(dh);
			UiaRaiseStructureChangedEvent(
				static_cast<IRawElementProviderSimple *>(g_dynamic_parent),
				StructureChangeType_ChildrenInvalidated,
				nullptr,
				0
			);
			return 0;
		}
	}
	if (msg == WM_CHAR && g_focused_node && g_focused_node->has_value) {
		wchar_t ch = static_cast<wchar_t>(wParam);
		if (ch >= 32) {
			size_t len = wcslen(g_focused_node->value);
			if (len + 1 < 255) {
				g_focused_node->value[len] = ch;
				g_focused_node->value[len + 1] = L'\0';
			}
		}
		return 0;
	}
	if (msg == WM_DESTROY) {
		PostQuitMessage(0);
		return 0;
	}
	return DefWindowProcW(hwnd, msg, wParam, lParam);
}

int WINAPI wWinMain(HINSTANCE hInst, HINSTANCE, LPWSTR lpCmdLine, int nCmdShow) {
	if (lpCmdLine && wcsstr(lpCmdLine, L"--large") != nullptr) {
		g_large_mode = true;
	}
	CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
	build_tree();

	WNDCLASSEXW wc = {};
	wc.cbSize = sizeof(wc);
	wc.lpfnWndProc = wnd_proc;
	wc.hInstance = hInst;
	wc.lpszClassName = L"LindaBrowseUiaDemo";
	RegisterClassExW(&wc);

	g_hwnd = CreateWindowExW(
		0,
		L"LindaBrowseUiaDemo",
		L"Wine Browse UIA Demo Window",
		WS_OVERLAPPEDWINDOW,
		40,
		40,
		720,
		520,
		nullptr,
		nullptr,
		hInst,
		nullptr
	);
	ShowWindow(g_hwnd, nCmdShow);
	UpdateWindow(g_hwnd);

	MSG msg;
	while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
		TranslateMessage(&msg);
		DispatchMessageW(&msg);
	}
	CoUninitialize();
	return 0;
}
"""


DRIVER_PLUGIN = r"""
import json
import os
from threading import Thread
import globalPluginHandler
import api
import config
from linuxPlatform.wine import manager as wineManager


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def __init__(self):
		super().__init__()
		self._cmdPath = os.environ["LINDA_WINE_TEST_CMD"]
		self._replyPath = os.environ["LINDA_WINE_TEST_REPLY"]
		self._stop = False
		self._t = Thread(target=self._loop, daemon=True)
		self._t.start()

	def terminate(self):
		self._stop = True
		super().terminate()

	def _loop(self):
		import time
		lastSeq = 0
		while not self._stop:
			if os.path.isfile(self._cmdPath):
				try:
					req = json.loads(open(self._cmdPath, encoding="utf-8").read())
				except Exception:
					time.sleep(0.05)
					continue
				seq = int(req.get("seq") or 0)
				if seq > lastSeq:
					lastSeq = seq
					res = self._handle(req)
					tmp = self._replyPath + ".tmp"
					with open(tmp, "w", encoding="utf-8") as f:
						json.dump({"seq": seq, **res}, f)
					os.replace(tmp, self._replyPath)
			time.sleep(0.05)

	def _handle(self, req):
		op = req.get("op")
		if op == "getBufferInfo":
			focus = api.getFocusObject()
			ti = getattr(focus, "treeInterceptor", None)
			if ti is None:
				return {"ok": True, "hasBuffer": False}
			return {
				"ok": True,
				"hasBuffer": True,
				"className": ti.__class__.__name__,
				"isReady": bool(getattr(ti, "isReady", False)),
				"backend": getattr(ti, "_backend", None),
				"passThrough": bool(getattr(ti, "passThrough", False)),
				"docHandle": getattr(ti, "_docHandle", None),
				"text": ti.makeTextInfo("all").text if getattr(ti, "isReady", False) else "",
			}
		if op == "setConfig":
			sec = req["section"]
			key = req["key"]
			val = req["value"]
			config.conf[sec][key] = val
			return {"ok": True}
		if op == "getWineSessions":
			return {"ok": True, "hasActive": bool(wineManager.hasActiveSessions())}
		return {"ok": False, "error": f"Unknown op {op}"}
"""


@pytest.fixture(scope="module")
def browseFixtures(tmp_path_factory: pytest.TempPathFactory) -> dict[tuple[str, str], Path]:
	outDir = tmp_path_factory.mktemp("wine-browse-fixtures")
	bins: dict[tuple[str, str], Path] = {}
	# The UIA document runs under x64 and the IA2 one under x86, so each architecture is browsed.
	bins[("uia", "x64")] = _compileFixture(
		BROWSE_UIA_DEMO_CPP,
		outDir / "browse_uia_demo64.exe",
		"x64",
		cpp=True,
		extraLibs=[
			"-luuid",
			"-lole32",
			"-loleaut32",
			"-luiautomationcore",
			"-luser32",
			"-lgdi32",
		],
	)
	bins[("ia2", "x86")] = _compileFixture(
		BROWSE_IA2_DEMO_C,
		outDir / "browse_ia2_demo32.exe",
		"x86",
		cpp=False,
	)
	return bins


@pytest.fixture(scope="module")
def marcoWorkspaceKeysOff(tmp_path_factory: pytest.TempPathFactory) -> Iterator[bool]:
	"""On X11 marco, ensure Ctrl+Alt+Arrows is unbound so table navigation reaches Linda."""
	if os.environ.get("LINDA_RIG_SESSION") == "wayland":
		yield True
		return
	if not desktopSession.windowManagerIsRunning():
		yield False
		return
	cfgDir = tmp_path_factory.mktemp("marco-workspace-off")
	keyfile = cfgDir / "glib-2.0" / "settings" / "keyfile"
	keyfile.parent.mkdir(parents=True)
	keyfile.write_text(WORKSPACE_KEYS_OFF, encoding="utf-8")
	wmProc = subprocess.Popen(
		["marco", "--replace", "--no-force-fullscreen"],
		stdout=subprocess.DEVNULL,
		stderr=subprocess.DEVNULL,
		env=dict(os.environ, GSETTINGS_BACKEND="keyfile", XDG_CONFIG_HOME=str(cfgDir)),
	)
	time.sleep(0.6)
	try:
		yield wmProc.poll() is None
	finally:
		if wmProc.poll() is None:
			wmProc.terminate()
			try:
				wmProc.wait(timeout=3)
			except subprocess.TimeoutExpired:
				wmProc.kill()


class _BrowseRigHarness:
	def __init__(
		self,
		desktop: DesktopSession,
		directory: Path,
		prefix: Path,
		buildDir: Path,
		*,
		extraEnv: dict[str, str] | None = None,
	) -> None:
		self.desktop = desktop
		self.directory = directory
		self.prefix = prefix
		self.buildDir = buildDir
		self.infoFile = directory / "wine-bridge.json"
		self.cmdFile = directory / "driver-cmd.json"
		self.replyFile = directory / "driver-reply.json"
		self._seq = 0
		self._procs: list[subprocess.Popen[str]] = []

		hooks = directory / "hooks"
		(hooks / "globalPlugins").mkdir(parents=True)
		(hooks / "synthDrivers").symlink_to(harness.HERE / "synthDrivers")
		(hooks / "globalPlugins" / "wineBrowseDriver.py").write_text(DRIVER_PLUGIN, encoding="utf-8")

		env = {
			"LINDA_TEST_HOOKS_DIR": str(hooks),
			"LINDA_WINE_BRIDGE_INFO": str(self.infoFile),
			"LINDA_WINE_TEST_CMD": str(self.cmdFile),
			"LINDA_WINE_TEST_REPLY": str(self.replyFile),
		}
		if desktop.standIn is not None:
			env["LINDA_TEST_KEYD_SOCKET"] = desktop.standIn.path
			env["XKB_DEFAULT_LAYOUT"] = "pl"
		if extraEnv:
			env.update(extraEnv)
		self.launch = desktop.startNVDA(webSession.BROWSE_CONFIG, env=env)
		deadline = time.monotonic() + STARTUP_TIMEOUT
		while not self.infoFile.is_file():
			assert time.monotonic() < deadline, "Linda did not write wine-bridge.json"
			time.sleep(0.05)
		if desktop.standIn is not None:
			desktop.standIn.waitFor(lambda: desktop.standIn.capturing, 10.0)

	def spawnWine(self, exe: Path, *args: str) -> subprocess.Popen[str]:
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

	def startBridge(self) -> subprocess.Popen[str]:
		return self.spawnWine(self.buildDir / "bin" / "linda_wine_bridge64.exe")

	def query(self, op: str, **kwargs: Any) -> dict[str, Any]:
		self._seq += 1
		seq = self._seq
		payload = {"seq": seq, "op": op, **kwargs}
		tmp = self.cmdFile.with_suffix(".tmp")
		tmp.write_text(json.dumps(payload), encoding="utf-8")
		os.replace(tmp, self.cmdFile)
		deadline = time.monotonic() + 10.0
		while time.monotonic() < deadline:
			if self.replyFile.is_file():
				try:
					rep = json.loads(self.replyFile.read_text(encoding="utf-8"))
					if rep.get("seq") == seq:
						assert rep.get("ok"), f"driver op {op} failed: {rep}"
						return rep
				except json.JSONDecodeError:
					pass
			time.sleep(0.05)
		raise AssertionError(f"Timed out waiting for driver op {op}")

	def waitForBuffer(self, timeout: float = 20.0) -> dict[str, Any]:
		deadline = time.monotonic() + timeout
		lastInfo: dict[str, Any] = {}
		while time.monotonic() < deadline:
			lastInfo = self.query("getBufferInfo")
			if lastInfo.get("hasBuffer") and lastInfo.get("isReady"):
				if self.desktop.standIn is not None:
					while time.monotonic() < deadline:
						if "Keys captured for browse mode" in self.launch.text("nvda.log"):
							break
						time.sleep(0.05)
				time.sleep(0.35)
				return lastInfo
			time.sleep(0.1)
		raise AssertionError(
			f"Timed out waiting for ready WineBuffer (lastInfo={lastInfo!r})\n{self.launch.describe()}"
		)

	def close(self) -> None:
		for p in self._procs:
			if p.poll() is None:
				p.terminate()
				try:
					p.wait(timeout=4)
				except subprocess.TimeoutExpired:
					p.send_signal(signal.SIGKILL)
					p.wait()

	def finishClean(self) -> None:
		self.close()
		self.desktop.close()
		self.launch.assertClean()


# ---------------------------------------------------------------------------
# Unit Tests (no desktop session needed)
# ---------------------------------------------------------------------------


def test_vbuf_stream_roundtrip_with_vbuf_lib() -> None:
	_ensureSourceOnPath()
	webSession.requireBrowseLibraries()
	from linuxPlatform import vbufLib
	from linuxPlatform.wine.vbuf import WineStream

	initial = ("C1,1,1,2;4:role2:524:name3:DocC1,2,1,2;4:role2:405:level1:1T15:Initial Heading0;EE").encode(
		"utf-16-le"
	)
	handle = vbufLib.create()
	assert handle
	try:
		vbufLib.build(handle, WineStream(initial))
		lib = vbufLib.lib()
		assert lib.VBuf_getTextLength(handle) == len("Initial Heading")
		anchor = vbufLib.anchor(handle, 8)
		assert anchor is not None

		updateBytes = ("S1,2;C1,2,1,2;4:role2:405:level1:1T15:Updated Heading0;E").encode("utf-16-le")
		stream = WineStream(updateBytes)
		assert vbufLib.update(handle, stream)
		assert lib.VBuf_getTextLength(handle) == len("Updated Heading")
		placed = vbufLib.place(handle, anchor)
		assert placed == 8
		txt = vbufLib.VBuf_getTextInRange(handle, 0, len("Updated Heading"), False)
		assert txt == "Updated Heading"
	finally:
		vbufLib.destroy(handle)


# ---------------------------------------------------------------------------
# Live Wine Browse Mode Rig Tests (UIA x64, IA2 x86)
# ---------------------------------------------------------------------------
def test_wine_uia_browse_mode_full(
	tmp_path: Path,
	wineBrowseBuild: Path,  # noqa: F811
	browseFixtures: dict[tuple[str, str], Path],
	wineBrowsePrefix: Path,  # noqa: F811
	marcoWorkspaceKeysOff: bool,
) -> None:
	webSession.requireBrowseLibraries()
	d = tmp_path / "uia-x64"
	d.mkdir()
	with _browseSession(d) as desktop:
		rig = _BrowseRigHarness(desktop, d, wineBrowsePrefix, wineBrowseBuild, extraEnv=TIMED_SPEECH)
		rig.startBridge()
		rig.spawnWine(browseFixtures[("uia", "x64")])
		info = rig.waitForBuffer()
		assert info["className"] == "WineBuffer"
		assert info["backend"] == "uia"

		# Quick navigation by a sample of element kinds; the IA2 test covers most of the rest
		_step(desktop, "Control_L+Home", "heading level 1", "Main Heading")
		_step(desktop, "3", "Level 3 Heading", "heading level 3")
		_step(desktop, "d", "Main Nav", "navigation")
		_step(desktop, "v", "Visited Link")
		_step(desktop, "x", "Subscribe", "check box")
		_step(desktop, "space", "checked")
		_step(desktop, "r", "Option A", "radio button")
		_step(desktop, "c", "Color", "combo box")
		_step(desktop, "o", "Embedded Widget")

		# Table quicknav skips layout table & Ctrl+Alt+Arrows navigates data table
		_step(desktop, "Control_L+Home", "Main Heading")
		_step(desktop, "t", "Rooms", "table", "Room")
		if marcoWorkspaceKeysOff:
			_step(desktop, "Control_L+Alt_L+Right", "Monday")
			_step(desktop, "Control_L+Alt_L+Down", "Clean")
			_step(desktop, "Control_L+Alt_L+Down", "Paint all week")
			_step(desktop, "Control_L+Alt_L+Right", "Edge of table")
			_step(desktop, "Control_L+Alt_L+Left", "Hall")
		# Next table skips the presentation layout table
		_step(desktop, "t", "no next table")

		# Elements List dialog (Insert+F7)
		_step(desktop, "Control_L+Home", "Main Heading")
		_step(desktop, "Insert+F7", "Elements List dialog")
		_step(desktop, "Escape", "Main Heading")

		# Focus mode auto-switch + Insert+space back to Browse mode
		_step(desktop, "e", "Username")
		_step(desktop, "Insert+space", "Focus mode")
		_step(desktop, "Insert+space", "Browse mode")

		# SayAll reads cleanly
		_step(desktop, "Control_L+Home", "Main Heading")
		_step(desktop, "Insert+Down", "Main Heading", "Sub Heading", timeout=12.0)

		# Live region + incremental vbuf.update
		_step(desktop, "F9", "Live update ready", timeout=8.0)
		desktop.press("F10")
		deadline = time.monotonic() + 5.0
		while time.monotonic() < deadline:
			btxt = rig.query("getBufferInfo").get("text", "")
			if "Dynamic Heading" in btxt:
				break
			time.sleep(0.1)
		else:
			raise AssertionError("Incremental vbuf.update did not deliver Dynamic Heading")
		_step(desktop, "Control_L+End")
		_step(desktop, "Shift+h", "Dynamic Heading")

		# Link activation
		_step(desktop, "Control_L+Home", "Main Heading")
		_step(desktop, "k", "Example Link")
		_step(desktop, "Return", "Link activated")

		rig.finishClean()


def test_wine_uia_large_doc_shm_transfer(
	tmp_path: Path,
	wineBrowseBuild: Path,  # noqa: F811
	browseFixtures: dict[tuple[str, str], Path],
	wineBrowsePrefix: Path,  # noqa: F811
) -> None:
	webSession.requireBrowseLibraries()
	d = tmp_path / "uia-large-shm"
	d.mkdir()
	with _browseSession(d) as desktop:
		rig = _BrowseRigHarness(desktop, d, wineBrowsePrefix, wineBrowseBuild)
		rig.startBridge()
		rig.spawnWine(browseFixtures[("uia", "x64")], "--large")
		info = rig.waitForBuffer(timeout=25.0)
		assert info["className"] == "WineBuffer"
		txt = info["text"]
		assert "Large item #1 padding" in txt
		assert "Large item #1800 padding" in txt
		rig.finishClean()


def test_wine_ia2_browse_mode_core(
	tmp_path: Path,
	wineBrowseBuild: Path,  # noqa: F811
	browseFixtures: dict[tuple[str, str], Path],
	wineBrowsePrefix: Path,  # noqa: F811
	marcoWorkspaceKeysOff: bool,
) -> None:
	webSession.requireBrowseLibraries()
	d = tmp_path / "ia2-x86"
	d.mkdir()
	with _browseSession(d) as desktop:
		rig = _BrowseRigHarness(desktop, d, wineBrowsePrefix, wineBrowseBuild, extraEnv=TIMED_SPEECH)
		rig.startBridge()
		rig.spawnWine(browseFixtures[("ia2", "x86")])
		info = rig.waitForBuffer()
		assert info["className"] == "WineBuffer"
		assert info["backend"] == "ia2"
		# A link and its ROLE_SYSTEM_TEXT child read their visible label, not their accValue href.
		assert "Example Docs" in info["text"]
		assert "https://example.org/docs" not in info["text"]

		_step(desktop, "Control_L+Home", "heading level 1", "Title")
		_step(desktop, "d", "Main Section", "main")
		_step(desktop, "Control_L+Home", "Title")
		_step(desktop, "q", "Quote text.")
		_step(desktop, "g", "Icon", "graphic")
		_step(desktop, "k", "Link", "link")
		_step(desktop, "b", "Button", "button")
		_step(desktop, "e", "Input")
		_step(desktop, "x", "Agree", "check box")
		_step(desktop, "space", "checked")
		_step(desktop, "l", "List", "list", "Alpha")
		_step(desktop, "i", "Beta")
		_step(desktop, "t", "Table", "table", "Col 1")
		if marcoWorkspaceKeysOff:
			_step(desktop, "Control_L+Alt_L+Right", "Col 2")
			_step(desktop, "Control_L+Alt_L+Down", "Cell B 1")
			_step(desktop, "Control_L+Alt_L+Left", "Cell A 1")
		_step(desktop, "Control_L+Home", "Title")
		_step(desktop, "Insert+Down", "Title", "Quote text.", timeout=12.0)

		rig.finishClean()


# ---------------------------------------------------------------------------
# Iteration 2 Regression Tests (Defects 1-16)
# ---------------------------------------------------------------------------


def test_decode_stream_payload_rejects_traversal_and_outside_runtime_dir(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	_ensureSourceOnPath()
	from linuxPlatform.wine import server as wineServer
	from linuxPlatform.wine.vbuf import decodeStreamPayload

	xdgRun = tmp_path / "rt"
	xdgRun.mkdir(mode=0o700)
	monkeypatch.setenv("XDG_RUNTIME_DIR", str(xdgRun))
	rtDir = Path(wineServer.lindaRuntimeDir())
	rtDir.mkdir(parents=True, exist_ok=True)

	raw = ("C1,1,1,1;role:52;T" + ("B" * 200) + "0;E").encode("utf-16-le")
	outside = tmp_path / "outside.bin"
	outside.write_bytes(raw)
	sym = rtDir / "sym.bin"
	sym.symlink_to(outside)

	# Without active server: traversal, outside path, relative path, and symlink must fail without unlink
	for badPath in (
		str(outside),
		f"{rtDir}/../outside.bin",
		"relative.bin",
		str(sym),
		f"{rtDir}/bad\x00.bin",
	):
		with pytest.raises(ValueError):
			decodeStreamPayload({"shmPath": badPath, "shmBytes": len(raw)})
		assert outside.exists()
	assert sym.is_symlink()

	# With active server: unregistered files inside lindaRuntimeDir must also be rejected without unlink
	srv = wineServer.WineBridgeServer(infoPath=str(tmp_path / "srv.json"))
	srv.start()
	monkeypatch.setattr(wineServer, "_server", srv)
	try:
		unreg = rtDir / "unregistered.bin"
		unreg.write_bytes(raw)
		with pytest.raises(ValueError):
			decodeStreamPayload({"shmPath": str(unreg), "shmBytes": len(raw)})
		assert unreg.exists()

		regPath = srv.createShmFile(len(raw), tag="vbuf-ok")
		Path(regPath).write_bytes(raw)
		assert srv.hasShmFile(regPath) is True
		stream = decodeStreamPayload({"shmPath": regPath, "shmBytes": len(raw)})
		assert stream.length == len(raw) // 2
		assert srv.hasShmFile(regPath) is False
		assert not Path(regPath).exists()
	finally:
		monkeypatch.setattr(wineServer, "_server", None)
		srv.stop()


def test_vbuf_update_frees_replacement_and_rejects_stale_generation(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	_ensureSourceOnPath()
	from types import SimpleNamespace

	import api
	import braille
	import queueHandler
	import wx
	from linuxPlatform import vbufLib
	from linuxPlatform.wine import manager as wineManager
	from linuxPlatform.wine import vbuf as wineVbuf
	from NVDAObjects.Wine import WineObject

	monkeypatch.setattr(
		braille,
		"handler",
		SimpleNamespace(
			handleGainFocus=lambda *_a, **_kw: None,
			handleCaretMove=lambda *_a, **_kw: None,
		),
	)
	monkeypatch.setattr(wx, "CallLater", lambda *_a, **_kw: SimpleNamespace(Stop=lambda: None))
	queued: list[tuple[Any, tuple[Any, ...], dict[str, Any]]] = []
	monkeypatch.setattr(
		queueHandler,
		"queueFunction",
		lambda _q, func, *args, **kwargs: queued.append((func, args, kwargs)),
	)

	def _drain() -> None:
		while queued:
			fn, args, kwargs = queued.pop(0)
			fn(*args, **kwargs)

	destroyed: list[int] = []
	origDestroy = vbufLib.destroy

	def _spyDestroy(handle: Any) -> None:
		val = int(handle.value) if hasattr(handle, "value") else int(handle)
		destroyed.append(val)
		origDestroy(handle)

	monkeypatch.setattr(vbufLib, "destroy", _spyDestroy)
	monkeypatch.setattr(wineManager, "hasSnapshotOrRoot", lambda s, _oid: s == 9902)
	monkeypatch.setattr(
		wineManager,
		"callSessionVBuf",
		lambda _sid, _method, params=None, timeout=5.0: {
			"ok": True,
			"backend": "uia",
			"streamB64": base64.b64encode(
				f"C{(params or {}).get('docHandle', 1)},1,1,1;4:role2:52T5:Hello0;E".encode("utf-16-le")
			).decode("ascii"),
		},
	)

	rootObj = WineObject(
		sessionId=9902,
		objectId="w:00004321:-4:0",
		snapshot={"id": "w:00004321:-4:0", "hwnd": 0x4321, "winPid": 9902, "role": "DOCUMENT"},
	)
	monkeypatch.setattr(api, "getFocusObject", lambda: rootObj)
	monkeypatch.setattr(api, "getNavigatorObject", lambda: rootObj)
	monkeypatch.setattr(api, "setNavigatorObject", lambda *_a, **_kw: True)
	monkeypatch.setattr(api, "setReviewPosition", lambda *_a, **_kw: True)
	buf = wineVbuf.WineBuffer(rootObj)
	try:
		if not buf.isLoading and buf.VBufHandle is None:
			buf.loadBuffer()
		deadline = time.monotonic() + 5.0
		while buf.VBufHandle is None:
			_drain()
			assert time.monotonic() < deadline
			time.sleep(0.01)

		dh = buf._docHandle
		assert buf.makeTextInfo("all").text.strip() == "Hello"

		# Apply generation 5
		upd5 = f"S{dh},1;C{dh},1,1,1;4:role2:52T5:World0;E".encode("utf-16-le")
		wineVbuf.handleVbufUpdate(
			9902,
			{
				"docHandle": dh,
				"generation": 5,
				"streamB64": base64.b64encode(upd5).decode("ascii"),
			},
		)
		_drain()
		info = buf.makeTextInfo("all")
		assert info.text.strip() == "World"
		assert len(destroyed) == 1

		# Out-of-order generation 3 must be dropped in handleVbufUpdate AND in applyUpdate
		upd3 = f"S{dh},1;C{dh},1,1,1;4:role2:52T5:Stale0;E".encode("utf-16-le")
		stalePayload = {"docHandle": dh, "generation": 3, "streamB64": base64.b64encode(upd3).decode("ascii")}
		wineVbuf.handleVbufUpdate(9902, stalePayload)
		assert queued == []
		staleStream = wineVbuf.decodeStreamPayload(stalePayload)
		staleStream.generation = 3
		buf.applyUpdate(staleStream)
		assert buf.makeTextInfo("all").text.strip() == "World"

		# If vbufLib.update raises, replacement handle must still be freed and cleared
		repStream = wineVbuf.decodeStreamPayload({"streamB64": base64.b64encode(upd5).decode("ascii")})
		repStream.generation = 6
		repStream.replacement = vbufLib.buildReplacement(repStream)
		assert repStream.replacement is not None
		repHandle = repStream.replacement[0]
		monkeypatch.setattr(
			vbufLib,
			"update",
			lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("boom")),
		)
		with pytest.raises(RuntimeError, match="boom"):
			buf.applyUpdate(repStream)
		assert repStream.replacement is None
		assert repHandle in destroyed
	finally:
		buf.terminate()
		_drain()


def test_wine_buffer_reloaded_keeps_its_updates(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	"""A buffer loaded again after it was unloaded, as NVDA+F5 does, takes a handle of its own and is
	registered under it, so that the bridge's updates still reach it; the old one is destroyed."""
	_ensureSourceOnPath()
	from types import SimpleNamespace

	import wx
	from linuxPlatform.wine import manager as wineManager
	from linuxPlatform.wine import vbuf as wineVbuf
	from NVDAObjects.Wine import WineObject

	monkeypatch.setattr(wx, "CallLater", lambda *_a, **_kw: SimpleNamespace(Stop=lambda: None))
	monkeypatch.setattr(wineManager, "hasSnapshotOrRoot", lambda s, _oid: s == 9904)
	monkeypatch.setattr(wineManager, "isSessionClosed", lambda _s: False)
	sent: list[tuple[str, int]] = []
	monkeypatch.setattr(
		wineManager, "sendEvent", lambda _sid, name, params: sent.append((name, params["docHandle"]))
	)
	monkeypatch.setattr(wineManager, "callSessionVBuf", lambda *_a, **_kw: {"ok": False})
	rootObj = WineObject(
		sessionId=9904,
		objectId="w:00006666:-4:0",
		snapshot={"id": "w:00006666:-4:0", "hwnd": 0x6666, "winPid": 9904, "role": "DOCUMENT"},
	)
	buf = wineVbuf.WineBuffer(rootObj)
	first = buf._docHandle
	try:
		buf.unloadBuffer()
		buf.loadBuffer()
		assert buf._docHandle != first
		assert wineVbuf._buffersByKey.get((9904, buf._docHandle)) is buf
		assert (9904, first) not in wineVbuf._buffersByKey
		assert sent == [("vbuf.destroy", first)]
		assert rootObj._snapshot["vbufDocHandle"] == buf._docHandle
	finally:
		buf.terminate()


def test_wine_uia_bookmarks_are_equal_at_one_place(monkeypatch: pytest.MonkeyPatch) -> None:
	"""Two bookmarks of UIA ranges at one place are equal, though each holds a range id of its own, so
	that a caret that has not moved is found unmoved; one elsewhere, or in another object, is not."""
	_ensureSourceOnPath()
	from types import SimpleNamespace

	from NVDAObjects.Wine import textInfo as wineTextInfo

	places = {1: (3, 3), 2: (3, 3), 3: (4, 4)}

	def textInfoOp(_sessionId: int, _objectId: str, op: str, **kwargs: Any) -> dict[str, Any]:
		assert op == "compareEndpoints", op
		ends = {"start": 0, "end": 1}
		mine = places[kwargs["rangeId"]][ends[kwargs["endpoint"]]]
		theirs = places[kwargs["otherRangeId"]][ends[kwargs["otherEndpoint"]]]
		return {"cmp": (mine > theirs) - (mine < theirs)}

	monkeypatch.setattr(wineTextInfo.manager, "textInfoOp", textInfoOp)
	field = SimpleNamespace(sessionId=1, objectId="u:1")
	other = SimpleNamespace(sessionId=1, objectId="u:2")
	assert wineTextInfo._UIABookmark(field, 1) == wineTextInfo._UIABookmark(field, 2)
	assert wineTextInfo._UIABookmark(field, 1) != wineTextInfo._UIABookmark(field, 3)
	assert wineTextInfo._UIABookmark(field, 1) != wineTextInfo._UIABookmark(other, 2)


def test_wine_buffer_sayall_anchor_at_text_length(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	_ensureSourceOnPath()
	from types import SimpleNamespace

	import api
	import braille
	import queueHandler
	import textInfos
	import wx
	from linuxPlatform import vbufLib
	from linuxPlatform.wine import manager as wineManager
	from linuxPlatform.wine import vbuf as wineVbuf
	from NVDAObjects.Wine import WineObject
	from speech import sayAll

	monkeypatch.setattr(
		braille,
		"handler",
		SimpleNamespace(
			handleGainFocus=lambda *_a, **_kw: None,
			handleCaretMove=lambda *_a, **_kw: None,
		),
	)
	monkeypatch.setattr(wx, "CallLater", lambda *_a, **_kw: SimpleNamespace(Stop=lambda: None))
	queued: list[tuple[Any, tuple[Any, ...], dict[str, Any]]] = []
	monkeypatch.setattr(
		queueHandler,
		"queueFunction",
		lambda _q, func, *args, **kwargs: queued.append((func, args, kwargs)),
	)

	def _drain() -> None:
		while queued:
			fn, args, kwargs = queued.pop(0)
			fn(*args, **kwargs)

	monkeypatch.setattr(wineManager, "hasSnapshotOrRoot", lambda s, _oid: s == 9904)
	monkeypatch.setattr(
		wineManager,
		"callSessionVBuf",
		lambda _sid, _method, params=None, timeout=5.0: {
			"ok": True,
			"backend": "uia",
			"streamB64": base64.b64encode(
				(
					f"C{(params or {}).get('docHandle', 1)},1,1,1;4:role2:52"
					f"C{(params or {}).get('docHandle', 1)},2,1,1;4:role2:52T5:Alpha0;E"
					f"C{(params or {}).get('docHandle', 1)},3,1,1;4:role2:52T5:Omega0;EE"
				).encode("utf-16-le")
			).decode("ascii"),
		},
	)

	rootObj = WineObject(
		sessionId=9904,
		objectId="w:00006666:-4:0",
		snapshot={"id": "w:00006666:-4:0", "hwnd": 0x6666, "winPid": 9904, "role": "DOCUMENT"},
	)
	monkeypatch.setattr(api, "getFocusObject", lambda: rootObj)
	monkeypatch.setattr(api, "getNavigatorObject", lambda: rootObj)
	monkeypatch.setattr(api, "setNavigatorObject", lambda *_a, **_kw: True)
	monkeypatch.setattr(api, "setReviewPosition", lambda *_a, **_kw: True)
	buf = wineVbuf.WineBuffer(rootObj)
	try:
		if not buf.isLoading and buf.VBufHandle is None:
			buf.loadBuffer()
		deadline = time.monotonic() + 5.0
		while buf.VBufHandle is None:
			_drain()
			assert time.monotonic() < deadline
			time.sleep(0.01)

		dh = buf._docHandle
		reader = buf.makeTextInfo(textInfos.POSITION_ALL)
		assert reader._startOffset == 0
		assert reader._endOffset == vbufLib.lib().VBuf_getTextLength(buf.VBufHandle.value)
		assert reader.text == "AlphaOmega"

		class _FakeSayAll:
			def __init__(self, ti: Any) -> None:
				self.reader = ti
				self.lastSayAllMode = sayAll.CURSOR.CARET

		fakeActive = _FakeSayAll(reader)

		class _FakeSayAllClass:
			@staticmethod
			def _getActiveSayAll() -> Any:
				return fakeActive

		monkeypatch.setattr(sayAll, "SayAllHandler", _FakeSayAllClass)

		# Shrink node 2 from "Alpha" (len 5) to "A" (len 1); endOffset was == textLength
		shrunk = f"S{dh},2;C{dh},2,1,1;4:role2:52T1:A0;E".encode("utf-16-le")
		s1 = wineVbuf.decodeStreamPayload({"streamB64": base64.b64encode(shrunk).decode("ascii")})
		s1.generation = 1
		buf.applyUpdate(s1)
		assert reader._startOffset == 0
		assert reader._endOffset == vbufLib.lib().VBuf_getTextLength(buf.VBufHandle.value)
		assert reader.text == "AOmega"

		# Also verify collapsed reader positioned exactly at end == textLength keeps end position
		endReader = buf.makeTextInfo(textInfos.POSITION_ALL)
		endReader.collapse(end=True)
		endLen = vbufLib.lib().VBuf_getTextLength(buf.VBufHandle.value)
		assert endReader._startOffset == endLen
		assert endReader._endOffset == endLen
		fakeActive.reader = endReader
		shrunk2 = f"S{dh},2;C{dh},2,1,1;4:role2:52T1:B0;E".encode("utf-16-le")
		s2 = wineVbuf.decodeStreamPayload({"streamB64": base64.b64encode(shrunk2).decode("ascii")})
		s2.generation = 2
		buf.applyUpdate(s2)
		endLen2 = vbufLib.lib().VBuf_getTextLength(buf.VBufHandle.value)
		assert endReader._startOffset == endLen2
		assert endReader._endOffset == endLen2
	finally:
		buf.terminate()
		_drain()


_SLOW_UIA_AND_SHM_PROBE_CPP = r"""
#define WIN32_LEAN_AND_MEAN
#define UNICODE
#define _UNICODE
#include <windows.h>
#include <uiautomation.h>
#include <stdio.h>
#include <wchar.h>

static HWND g_slow_hwnd = nullptr;
static HWND g_fast_hwnd = nullptr;
static HWND g_fast_btn = nullptr;
static volatile LONG g_slow_once = 0;
static bool g_slow_every = false;

static volatile LONG g_next_node_id = 500;

class SlowNode : public IRawElementProviderSimple,
                 public IRawElementProviderFragment,
                 public IRawElementProviderFragmentRoot,
                 public IInvokeProvider {
	LONG ref_ = 1;
public:
	int kind_; // 0=doc, 1=slow_child, 2=huge_child
	int uid_;
	SlowNode *parent_ = nullptr;
	SlowNode *children_[8] = {};
	int child_count_ = 0;

	explicit SlowNode(int kind) : kind_(kind), uid_((int)InterlockedIncrement(&g_next_node_id)) {}
	virtual ~SlowNode() = default;

	void add(SlowNode *c) {
		c->parent_ = this;
		if (child_count_ < 8) {
			children_[child_count_++] = c;
		}
	}

	HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) override {
		if (!ppv) return E_POINTER;
		*ppv = nullptr;
		if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_IRawElementProviderSimple)) {
			*ppv = static_cast<IRawElementProviderSimple *>(this);
		} else if (IsEqualIID(riid, IID_IRawElementProviderFragment)) {
			*ppv = static_cast<IRawElementProviderFragment *>(this);
		} else if (kind_ == 0 && IsEqualIID(riid, IID_IRawElementProviderFragmentRoot)) {
			*ppv = static_cast<IRawElementProviderFragmentRoot *>(this);
		} else if (kind_ == 1 && IsEqualIID(riid, IID_IInvokeProvider)) {
			*ppv = static_cast<IInvokeProvider *>(this);
		} else {
			return E_NOINTERFACE;
		}
		AddRef();
		return S_OK;
	}
	ULONG STDMETHODCALLTYPE AddRef() override { return (ULONG)InterlockedIncrement(&ref_); }
	ULONG STDMETHODCALLTYPE Release() override {
		ULONG r = (ULONG)InterlockedDecrement(&ref_);
		if (r == 0) delete this;
		return r;
	}
	HRESULT STDMETHODCALLTYPE get_ProviderOptions(ProviderOptions *p) override {
		*p = ProviderOptions_ServerSideProvider;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetPatternProvider(PATTERNID pid, IUnknown **pp) override {
		*pp = nullptr;
		if (kind_ == 1 && pid == UIA_InvokePatternId) {
			*pp = static_cast<IInvokeProvider *>(this);
			AddRef();
		}
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE Invoke() override;
	HRESULT STDMETHODCALLTYPE GetPropertyValue(PROPERTYID pid, VARIANT *p) override {
		VariantInit(p);
		if (pid == UIA_ControlTypePropertyId) {
			p->vt = VT_I4;
			p->lVal = (kind_ == 0) ? UIA_DocumentControlTypeId : UIA_TextControlTypeId;
		} else if (pid == UIA_NamePropertyId) {
			if (kind_ == 1 && (g_slow_every || InterlockedCompareExchange(&g_slow_once, 1, 0) == 0)) {
				Sleep(g_slow_every ? 450 : 900);
			}
			if (kind_ == 0) {
				p->vt = VT_BSTR;
				p->bstrVal = SysAllocString(L"Slow UIA Doc");
			} else if (kind_ == 1) {
				p->vt = VT_BSTR;
				p->bstrVal = SysAllocString(L"Slow Marker");
			} else {
				const size_t n = 150000;
				wchar_t *buf = (wchar_t *)HeapAlloc(GetProcessHeap(), 0, (n + 1) * sizeof(wchar_t));
				if (buf) {
					for (size_t i = 0; i < n; i++) buf[i] = L'Z';
					buf[n] = L'\0';
					p->vt = VT_BSTR;
					p->bstrVal = SysAllocString(buf);
					HeapFree(GetProcessHeap(), 0, buf);
				}
			}
		} else if (pid == UIA_IsContentElementPropertyId || pid == UIA_IsControlElementPropertyId) {
			p->vt = VT_BOOL;
			p->boolVal = VARIANT_TRUE;
		} else if (pid == UIA_AutomationIdPropertyId) {
			wchar_t buf[32];
			_snwprintf(buf, 32, L"slow_%d_%d", kind_, uid_);
			p->vt = VT_BSTR;
			p->bstrVal = SysAllocString(buf);
		}
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_HostRawElementProvider(IRawElementProviderSimple **pp) override {
		*pp = nullptr;
		if (kind_ == 0 && g_slow_hwnd) {
			return UiaHostProviderFromHwnd(g_slow_hwnd, pp);
		}
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE Navigate(NavigateDirection dir, IRawElementProviderFragment **pp) override {
		*pp = nullptr;
		SlowNode *res = nullptr;
		if (dir == NavigateDirection_Parent) res = parent_;
		else if (dir == NavigateDirection_FirstChild && child_count_ > 0) res = children_[0];
		else if (dir == NavigateDirection_LastChild && child_count_ > 0) res = children_[child_count_ - 1];
		else if (parent_ && dir == NavigateDirection_NextSibling) {
			for (int i = 0; i + 1 < parent_->child_count_; i++) {
				if (parent_->children_[i] == this) { res = parent_->children_[i + 1]; break; }
			}
		} else if (parent_ && dir == NavigateDirection_PreviousSibling) {
			for (int i = 1; i < parent_->child_count_; i++) {
				if (parent_->children_[i] == this) { res = parent_->children_[i - 1]; break; }
			}
		}
		if (res) {
			res->AddRef();
			*pp = static_cast<IRawElementProviderFragment *>(res);
		}
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetRuntimeId(SAFEARRAY **pp) override {
		SAFEARRAY *sa = SafeArrayCreateVector(VT_I4, 0, 2);
		LONG i0 = 0, i1 = 1;
		int v0 = UiaAppendRuntimeId, v1 = uid_;
		SafeArrayPutElement(sa, &i0, &v0);
		SafeArrayPutElement(sa, &i1, &v1);
		*pp = sa;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE get_BoundingRectangle(UiaRect *r) override {
		r->left = 10; r->top = 10; r->width = 200; r->height = 40;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetEmbeddedFragmentRoots(SAFEARRAY **pp) override {
		*pp = nullptr;
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE SetFocus() override { return S_OK; }
	HRESULT STDMETHODCALLTYPE get_FragmentRoot(IRawElementProviderFragmentRoot **pp) override {
		SlowNode *r = this;
		while (r->parent_) r = r->parent_;
		r->AddRef();
		*pp = static_cast<IRawElementProviderFragmentRoot *>(r);
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE ElementProviderFromPoint(double, double, IRawElementProviderFragment **pp) override {
		AddRef();
		*pp = static_cast<IRawElementProviderFragment *>(this);
		return S_OK;
	}
	HRESULT STDMETHODCALLTYPE GetFocus(IRawElementProviderFragment **pp) override {
		*pp = nullptr;
		return S_OK;
	}
};

static SlowNode *g_doc = nullptr;

HRESULT STDMETHODCALLTYPE SlowNode::Invoke() {
	if (g_slow_hwnd) {
		PostMessageW(g_slow_hwnd, WM_USER + 1, 0, 0);
	}
	return S_OK;
}

static LRESULT CALLBACK slow_wnd_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
	if (msg == WM_GETOBJECT && (LONG)lp == UiaRootObjectId && g_doc) {
		return UiaReturnRawElementProvider(hwnd, wp, lp, static_cast<IRawElementProviderSimple *>(g_doc));
	}
	if (msg == WM_USER + 1 && g_doc) {
		SlowNode *extra = new SlowNode(2);
		g_doc->add(extra);
		typedef HRESULT(WINAPI *pfn_raise_sc)(IRawElementProviderSimple *, StructureChangeType, int *, int);
		HMODULE uia = GetModuleHandleW(L"uiautomationcore.dll");
		pfn_raise_sc fn = uia ? (pfn_raise_sc)(void *)GetProcAddress(uia, "UiaRaiseStructureChangedEvent") : nullptr;
		if (fn) {
			fn(static_cast<IRawElementProviderSimple *>(g_doc), StructureChangeType_ChildrenInvalidated, nullptr, 0);
		} else {
			UiaRaiseStructureChangedEvent(
				static_cast<IRawElementProviderSimple *>(g_doc),
				StructureChangeType_ChildrenInvalidated,
				nullptr,
				0
			);
		}
		return 0;
	}
	if (msg == WM_DESTROY) {
		PostQuitMessage(0);
		return 0;
	}
	return DefWindowProcW(hwnd, msg, wp, lp);
}

static LRESULT CALLBACK fast_wnd_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
	if (msg == WM_DESTROY) {
		PostQuitMessage(0);
		return 0;
	}
	return DefWindowProcW(hwnd, msg, wp, lp);
}

static DWORD WINAPI fast_thread_proc(LPVOID param) {
	HINSTANCE hInst = (HINSTANCE)param;
	WNDCLASSW wc = {};
	wc.lpfnWndProc = fast_wnd_proc;
	wc.hInstance = hInst;
	wc.lpszClassName = L"LindaFastProbeWin";
	RegisterClassW(&wc);
	g_fast_hwnd = CreateWindowExW(
		0, L"LindaFastProbeWin", L"Fast Probe", WS_OVERLAPPEDWINDOW | WS_VISIBLE,
		340, 40, 260, 180, nullptr, nullptr, hInst, nullptr
	);
	g_fast_btn = CreateWindowExW(
		0, L"Button", L"Fast Button", WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON,
		16, 16, 140, 32, g_fast_hwnd, (HMENU)101, hInst, nullptr
	);
	SetFocus(g_fast_btn);
	MSG msg;
	while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
		TranslateMessage(&msg);
		DispatchMessageW(&msg);
	}
	return 0;
}

int WINAPI wWinMain(HINSTANCE hInst, HINSTANCE, LPWSTR cmd, int) {
	g_slow_every = (cmd && wcsstr(cmd, L"--slow-every") != nullptr);
	CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
	g_doc = new SlowNode(0);
	g_doc->add(new SlowNode(1));
	g_doc->add(new SlowNode(2));

	WNDCLASSW wc = {};
	wc.lpfnWndProc = slow_wnd_proc;
	wc.hInstance = hInst;
	wc.lpszClassName = L"LindaSlowProbeDoc";
	RegisterClassW(&wc);
	g_slow_hwnd = CreateWindowExW(
		0, L"LindaSlowProbeDoc", L"Slow Probe", WS_OVERLAPPEDWINDOW | WS_VISIBLE,
		40, 40, 260, 180, nullptr, nullptr, hInst, nullptr
	);
	HANDLE th = CreateThread(nullptr, 0, fast_thread_proc, hInst, 0, nullptr);
	MSG msg;
	while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
		TranslateMessage(&msg);
		DispatchMessageW(&msg);
	}
	if (th) CloseHandle(th);
	CoUninitialize();
	return 0;
}
"""


_FAST_BTN_C = r"""
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

static HWND g_btn = NULL;

static LRESULT CALLBACK wnd_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
	if (msg == WM_SETFOCUS && g_btn) {
		SetFocus(g_btn);
		return 0;
	}
	if (msg == WM_DESTROY) {
		PostQuitMessage(0);
		return 0;
	}
	return DefWindowProcW(hwnd, msg, wp, lp);
}

int WINAPI wWinMain(HINSTANCE hInst, HINSTANCE hPrev, LPWSTR cmd, int show) {
	(void)hPrev; (void)cmd; (void)show;
	WNDCLASSW wc = {0};
	wc.lpfnWndProc = wnd_proc;
	wc.hInstance = hInst;
	wc.lpszClassName = L"LindaFastBtnHost";
	RegisterClassW(&wc);
	HWND hw = CreateWindowExW(
		0, L"LindaFastBtnHost", L"Fast Btn Host",
		WS_OVERLAPPEDWINDOW | WS_VISIBLE, 360, 40, 260, 160, NULL, NULL, hInst, NULL
	);
	g_btn = CreateWindowExW(
		0, L"Button", L"Fast Process Button",
		WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON,
		16, 16, 180, 32, hw, (HMENU)101, hInst, NULL
	);
	SetFocus(g_btn);
	MSG msg;
	while (GetMessageW(&msg, NULL, 0, 0) > 0) {
		TranslateMessage(&msg);
		DispatchMessageW(&msg);
	}
	return 0;
}
"""


def test_wine_bridge_non_starvation_and_alloc_shm_no_deadlock(
	tmp_path: Path,
	wineBrowsePrefix: Path,  # noqa: F811
	wineBrowseBuild: Path,  # noqa: F811
) -> None:
	_ensureSourceOnPath()
	import ctypes

	from linuxPlatform import vbufLib
	from linuxPlatform.wine.vbuf import decodeStreamPayload

	probeExe = _compileFixture(
		_SLOW_UIA_AND_SHM_PROBE_CPP,
		tmp_path / "slow_uia_shm64.exe",
		"x64",
		cpp=True,
		extraLibs=[
			"-luser32",
			"-lgdi32",
			"-lole32",
			"-loleaut32",
			"-loleacc",
			"-luuid",
			"-luiautomationcore",
		],
	)
	fastExe = _compileFixture(_FAST_BTN_C, tmp_path / "fast_btn64.exe", "x64", cpp=False)

	with _browseSession(tmp_path / "desktop"):
		bridge = _DirectWineBridge(tmp_path, wineBrowsePrefix, wineBrowseBuild)
		try:
			sess = bridge.waitSession()
			bridge.spawn(probeExe)
			bridge.spawn(fastExe)

			fastSnap = bridge.pumpUntil(
				lambda: next(
					(
						e.get("snapshot")
						for e in reversed(bridge.a11yEvents)
						if (e.get("snapshot") or {}).get("name") == "Fast Process Button"
					),
					None,
				),
			)
			fastId = fastSnap["id"]

			slowEv = bridge.pumpUntil(
				lambda: next(
					(
						e
						for e in reversed(bridge.a11yEvents)
						if "Slow Probe" in ((e.get("snapshot") or {}).get("name") or "")
						or (e.get("snapshot") or {}).get("windowClassName") == "LindaSlowProbeDoc"
					),
					None,
				),
			)
			slowHwnd = int(slowEv.get("hwnd") or slowEv["snapshot"]["hwnd"])

			# Warm up fast button snapshot before starting slow vbuf.render
			baselineProps = sess.call("a11y.getObjectProps", {"id": fastId}, timeout=5.0)
			assert baselineProps["snapshot"]["name"] == "Fast Process Button"

			# Fire slow vbuf.render in worker thread: a concurrent a11y.getObjectProps must not wait for it
			renderResult: dict[str, Any] = {}
			renderErr: list[Exception] = []

			def _doRender() -> None:
				try:
					rt0 = time.monotonic()
					res = sess.call("vbuf.render", {"hwnd": slowHwnd, "api": "uia"}, timeout=15.0)
					renderResult["elapsed"] = time.monotonic() - rt0
					renderResult["res"] = res
				except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
					renderErr.append(exc)

			t = threading.Thread(target=_doRender)
			t.start()
			time.sleep(0.15)
			t0 = time.monotonic()
			fastProps = sess.call("a11y.getObjectProps", {"id": fastId}, timeout=5.0)
			a11yElapsed = time.monotonic() - t0
			assert fastProps["snapshot"]["name"] == "Fast Process Button"
			# The render sleeps 0.9 s, so a call queued behind it would take about 0.75 s.
			assert a11yElapsed < 0.5, f"a11y.getObjectProps starved by vbuf.render: {a11yElapsed:.3f}s"

			t.join(timeout=15.0)
			assert not renderErr, f"vbuf.render failed: {renderErr!r}"
			assert renderResult.get("elapsed", 0.0) >= 0.75
			res = renderResult["res"]
			assert res["ok"] is True
			dh = int(res["docHandle"])
			if int(res.get("needsShmBytes") or 0) > 0:
				needBytes = int(res["needsShmBytes"])
				shmPath = bridge.srv.createShmFile(needBytes, tag="test-fetch")
				fetchRes = sess.call(
					"vbuf.fetchStream",
					{"docHandle": dh, "shmPath": shmPath, "shmBytes": needBytes},
					timeout=5.0,
				)
				assert fetchRes["ok"] is True
				stream = decodeStreamPayload(
					{"shmPath": shmPath, "shmBytes": int(fetchRes.get("shmBytes") or needBytes)}
				)
			else:
				stream = decodeStreamPayload(res)
			assert stream.length > 100000

			# Find "Slow Marker" node ID in rendered tree to invoke StructureChanged (>256 KiB -> vbuf.allocShm)
			h = vbufLib.create()
			assert h
			try:
				vbufLib.build(h, stream)
				lib = vbufLib.lib()
				txt = vbufLib.VBuf_getTextInRange(h, 0, lib.VBuf_getTextLength(h), False) or ""
				markerOff = txt.index("Slow Marker")
				sOff = ctypes.c_int()
				eOff = ctypes.c_int()
				dhOut = ctypes.c_int()
				idOut = ctypes.c_int()
				nodeOut = ctypes.c_uint64()
				assert lib.VBuf_locateControlFieldNodeAtOffset(
					h,
					markerOff,
					ctypes.byref(sOff),
					ctypes.byref(eOff),
					ctypes.byref(dhOut),
					ctypes.byref(idOut),
					ctypes.byref(nodeOut),
				)
				markerNodeId = int(idOut.value)
			finally:
				vbufLib.destroy(h)

			# Trigger >256 KiB dynamic update (vbuf.allocShm on vbuf_thread_proc) + concurrent vbuf.getObject
			updCountBefore = len(bridge.vbufUpdates)
			actRes = sess.call("a11y.doAction", {"id": f"vb:{dh}:{markerNodeId}"}, timeout=5.0)
			assert actRes["ok"] is True
			objRes = sess.call("vbuf.getObject", {"docHandle": dh, "nodeId": 1}, timeout=5.0)
			assert objRes["ok"] is True
			upd = bridge.pumpUntil(
				lambda: (
					bridge.vbufUpdates[updCountBefore] if len(bridge.vbufUpdates) > updCountBefore else None
				),
				timeout=10.0,
			)
			assert int(upd.get("generation") or 0) >= 1
			assert upd.get("shmPath")
			updStream = decodeStreamPayload(upd)
			assert updStream.length > 100000

			# Verify vbuf.destroy notification cleans up doc and subsequent getNodeId returns ok=False
			assert sess.sendEvent("vbuf.destroy", {"docHandle": dh, "hwnd": slowHwnd}) is True
			deadline = time.monotonic() + 5.0
			afterDestroy: dict[str, Any] = {}
			while time.monotonic() < deadline:
				afterDestroy = sess.call("vbuf.getNodeId", {"docHandle": dh}, timeout=5.0)
				if not afterDestroy.get("ok"):
					break
				time.sleep(0.05)
			assert afterDestroy.get("ok") is False, f"vbuf.destroy left doc {dh} alive: {afterDestroy!r}"
		finally:
			bridge.close()


def test_wine_remote_mutation_no_update_storm(
	tmp_path: Path,
	wineBrowsePrefix: Path,  # noqa: F811
	wineBrowseBuild: Path,  # noqa: F811
) -> None:
	_ensureSourceOnPath()
	import ctypes

	from linuxPlatform import vbufLib
	from linuxPlatform.wine.vbuf import decodeStreamPayload

	probeExe = _compileFixture(
		_SLOW_UIA_AND_SHM_PROBE_CPP,
		tmp_path / "slow_uia_every64.exe",
		"x64",
		cpp=True,
		extraLibs=[
			"-luser32",
			"-lgdi32",
			"-lole32",
			"-loleaut32",
			"-loleacc",
			"-luuid",
			"-luiautomationcore",
		],
	)

	with _browseSession(tmp_path / "desktop"):
		bridge = _DirectWineBridge(tmp_path, wineBrowsePrefix, wineBrowseBuild)
		try:
			sess = bridge.waitSession()
			bridge.spawn(probeExe, "--slow-every")

			slowEv = bridge.pumpUntil(
				lambda: next(
					(
						e
						for e in reversed(bridge.a11yEvents)
						if "Slow Probe" in ((e.get("snapshot") or {}).get("name") or "")
						or (e.get("snapshot") or {}).get("windowClassName") == "LindaSlowProbeDoc"
					),
					None,
				),
			)
			slowHwnd = int(slowEv.get("hwnd") or slowEv["snapshot"]["hwnd"])

			res = sess.call("vbuf.render", {"hwnd": slowHwnd, "api": "uia"}, timeout=15.0)
			assert res["ok"] is True
			dh = int(res["docHandle"])
			if int(res.get("needsShmBytes") or 0) > 0:
				needBytes = int(res["needsShmBytes"])
				shmPath = bridge.srv.createShmFile(needBytes, tag="storm-fetch")
				fetchRes = sess.call(
					"vbuf.fetchStream",
					{"docHandle": dh, "shmPath": shmPath, "shmBytes": needBytes},
					timeout=5.0,
				)
				assert fetchRes["ok"] is True
				stream = decodeStreamPayload(
					{"shmPath": shmPath, "shmBytes": int(fetchRes.get("shmBytes") or needBytes)}
				)
			else:
				stream = decodeStreamPayload(res)

			h = vbufLib.create()
			assert h
			try:
				vbufLib.build(h, stream)
				lib = vbufLib.lib()
				txt = vbufLib.VBuf_getTextInRange(h, 0, lib.VBuf_getTextLength(h), False) or ""
				markerOff = txt.index("Slow Marker")
				sOff = ctypes.c_int()
				eOff = ctypes.c_int()
				dhOut = ctypes.c_int()
				idOut = ctypes.c_int()
				nodeOut = ctypes.c_uint64()
				assert lib.VBuf_locateControlFieldNodeAtOffset(
					h,
					markerOff,
					ctypes.byref(sOff),
					ctypes.byref(eOff),
					ctypes.byref(dhOut),
					ctypes.byref(idOut),
					ctypes.byref(nodeOut),
				)
				markerNodeId = int(idOut.value)
			finally:
				vbufLib.destroy(h)

			updCountBefore = len(bridge.vbufUpdates)
			actRes = sess.call("a11y.doAction", {"id": f"vb:{dh}:{markerNodeId}"}, timeout=5.0)
			assert actRes["ok"] is True
			upd = bridge.pumpUntil(
				lambda: (
					bridge.vbufUpdates[updCountBefore] if len(bridge.vbufUpdates) > updCountBefore else None
				),
				timeout=10.0,
			)
			assert upd.get("shmPath")
			updStream = decodeStreamPayload(upd)
			assert updStream.length > 100000

			# Pump for 0.85s (>= 17 x 50ms timer ticks) and issue vb: getObjectProps calls:
			# zero unsolicited repeat vbuf.update events may occur and a11y RPCs stay prompt.
			endAt = time.monotonic() + 0.85
			for _ in range(3):
				t0 = time.monotonic()
				props = sess.call("a11y.getObjectProps", {"id": f"vb:{dh}:{markerNodeId}"}, timeout=3.0)
				elapsed = time.monotonic() - t0
				assert props["snapshot"]["name"] == "Slow Marker"
				assert elapsed < 2.0, f"a11y.getObjectProps('vb:...') starved: {elapsed:.3f}s"
				bridge.srv.pumpAll()
				time.sleep(0.1)
			while time.monotonic() < endAt:
				bridge.srv.pumpAll()
				time.sleep(0.05)

			assert len(bridge.vbufUpdates) == updCountBefore + 1, (
				f"Unexpected repeat vbuf.update storm: expected {updCountBefore + 1}, got {len(bridge.vbufUpdates)}"
			)
		finally:
			bridge.close()
