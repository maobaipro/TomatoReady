"""Windows shell for the loopback reader. Only the window thread owns the controls."""

from __future__ import annotations

import ctypes
import json
import os
import sys
import time
from importlib.util import find_spec
from pathlib import Path
from urllib.parse import urlsplit

_form = None


def webview_dlls() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "webview" / "lib"
    package = find_spec("webview")
    if not package:
        raise RuntimeError("缺少桌面窗口组件，请安装 pywebview。")
    return Path(package.origin).parent / "lib"


def choose_cache() -> tuple[Path, Path] | None:
    """Show both modal dialogs on the STA thread, even for an HTTP worker."""
    owner = _form
    if owner is None or owner.IsDisposed:
        return None

    from System import Action
    from System.Windows.Forms import DialogResult, FolderBrowserDialog, OpenFileDialog

    result = None

    def choose():
        nonlocal result
        directory = FolderBrowserDialog()
        catalog = OpenFileDialog()
        try:
            directory.Description = "选择包含 status.json 或 downloaded_chapters.jsonl 的原版缓存文件夹"
            directory.ShowNewFolderButton = False
            if directory.ShowDialog(owner) != DialogResult.OK:
                return
            catalog.Title = "选择对应的章节目录 JSON"
            catalog.Filter = "章节目录 (*.json)|*.json"
            catalog.InitialDirectory = directory.SelectedPath
            catalog.RestoreDirectory = True
            if catalog.ShowDialog(owner) == DialogResult.OK:
                result = Path(directory.SelectedPath), Path(catalog.FileName)
        finally:
            catalog.Dispose()
            directory.Dispose()

    owner.Invoke(Action(choose))
    return result


def set_titlebar(dark):
    owner = _form
    if owner is None or owner.IsDisposed:
        return
    from System import Action

    def paint():
        if owner.IsDisposed:
            return
        value = ctypes.c_int(int(dark))
        handle = ctypes.c_void_p(owner.Handle.ToInt64())
        # Supported Windows builds use attribute 20 or its earlier value 19.
        for attribute in (20, 19):
            if not ctypes.windll.dwmapi.DwmSetWindowAttribute(
                handle, attribute, ctypes.byref(value), ctypes.sizeof(value)
            ):
                break
    owner.BeginInvoke(Action(paint))


def choose_path(kind):
    """Keep local paths outside web input. Dispatch dialogs to the window thread."""
    owner = _form
    if owner is None or owner.IsDisposed:
        return None
    from System import Action
    from System.Windows.Forms import DialogResult, FolderBrowserDialog, OpenFileDialog
    result = None

    def choose():
        nonlocal result
        restore = kind == "restore"
        picker = OpenFileDialog() if restore else FolderBrowserDialog()
        try:
            if restore:
                picker.Title = "选择番茄书房备份"
                picker.Filter = "番茄书房备份 (*.zip)|*.zip"
                picker.RestoreDirectory = True
                picker.CheckFileExists = True
            else:
                picker.Description = "选择书库备份文件夹" if kind=="backup" else "选择导出文件夹"
                picker.ShowNewFolderButton = True
            if picker.ShowDialog(owner) == DialogResult.OK:
                result = Path(picker.FileName if restore else picker.SelectedPath).resolve()
        finally:
            picker.Dispose()
    owner.Invoke(Action(choose))
    return result


def _make_form():
    from System.Drawing import Icon, Size
    from System.Windows.Forms import Form, FormStartPosition, Screen

    form = Form()
    form.Text = "番茄书房"
    icon = Path(__file__).resolve().parents[1] / "build_assets" / "book.ico"
    if icon.is_file():
        form.Icon = Icon(str(icon))
    area = Screen.PrimaryScreen.WorkingArea
    # Before the HWND exists WinForms can report the default 96 DPI.
    scale = ctypes.windll.user32.GetDpiForSystem() / 96

    def size(width, height):
        return Size(min(round(width * scale), area.Width), min(round(height * scale), area.Height))

    form.MinimumSize = size(900, 620)
    form.Size = size(1260, 850)
    form.StartPosition = FormStartPosition.CenterScreen
    return form


