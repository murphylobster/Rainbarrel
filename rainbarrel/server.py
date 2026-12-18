"""Tiny local web server: serves the interface and runs jobs in the background.

Only listens on 127.0.0.1 (this computer) and requires a per-launch token, so other
websites open in your browser cannot talk to it.
"""

from __future__ import annotations

import json
import mimetypes
import os
import platform
import secrets
import subprocess
import sys
import threading
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__
from .library import LAYOUTS, Library, Progress, resolve_vault, upgrade_legacy

FROZEN = getattr(sys, "frozen", False)  # running as Rainbarrel.exe (PyInstaller)
STATIC = (Path(sys._MEIPASS) / "rainbarrel" / "static") if FROZEN else Path(__file__).with_name("static")
SETTINGS_FILE = Path.home() / ".rainbarrel.json"
LEGACY_SETTINGS_FILE = Path.home() / ".photovault.json"  # from the program's earlier name

# Every setting and its default. A setting added in a later version simply starts at its default;
# saved values are never wiped by an update. Settings this version doesn't know are kept as they are.
DEFAULTS: dict = {
    "vault": None,                 # backup drive's Rainbarrel folder
    "labels": [],                  # names for "whose photos" (newest first)
    "last_source": None,           # folder used last time
    "default_source": "",          # always start with this folder (blank = last one used)
    "delete_source_default": False,
    "include_videos": True,        # also Live Photo motion
    "skip_png": False,             # iPhone screenshots are PNG
    "backup_every_months": 3,
    "health_every_months": 6,      # 0 = no reminder
    "dupe_distance": 6,
    "theme": "system",             # system | light | dark
    "mirror_target": "",           # second drive
    "last_version": None,          # to say "updated" once after an update
}
CHOICES = {
    "backup_every_months": {0, 1, 2, 3, 6, 12},  # 0 = no reminder
    "health_every_months": {0, 3, 6, 12},
    "dupe_distance": {2, 6, 10},
    "theme": {"system", "light", "dark"},
}
USER_SETTINGS = ["labels", "default_source", "delete_source_default", "include_videos", "skip_png",
                 "backup_every_months", "health_every_months", "dupe_distance", "theme", "mirror_target"]


class App:
    def __init__(self):
        self.token = secrets.token_urlsafe(24)
        self.lib: Library | None = None
        self.job: Progress | None = None
        self.job_thread: threading.Thread | None = None
        self.similar_groups: list[dict] = []
        self.mode = "browser"            # "window" when running as the desktop app
        self.folder_picker = None        # set by the desktop app to use the native dialog
        self.on_quit = None              # called when the user clicks Quit (browser mode)
        self.log_file: Path | None = None  # set by the desktop app
        self.lib_error: str | None = None
        self.settings = self._load_settings()
        self.updated_from = None
        if self.settings.get("last_version") != __version__:
            self.updated_from = self.settings.get("last_version") or ("1.0" if self.settings.get("vault") else None)
            self.settings["last_version"] = __version__
            self.save_settings()
        last = self.settings.get("vault")
        if last and Path(last).exists():
            try:
                vault = upgrade_legacy(Path(last))
                self.lib = Library(vault)
                if str(vault) != last:
                    self.settings["vault"] = str(vault)
                    self.save_settings()
            except Exception as e:
                self.lib = None
                self.lib_error = str(e)

    # ---------------- settings
    def _load_settings(self) -> dict:
        saved = {}
        for f in (SETTINGS_FILE, LEGACY_SETTINGS_FILE):
            try:
                saved = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    break
            except Exception:
                continue
        if not isinstance(saved, dict):
            saved = {}
        merged = {k: (v.copy() if isinstance(v, list) else v) for k, v in DEFAULTS.items()}
        merged.update(saved)
        return merged

    def save_settings(self) -> None:
        """Write to a temporary file first, then swap it in, so a crash never leaves a half-written file."""
        tmp = SETTINGS_FILE.with_name(SETTINGS_FILE.name + ".tmp")
        try:
            tmp.write_text(json.dumps(self.settings, indent=2), encoding="utf-8")
            os.replace(tmp, SETTINGS_FILE)
        except OSError:
            pass

    def update_settings(self, changes: dict) -> None:
        for key, value in changes.items():
            if key not in USER_SETTINGS:
                raise ValueError(f"Unknown setting: {key}")
            default = DEFAULTS[key]
            if isinstance(default, bool):
                value = bool(value)
            elif isinstance(default, int):
                value = int(value)
            elif isinstance(default, list):
                if not isinstance(value, list):
                    raise ValueError(f"{key} must be a list")
                value = [str(x).strip()[:60] for x in value if str(x).strip()][:20]
            elif key in ("default_source", "mirror_target", "theme"):
                value = str(value or "").strip()
            if key in CHOICES and value not in CHOICES[key]:
                raise ValueError(f"Not a valid choice for {key}.")
            self.settings[key] = value
        self.save_settings()

    def import_options(self) -> dict:
        return {"include_videos": self.settings["include_videos"], "skip_png": self.settings["skip_png"]}

    def about(self) -> dict:
        return {
            "version": __version__,
            "settings_file": str(SETTINGS_FILE),
            "log_file": str(self.log_file) if self.log_file else None,
            "program": str(Path(sys.executable).parent) if FROZEN else str(Path(__file__).resolve().parent),
            "python": platform.python_version(),
            "mode": self.mode,
        }

    # ---------------- jobs
    def busy(self) -> bool:
        return self.job is not None and not self.job.finished

    def start_job(self, title: str, fn) -> Progress:
        if self.busy():
            raise RuntimeError("Another task is still running. Wait for it to finish or cancel it.")
        prog = Progress(title=title)
        self.job = prog

        def run():
            try:
                prog.result = fn(prog)
            except Exception as e:  # report to the UI instead of crashing
                prog.error = str(e) or e.__class__.__name__
                prog.add_log(traceback.format_exc(limit=3))
            finally:
                prog.finished = True

        self.job_thread = threading.Thread(target=run, daemon=True)
        self.job_thread.start()
        return prog

    def job_state(self) -> dict | None:
        p = self.job
        if not p:
            return None
        return {
            "title": p.title, "phase": p.phase, "done": p.done, "total": p.total, "message": p.message,
            "log": p.log[-60:], "finished": p.finished, "error": p.error, "result": p.result,
            "cancelled": p.cancelled,
        }


