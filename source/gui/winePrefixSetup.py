"""Set up Linda in Wine prefixes from the Tools menu."""

from __future__ import annotations

import os
import threading
from dataclasses import replace
from pathlib import Path

import ui
import wx
from linuxPlatform.wine import prefixes, setup
from logHandler import log

from . import guiHelper


def _label(entry: prefixes.Prefix) -> str:
	# Translators: Installation state of Linda in a Wine prefix.
	if entry.configured:
		status = _("Configured")
	elif entry.registered:
		status = _("Needs update")
	else:
		status = _("Not configured")
	if entry.loader is None:
		# Translators: The user must choose a Wine executable before setup.
		status += ", " + _("choose a Wine loader")
	return f"{entry.name}, {entry.source}, {entry.arch}, {status}"


class WinePrefixSetupDialog(wx.Dialog):
	def __init__(self, parent: wx.Window):
		# Translators: Title of the Wine prefix setup dialog.
		super().__init__(
			parent, title=_("Wine prefix setup"), style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER
		)
		self._entries: list[prefixes.Prefix] = []
		self._custom: set[Path] = set()
		self._loaders: dict[Path, Path] = {}
		self._busy = False
		layout = guiHelper.BoxSizerHelper(self, orientation=wx.VERTICAL)
		# Translators: Each item includes the launcher's name, architecture and setup status.
		self._list = layout.addLabeledControl(
			_("&Prefixes:"), wx.ListBox, size=(620, 160), style=wx.LB_HSCROLL
		)
		self._list.Bind(wx.EVT_LISTBOX, self._select)
		# Translators: Paths of the Wine prefix and Wine executable for the selected item.
		self._details = layout.addLabeledControl(
			_("D&etails:"), wx.TextCtrl, size=(510, 75), style=wx.TE_READONLY | wx.TE_MULTILINE
		)
		# Translators: Applies to the selected prefix only. Existing files are left in place.
		self._shims = layout.addItem(
			wx.CheckBox(self, label=_("Install missing NVDA Controller Client &DLLs"))
		)
		self._shims.Bind(wx.EVT_CHECKBOX, self._changeShims)
		actions = wx.WrapSizer(wx.HORIZONTAL)
		layout.addItem(actions, flag=wx.EXPAND)

		def button(label, handler):
			control = wx.Button(self, label=label)
			control.Bind(wx.EVT_BUTTON, handler)
			actions.Add(control, flag=wx.RIGHT | wx.BOTTOM, border=5)
			return control

		# Translators: Actions in the Wine prefix setup dialog.
		self._setup = button(_("&Set up selected"), lambda evt: self._apply())
		self._all = button(_("Set up &all"), lambda evt: self._apply(allPrefixes=True))
		self._remove = button(_("&Remove setup"), lambda evt: self._apply(remove=True))
		self._loader = button(_("Choose &loader..."), self._chooseLoader)
		self._browse = button(_("&Browse..."), self._choosePrefix)
		self._refresh = button(_("Re&fresh"), lambda evt: self._run())
		self._close = wx.Button(self, wx.ID_CANCEL, _("&Close"))
		layout.addDialogDismissButtons(self._close)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(layout.sizer, proportion=1, flag=wx.ALL | wx.EXPAND, border=12)
		self.SetSizerAndFit(outer)
		self.CentreOnScreen()
		self.Bind(wx.EVT_CLOSE, self._onClose)
		self._run()

	def _onClose(self, evt: wx.CloseEvent):
		if self._busy and evt.CanVeto():
			evt.Veto()
		else:
			evt.Skip()

	def _selected(self) -> prefixes.Prefix | None:
		index = self._list.GetSelection()
		return self._entries[index] if 0 <= index < len(self._entries) else None

	def _select(self, evt=None):
		entry = self._selected()
		self._loader.Enable(bool(entry))
		self._setup.Enable(bool(entry and entry.loader))
		self._all.Enable(any(e.loader for e in self._entries))
		self._remove.Enable(bool(entry and entry.registered and entry.loader))
		self._shims.Enable(bool(entry))
		self._shims.SetValue(bool(entry and entry.installShims))
		if entry:
			self._details.ChangeValue(
				f"{entry.path}\n{entry.loader or _('Choose a Wine loader to continue.')}"
			)
		else:
			self._details.ChangeValue(_("No initialized prefixes found. Use Browse to choose a folder."))

	def _changeShims(self, evt):
		index = self._list.GetSelection()
		self._entries[index] = replace(self._entries[index], installShims=self._shims.GetValue())

	def _choosePrefix(self, evt):
		with wx.DirDialog(self, _("Select a Wine prefix folder"), style=wx.DD_DIR_MUST_EXIST) as dlg:
			if dlg.ShowModal() != wx.ID_OK:
				return
			path = Path(dlg.GetPath())
		if not prefixes.isPrefix(path):
			wx.MessageBox(_("Select a folder containing system.reg and drive_c."), self.Title, wx.OK, self)
			return
		self._custom.add(path)
		self._run(select=path)

	def _chooseLoader(self, evt):
		entry = self._selected()
		if not entry:
			return
		with wx.FileDialog(
			self, _("Choose the Wine executable"), style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST
		) as dlg:
			if dlg.ShowModal() != wx.ID_OK:
				return
			path = Path(dlg.GetPath())
		if not os.access(path, os.X_OK):
			wx.MessageBox(_("The selected file is not executable."), self.Title, wx.OK, self)
			return
		self._loaders[entry.path] = path
		index = self._list.GetSelection()
		self._entries[index] = replace(entry, loader=path)
		self._list.SetString(index, _label(self._entries[index]))
		self._select()

	def _confirmAll(self, question: str, details: str) -> bool:
		"""Allow keyboard review even when the list is longer than the screen."""
		with wx.Dialog(self, title=question, style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER) as dialog:
			layout = guiHelper.BoxSizerHelper(dialog, orientation=wx.VERTICAL)
			layout.addLabeledControl(
				_("&Review:"),
				wx.TextCtrl,
				value=details,
				size=(550, 240),
				style=wx.TE_READONLY | wx.TE_MULTILINE,
			)
			layout.addDialogDismissButtons(wx.YES_NO | wx.NO_DEFAULT)
			outer = wx.BoxSizer(wx.VERTICAL)
			outer.Add(layout.sizer, proportion=1, flag=wx.ALL | wx.EXPAND, border=12)
			dialog.SetSizerAndFit(outer)
			dialog.SetEscapeId(wx.ID_NO)
			dialog.FindWindowById(wx.ID_NO, dialog).SetFocus()
			return dialog.ShowModal() == wx.ID_YES

	def _apply(self, *, allPrefixes=False, remove=False):
		entry = self._selected()
		if self._busy or not entry:
			return
		targets = self._entries.copy() if allPrefixes else [entry]
		# Translators: Confirm changing one or more Wine prefixes. Each path is followed by its runner.
		question = _("Remove Linda from this prefix?") if remove else _("Set up Linda in these prefixes?")
		lines = [_("Close Windows applications first. Check each prefix and its Wine loader.")]
		for target in targets:
			loader = target.loader or _("Skipped because no loader was found")
			lines.append(f"{target.name}\n{target.path}\n{loader}")
		details = "\n\n".join(lines)
		if allPrefixes:
			confirmed = self._confirmAll(question, details)
		else:
			with wx.MessageDialog(
				self, question + "\n\n" + details, self.Title, wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION
			) as dlg:
				confirmed = dlg.ShowModal() == wx.ID_YES
		if confirmed:
			self._run(targets, remove=remove)

	def _run(self, targets=(), *, remove=False, select=None):
		"""Discover and update prefixes off the GUI thread. Never stop a running application for setup."""
		entry = self._selected()
		if not select and entry:
			select = entry.path
		self._busy = True
		for control in self.GetChildren():
			if control is not self._details:
				control.Disable()
		message = _("Updating Wine prefixes...") if targets else _("Looking for Wine prefixes...")
		self._details.ChangeValue(message)
		ui.message(message)

		def worker():
			errors = []
			for target in targets:
				try:
					if not target.loader:
						raise FileNotFoundError(_("Choose a Wine loader."))
					if not prefixes.isPrefix(target.path):
						raise FileNotFoundError(_("The prefix is no longer available."))
					if setup._prefixHasLiveWineserver(target.path):
						raise RuntimeError(_("Close the running Windows applications and try again."))
					if remove:
						setup.unsetupPrefix(target.path, wineLoader=target.loader)
					else:
						setup.setupPrefix(
							target.path, wineLoader=target.loader, installShims=target.installShims
						)
				except Exception as exc:  # noqa: BLE001
					errors.append(f"{target.name}: {exc}")
			try:
				entries = prefixes.scanPrefixes(self._custom)
			except Exception:
				log.exception("Wine prefix discovery failed")
				entries = []
				errors.append(_("Could not read the list of Wine prefixes."))
			selected = os.path.realpath(select) if select else None
			index = next(
				(i for i, e in enumerate(entries) if selected and os.path.realpath(e.path) == selected), 0
			)
			wx.CallAfter(self._done, entries, index, bool(targets), errors)

		threading.Thread(target=worker, daemon=True, name="winePrefixSetup").start()

	def _done(self, entries, index, changed, errors):
		if not self:
			return
		self._busy = False
		for control in self.GetChildren():
			control.Enable()
		self._entries = [replace(e, loader=self._loaders.get(e.path, e.loader)) for e in entries]
		self._list.Set([_label(e) for e in self._entries])
		if entries:
			self._list.SetSelection(index)
		self._select()
		(self._list if entries else self._browse).SetFocus()
		if errors:
			wx.MessageBox("\n".join(errors), self.Title, wx.OK | wx.ICON_ERROR, self)
		elif changed:
			ui.message(_("Wine prefix changes complete."))
		elif not entries:
			ui.message(self._details.GetValue())