def _window(url, can_close, on_snapshot):
    global _form
    from Microsoft.Web.WebView2.Core import CoreWebView2Environment, CoreWebView2WebResourceContext
    from Microsoft.Web.WebView2.WinForms import CoreWebView2CreationProperties, WebView2
    from System import Action, InvalidOperationException
    from System.Diagnostics import Process
    from System.Drawing import Color
    from System.Windows.Forms import Application, DockStyle, Timer

    native = webview_dlls() / "runtimes" / "win-x64" / "native"
    CoreWebView2Environment.SetLoaderDllFolderPath(str(native))
    Application.EnableVisualStyles()
    form = _make_form()
    browser = WebView2()
    props = CoreWebView2CreationProperties()
    props.UserDataFolder = str(Path(os.environ["LOCALAPPDATA"]) / "TomatoBookshelf" / "WebView2")
    props.IsInPrivateModeEnabled = True
    browser.CreationProperties = props
    browser.DefaultBackgroundColor = Color.FromArgb(255, 248, 247, 244)
    browser.Dock = DockStyle.Fill
    form.Controls.Add(browser)
    origin = f"http://{urlsplit(url).netloc}/"
    process = None
    errors = []
    finalizing = finalized = False
    pending = None
    deadline = 0
    close_timer = Timer()
    close_timer.Interval = 32

    def finish_close(sender, event):
        nonlocal finalized
        if not pending.IsCompleted and time.monotonic() < deadline:
            return
        close_timer.Stop()
        try:
            if pending.IsCompleted and not pending.IsFaulted and not pending.IsCanceled:
                snapshot = json.loads(str(pending.Result))
                if isinstance(snapshot, dict):
                    on_snapshot(snapshot)
        finally:
            finalized = True
            form.Close()

    close_timer.Tick += finish_close

    def closing(sender, event):
        nonlocal pending, deadline, finalizing
        if finalized:
            return
        event.Cancel = True
        if finalizing or not can_close():
            return
        if on_snapshot is None or errors or browser.CoreWebView2 is None:
            event.Cancel = False
            return
        # Closing WebView2 may drop a final pagehide beacon. Capture the scroll
        # anchor before disposing the control, without blocking the STA pump.
        try:
            pending = browser.CoreWebView2.ExecuteScriptAsync("window.desktopSnapshot?.()")
        except Exception:
            event.Cancel = False
            return
        finalizing = True
        deadline = time.monotonic() + 1.5
        close_timer.Start()

    def navigation(sender, event):
        # WebView2 provides a canonical absolute URI. Include the slash after the port.
        event.Cancel = not event.Uri.startswith(origin)

    def resource(sender, event):
        # Cancelling navigation alone can still let a speculative request reach its target.
        if not event.Request.Uri.startswith(origin):
            event.Response = sender.Environment.CreateWebResourceResponse(None, 403, "Forbidden", "")

    def new_window(sender, event):
        event.Handled = True

    def external_scheme(sender, event):
        event.Cancel = True

    def ready(sender, event):
        nonlocal process
        try:
            if not event.IsSuccess:
                raise RuntimeError(str(event.InitializationException))
            core = browser.CoreWebView2
            process = Process.GetProcessById(int(core.BrowserProcessId))
            core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All)
            core.WebResourceRequested += resource
            core.NavigationStarting += navigation
            core.FrameNavigationStarting += navigation
            core.NewWindowRequested += new_window
            core.LaunchingExternalUriScheme += external_scheme
            options = core.Settings
            options.AreDevToolsEnabled = False
            options.AreDefaultContextMenusEnabled = False
            options.AreBrowserAcceleratorKeysEnabled = False
            options.AreHostObjectsAllowed = False
            options.IsWebMessageEnabled = False
            options.IsStatusBarEnabled = False
            core.Navigate(url)
        except Exception as exc:
            errors.append(exc)
            form.BeginInvoke(Action(form.Close))

    def start(sender, event):
        try:
            browser.EnsureCoreWebView2Async(None)
        except Exception as exc:
            errors.append(exc)
            form.BeginInvoke(Action(form.Close))

    form.FormClosing += closing
    form.Shown += start
    browser.CoreWebView2InitializationCompleted += ready
    _form = form
    try:
        Application.Run(form)
    finally:
        _form = None
        close_timer.Dispose()
        form.Dispose()
        if process is not None:
            # Allow WebView2 to release its files before the one-file loader cleans up.
            # Another bookshelf window may share this browser, so never terminate it.
            try:
                process.WaitForExit(2000)
            except InvalidOperationException:
                pass  # WebView2 may have exited before .NET opened its process handle.
            finally:
                process.Dispose()
    if errors:
        raise RuntimeError(f"无法启动阅读窗口，请检查 Microsoft Edge WebView2 运行时。\n{errors[0]}")


def run(url, can_close, on_snapshot=None):
    """Run a native WebView2 window until the owner permits it to close."""
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.netloc != f"127.0.0.1:{parsed.port}" or not parsed.port:
        raise ValueError("仅支持本机阅读服务地址。")
    if not ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
        ctypes.windll.user32.SetProcessDPIAware()

    import clr

    clr.AddReference("System.Windows.Forms")
    clr.AddReference("System.Drawing")
    for component in ("Core", "WinForms"):
        clr.AddReference(str(webview_dlls() / f"Microsoft.Web.WebView2.{component}.dll"))
    from System.Threading import ApartmentState, Thread, ThreadStart

    # Python's main .NET thread can already be MTA. WebView2 needs STA and a message pump.
    errors = []

    def main():
        try:
            _window(url, can_close, on_snapshot)
        except Exception as exc:
            errors.append(exc)

    thread = Thread(ThreadStart(main))
    thread.SetApartmentState(ApartmentState.STA)
    thread.Start()
    thread.Join()
    if errors:
        raise errors[0]