def pick_folder(title: str) -> str | None:
    """Show the computer's native folder picker. Runs in a separate process so it is safe
    on every OS (macOS only allows windows from a main thread)."""
    if FROZEN:
        cmd = [sys.executable, "--pick-folder", title]
    else:
        cmd = [sys.executable, "-c", "from rainbarrel.__main__ import pick_folder_dialog as p; p()", title]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=600,
                             cwd=str(Path(__file__).resolve().parent.parent) if not FROZEN else None,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        return None
    path = out.stdout.strip()
    return path or None


def reveal(path: Path) -> None:
    system = platform.system()
    if system == "Windows":
        subprocess.Popen(["explorer", "/select,", str(path)])
    elif system == "Darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Rainbarrel"

        def log_message(self, *args):  # keep the console quiet
            pass

        # ---------------- plumbing
        def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, status: int = 200):
            self._send(status, json.dumps(obj, default=str).encode(), "application/json")

        def _error(self, msg: str, status: int = 400):
            self._json({"error": msg}, status)

        def _authed(self, query) -> bool:
            tok = self.headers.get("X-Token") or (query.get("t") or [""])[0]
            return secrets.compare_digest(tok, app.token)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if not n:
                return {}
            return json.loads(self.rfile.read(n) or b"{}")

        def _need_lib(self) -> Library:
            if not app.lib:
                raise LookupError("Choose your backup drive first (Home tab).")
            return app.lib

        # ---------------- GET
        def do_GET(self):
            url = urlparse(self.path)
            query = parse_qs(url.query)
            path = url.path
            if path == "/" or path.startswith("/static/"):
                return self._static(path)
            if not self._authed(query):
                return self._error("Not authorised. Re-open the app from its launcher.", 403)
            try:
                if path == "/api/state":
                    return self._json({
                        "vault": str(app.lib.vault) if app.lib else None,
                        "stats": app.lib.stats() if app.lib else None,
                        "job": app.job_state(),
                        "labels": app.settings.get("labels", []),
                        "last_source": app.settings.get("default_source") or app.settings.get("last_source"),
                        "mode": app.mode,
                        "settings": {k: app.settings[k] for k in USER_SETTINGS},
                        "version": __version__,
                        "updated_from": app.updated_from,
                        "lib_error": app.lib_error,
                    })
                if path == "/api/settings":
                    return self._json({
                        "settings": {k: app.settings[k] for k in USER_SETTINGS},
                        "layout": app.lib.layout if app.lib else None,
                        "split_media": app.lib.split_media if app.lib else None,
                        "layouts": LAYOUTS,
                        "about": app.about(),
                    })
                if path == "/api/history":
                    lib = self._need_lib()
                    return self._json(lib.history())
                if path == "/api/job":
                    return self._json({"job": app.job_state()})
                if path == "/api/similar":
                    return self._json({"groups": app.similar_groups})
                if path == "/api/quarantine":
                    lib = self._need_lib()
                    return self._json({"batches": lib.quarantine_batches()})
                if path == "/api/quarantine/items":
                    lib = self._need_lib()
                    return self._json({"items": lib.quarantine_items(query.get("batch", [""])[0])})
                if path.startswith("/api/thumb/") or path.startswith("/api/view/"):
                    lib = self._need_lib()
                    fid = int(path.rsplit("/", 1)[1])
                    data = lib.thumbnail(fid, big=path.startswith("/api/view/"))
                    if data is None:
                        return self._send(404, b"", "text/plain")
                    return self._send(200, data, "image/jpeg", {"Cache-Control": "max-age=3600"})
                return self._error("Not found", 404)
            except LookupError as e:
                return self._error(str(e), 409)
            except Exception as e:
                return self._error(f"{e.__class__.__name__}: {e}", 500)

        def _static(self, path: str):
            rel = "index.html" if path == "/" else path[len("/static/"):]
            target = (STATIC / rel).resolve()
            if STATIC.resolve() not in target.parents or not target.is_file():
                return self._send(404, b"Not found", "text/plain")
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            return self._send(200, target.read_bytes(), ctype)

        # ---------------- POST
        def do_POST(self):
            url = urlparse(self.path)
            query = parse_qs(url.query)
            if not self._authed(query):
                return self._error("Not authorised. Re-open the app from its launcher.", 403)
            try:
                body = self._body()
                return self._route_post(url.path, body)
            except LookupError as e:
                return self._error(str(e), 409)
            except (ValueError, RuntimeError, OSError) as e:
                return self._error(str(e), 400)
            except Exception as e:
                traceback.print_exc()
                return self._error(f"{e.__class__.__name__}: {e}", 500)

        def _route_post(self, path: str, body: dict):
            if path == "/api/browse":
                title = body.get("title") or "Choose a folder"
                picker = app.folder_picker or pick_folder
                return self._json({"path": picker(title)})

            if path == "/api/vault":
                if app.busy():
                    raise RuntimeError("Wait for the current task to finish first.")
                raw = (body.get("path") or "").strip()
                if not raw:
                    raise ValueError("Pick a folder or drive.")
                base = Path(raw).expanduser()
                if not base.exists():
                    raise ValueError(f"Can't find {base}. Is the drive plugged in?")
                vault = resolve_vault(base)
                if app.lib:
                    app.lib.close()
                app.lib = Library(vault)
                app.similar_groups = []
                app.lib_error = None
                app.settings["vault"] = str(vault)
                app.save_settings()
                return self._json({"vault": str(vault)})

            if path == "/api/import/preview":
                lib = self._need_lib()
                src = Path((body.get("source") or "").strip()).expanduser()
                if not src.is_dir():
                    raise ValueError("That folder doesn't exist.")
                return self._json(lib.scan_source(src, app.import_options()))

            if path == "/api/import/start":
                lib = self._need_lib()
                src = Path((body.get("source") or "").strip()).expanduser()
                label = (body.get("label") or "").strip()
                delete_source = bool(body.get("delete_source"))
                if not src.is_dir():
                    raise ValueError("That folder doesn't exist.")
                labels = [x for x in app.settings.get("labels", []) if x != label]
                if label:
                    labels.insert(0, label)
                app.settings["labels"] = labels[:10]
                app.settings["last_source"] = str(src)
                app.save_settings()
                opts = app.import_options()
                app.start_job("Backing up photos", lambda p: lib.import_folder(src, label, delete_source, p, opts))
                return self._json({"ok": True})

            if path == "/api/similar/scan":
                lib = self._need_lib()
                dist = max(0, min(int(body.get("distance", 6)), 16))

                def run(p):
                    app.similar_groups = lib.find_similar(dist, p)
                    return {"groups": len(app.similar_groups),
                            "files": sum(len(g["items"]) for g in app.similar_groups)}

                app.start_job("Finding duplicates", run)
                return self._json({"ok": True})

            if path == "/api/similar/remove":
                lib = self._need_lib()
                if app.busy():
                    raise RuntimeError("Wait for the current task to finish first.")
                ids = [int(i) for i in body.get("ids", [])]
                res = lib.quarantine(ids)
                gone = set(ids)
                for g in app.similar_groups:
                    g["items"] = [it for it in g["items"] if it["id"] not in gone]
                app.similar_groups = [g for g in app.similar_groups if len(g["items"]) > 1]
                return self._json(res)

            if path == "/api/quarantine/restore":
                lib = self._need_lib()
                n = lib.restore(batch=body.get("batch"), ids=body.get("ids"))
                return self._json({"restored": n})

            if path == "/api/quarantine/purge":
                lib = self._need_lib()
                if body.get("confirm") != "DELETE":
                    raise ValueError("Confirmation missing.")
                return self._json({"deleted": lib.purge(body["batch"])})

            if path == "/api/verify":
                lib = self._need_lib()
                app.start_job("Health check", lib.verify)
                return self._json({"ok": True})

            if path == "/api/settings":
                app.update_settings(body.get("changes") or {})
                return self._json({"settings": {k: app.settings[k] for k in USER_SETTINGS}})

            if path == "/api/settings/reset":
                keep = {k: app.settings.get(k) for k in ("vault", "labels", "last_source", "last_version")}
                app.settings = {k: (v.copy() if isinstance(v, list) else v) for k, v in DEFAULTS.items()}
                app.settings.update(keep)
                app.save_settings()
                return self._json({"ok": True})

            if path == "/api/layout":
                lib = self._need_lib()
                layout = body.get("layout")
                split = bool(body.get("split_media", lib.split_media))
                if layout not in LAYOUTS:
                    raise ValueError("Unknown folder layout.")
                if layout == lib.layout and split == lib.split_media:
                    return self._json({"ok": True, "unchanged": True})
                app.start_job("Changing folder layout", lambda p: lib.reorganize(layout, p, split))
                return self._json({"ok": True})

            if path == "/api/mirror":
                lib = self._need_lib()
                target = (body.get("target") or app.settings.get("mirror_target") or "").strip()
                if not target:
                    raise ValueError("Choose the second drive first.")
                app.settings["mirror_target"] = target
                app.save_settings()
                app.start_job("Updating second copy", lambda p: lib.mirror(Path(target), p))
                return self._json({"ok": True})

            if path == "/api/open-log":
                if app.log_file and Path(app.log_file).exists():
                    reveal(Path(app.log_file))
                else:
                    raise ValueError("There's no log file in this mode.")
                return self._json({"ok": True})

            if path == "/api/updated/dismiss":
                app.updated_from = None
                return self._json({"ok": True})

            if path == "/api/job/cancel":
                if app.job and not app.job.finished:
                    app.job.cancelled = True
                return self._json({"ok": True})

            if path == "/api/quit":
                if app.job and not app.job.finished:
                    app.job.cancelled = True
                if app.on_quit:
                    threading.Timer(0.3, app.on_quit).start()
                return self._json({"ok": True})

            if path == "/api/job/dismiss":
                if app.job and app.job.finished:
                    app.job = None
                return self._json({"ok": True})

            if path == "/api/reveal":
                lib = self._need_lib()
                row = lib.file_row(int(body["id"]))
                if row:
                    reveal(lib.path_of(row))
                return self._json({"ok": True})

            if path == "/api/open-vault":
                lib = self._need_lib()
                reveal(lib.lib_dir)
                return self._json({"ok": True})

            return self._error("Not found", 404)

    return Handler


