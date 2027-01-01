"""A WebKitGTK page editable as a whole, as the body of a message Evolution composes is: a window with a
subject field and, below it, a web view the program made editable, whose page says nothing of it.

The first argument is the HTML of the page's body. With a second, "readOnly", the page is not editable,
and its body can have the focus. Prints "ready" once the page has loaded, and exits when its input closes.
"""

import sys
import threading

import wx
import wx.html2


def main() -> None:
	app = wx.App()
	frame = wx.Frame(None, title="Compose fixture", size=(600, 400))
	panel = wx.Panel(frame)
	label = wx.StaticText(panel, label="Subject")
	subject = wx.TextCtrl(panel, name="Subject")
	view = wx.html2.WebView.New(panel, backend=wx.html2.WebViewBackendWebKit)
	if view is None:
		print("error no WebKitGTK WebView", flush=True)
		sys.exit(1)
	sizer = wx.BoxSizer(wx.VERTICAL)
	sizer.Add(label)
	sizer.Add(subject, flag=wx.EXPAND)
	sizer.Add(view, proportion=1, flag=wx.EXPAND)
	panel.SetSizer(sizer)
	readOnly = sys.argv[2:] == ["readOnly"]
	said = []

	def loaded(_evt: wx.html2.WebViewEvent) -> None:
		if not said:
			said.append(True)
			view.SetEditable(not readOnly)
			print("ready", flush=True)

	view.Bind(wx.html2.EVT_WEBVIEW_LOADED, loaded)
	body = "<body tabindex=0>" if readOnly else "<body>"
	view.SetPage(f"<!doctype html><html>{body}{sys.argv[1]}</body></html>", "")
	frame.Show()
	subject.SetFocus()

	def waitForInput() -> None:
		sys.stdin.read()
		wx.CallAfter(frame.Close)

	threading.Thread(target=waitForInput, daemon=True).start()
	app.MainLoop()


if __name__ == "__main__":
	main()
