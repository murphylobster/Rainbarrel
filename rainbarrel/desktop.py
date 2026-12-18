"""Rainbarrel as a normal desktop program: its own window, no console, quits when closed."""

from __future__ import annotations

import json
import os
import platform
import socket
import sys
import threading
import time
import traceback
from pathlib import Path

from .server import App, start_server, stop

INSTANCE_PORT = 47613  # held while Rainbarrel is open, so a second launch is refused


def data_dir() -> Path:
    if platform.system() == "Windows":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path.home() / ".local" / "share"
    d = base / "Rainbarrel"
    d.mkdir(parents=True, exist_ok=True)
    return d


def setup_log() -> Path:
    """A windowed program has no console; send messages and errors to a log file instead."""
    log = data_dir() / "rainbarrel.log"
    try:
        if log.exists() and log.stat().st_size > 2_000_000:
            log.replace(log.with_suffix(".old.log"))
    except OSError:
        pass
    if sys.stdout is None or sys.stderr is None or getattr(sys, "frozen", False):
        f = open(log, "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = f
    print(f"\n--- Rainbarrel started {time.strftime('%Y-%m-%d %H:%M:%S')} ---")
    return log


def message(text: str) -> None:
    if platform.system() == "Windows":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, "Rainbarrel", 0x40)
            return
        except Exception:
            pass
    print(text)


def claim_single_instance() -> socket.socket | None:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", INSTANCE_PORT))
        s.listen(1)
        return s
    except OSError:
        s.close()
        return None


def run() -> None:
    log_file = setup_log()
    lock = claim_single_instance()
    if lock is None:
        message("Rainbarrel is already open.\n\nLook for its window on the taskbar.")
        return

    app = App()
    app.log_file = log_file
    httpd, url = start_server(app)
    try:
        import webview
    except Exception:
        traceback.print_exc()
        return _browser_fallback(app, httpd, url)

    window = webview.create_window(
        "Rainbarrel", url, width=1280, height=860, min_size=(960, 620), background_color="#F5F6F8"
    )
    app.mode = "window"

    def pick(title: str) -> str | None:
        folder_type = getattr(getattr(webview, "FileDialog", None), "FOLDER", None)
        if folder_type is None:
            folder_type = webview.FOLDER_DIALOG
        result = window.create_file_dialog(folder_type)
        if not result:
            return None
        return result[0] if isinstance(result, (list, tuple)) else str(result)

    app.folder_picker = pick

    # Closing during a backup: ask first, then stop it safely.
    quitting = {"ok": False}

    def ask_then_close():
        if window.create_confirmation_dialog(
            "Rainbarrel", "A task is still running.\n\nStop it and quit? Files already copied are kept."
        ):
            quitting["ok"] = True
            if app.job and not app.job.finished:
                app.job.cancelled = True
                if app.job_thread:
                    app.job_thread.join(15)
            window.destroy()

    def on_closing():
        if quitting["ok"] or not app.busy():
            return True
        threading.Thread(target=ask_then_close, daemon=True).start()
        return False

    window.events.closing += on_closing

    # Drag a folder from File Explorer onto the window: the page is told the folder's full path.
    def on_drop(e):
        try:
            files = (e.get("dataTransfer") or {}).get("files") or []
            paths = [f.get("pywebviewFullPath") for f in files if isinstance(f, dict) and f.get("pywebviewFullPath")]
            window.evaluate_js(f"window.rbDropped && window.rbDropped({json.dumps(paths)})")
        except Exception:
            traceback.print_exc()

    def bind_drop():
        try:
            from webview.dom import DOMEventHandler

            doc = window.dom.document
            doc.events.dragenter += DOMEventHandler(lambda e: None, True, False)
            doc.events.dragover += DOMEventHandler(lambda e: None, True, False, debounce=500)
            doc.events.drop += DOMEventHandler(on_drop, True, False)
        except Exception:
            traceback.print_exc()  # older pywebview: no drag and drop, Browse… still works

    window.events.loaded += bind_drop

    try:
        webview.start(private_mode=False, storage_path=str(data_dir() / "webview"))
    except Exception:
        traceback.print_exc()
        if not quitting["ok"]:
            return _browser_fallback(app, httpd, url)
    finally:
        try:
            lock.close()
        except OSError:
            pass
    stop(app, httpd)


def _browser_fallback(app: App, httpd, url: str) -> None:
    """If the app window can't be shown (e.g. Microsoft Edge WebView2 is missing), use the browser.
    The interface then shows a Quit button."""
    import webbrowser

    app.mode = "browser"
    done = threading.Event()
    app.on_quit = done.set
    webbrowser.open(url)
    done.wait()
    stop(app, httpd)