def start_server(app: App, port: int = 0) -> tuple[ThreadingHTTPServer, str]:
    """Start the local server in a background thread. Returns (server, address with token)."""
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_port}/?t={app.token}"


def stop(app: App, httpd: ThreadingHTTPServer, wait: float = 10.0) -> None:
    """Stop any running task safely (it cleans up after itself), then the server."""
    if app.job and not app.job.finished:
        app.job.cancelled = True
        if app.job_thread:
            app.job_thread.join(wait)
    httpd.shutdown()
    httpd.server_close()
    if app.lib:
        app.lib.close()


def serve(port: int = 0, open_browser: bool = True) -> None:
    """Browser mode: the interface opens in the web browser; quit with the Quit button or Ctrl+C."""
    app = App()
    done = threading.Event()
    app.on_quit = done.set
    httpd, url = start_server(app, port)
    print("Rainbarrel is running.")
    print(f"If your browser didn't open, paste this address into it:\n  {url}")
    print("Click Quit in the app (or press Ctrl+C here) to close it.", flush=True)
    if open_browser and not os.environ.get("RAINBARREL_NO_BROWSER"):
        import webbrowser

        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        while not done.wait(0.5):
            pass
    except KeyboardInterrupt:
        pass
    finally:
        stop(app, httpd)
