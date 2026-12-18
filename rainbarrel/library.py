"""The backup library on the external drive.

Layout on the drive:
    <drive>/Rainbarrel/
        Library/<date folders>/<original file names>   (layout chosen in Settings; default YYYY/YYYY-MM)
        Quarantine/<batch>/...        duplicates you removed (restorable)
        .thumbs/                      cached previews
        vault.db                      index of every file ever backed up
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import threading
import uuid
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import media

VAULT_DIR = "Rainbarrel"
SKIP_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}
# Tag files written by photo organisers such as digiKam ("IMG_1234.HEIC.xmp" or "IMG_1234.xmp").
# They are never imported or fingerprinted; they travel with their photo when it is removed or restored.
SIDECAR_EXT = ".xmp"

# How photos are filed inside Library/, by the date they were taken. Stored in the vault itself,
# so every computer that opens the drive files photos the same way.
LAYOUTS = {
    "year-month": "2026 \\ 2026-12",
    "year-monthname": "2026 \\ 12 December",
    "month": "2026-12",
    "year": "2026",
}
DEFAULT_LAYOUT = "year-month"


def date_folder(when: datetime, layout: str) -> Path:
    if layout == "year-monthname":
        return Path(f"{when:%Y}") / f"{when:%m} {when:%B}"
    if layout == "month":
        return Path(f"{when:%Y-%m}")
    if layout == "year":
        return Path(f"{when:%Y}")
    return Path(f"{when:%Y}") / f"{when:%Y-%m}"


# With "split" on, each date folder gets these subfolders. Live Photo motion clips (the short .MOV
# that goes with a photo) get their own, so Videos holds only real videos.
PICTURES, VIDEOS, LIVE_CLIPS = "Pictures", "Videos", "Live Photo clips"


def media_folder(when: datetime, layout: str, split: bool, kind: str, live_clip: bool) -> Path:
    folder = date_folder(when, layout)
    if not split:
        return folder
    if kind != "video":
        return folder / PICTURES
    return folder / (LIVE_CLIPS if live_clip else VIDEOS)

# Version of the index (vault.db) layout. Raise it when a release changes the index, and add the
# change to MIGRATIONS. Older indexes are backed up, then upgraded in place; photos are never touched.
SCHEMA_VERSION = 3
MIGRATIONS: dict[int, list[str]] = {
    2: [],  # 1.1: adds the 'meta' table (created by SCHEMA below)
    3: [],  # 1.2: adds the 'seen' table (created by SCHEMA below)
}


class NewerVaultError(ValueError):
    """The drive was last used by a newer Rainbarrel than this one."""


SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id          INTEGER PRIMARY KEY,
    sha256      TEXT NOT NULL UNIQUE,
    size        INTEGER NOT NULL,
    rel_path    TEXT NOT NULL,
    orig_name   TEXT NOT NULL,
    kind        TEXT NOT NULL,
    taken_at    TEXT NOT NULL,
    date_source TEXT NOT NULL,
    source      TEXT,
    imported_at TEXT NOT NULL,
    pair_key    TEXT,
    status      TEXT NOT NULL DEFAULT 'active',   -- active | quarantined | deleted
    batch       TEXT,
    dhash       INTEGER,
    width       INTEGER,
    height      INTEGER,
    fp_error    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS files_status ON files(status);
CREATE INDEX IF NOT EXISTS files_pair ON files(pair_key);
CREATE TABLE IF NOT EXISTS imports (
    id          INTEGER PRIMARY KEY,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    source_path TEXT NOT NULL,
    label       TEXT,
    added       INTEGER DEFAULT 0,
    skipped     INTEGER DEFAULT 0,
    errors      INTEGER DEFAULT 0,
    bytes_added INTEGER DEFAULT 0
);
-- Fingerprints of files already read in a source folder (path, size, date), so a folder that is
-- backed up again and again (e.g. iCloud for Windows) only has its new files read in full.
CREATE TABLE IF NOT EXISTS seen (
    path   TEXT PRIMARY KEY,
    size   INTEGER NOT NULL,
    mtime  REAL NOT NULL,
    sha256 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id    INTEGER PRIMARY KEY,
    at    TEXT NOT NULL,
    kind  TEXT NOT NULL,
    info  TEXT
);
"""


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat(sep=" ")


def to_signed64(v: int) -> int:
    return v - (1 << 64) if v >= (1 << 63) else v


def to_unsigned64(v: int) -> int:
    return v + (1 << 64) if v < 0 else v


@dataclass
class Progress:
    """Shared progress object a background job updates and the UI polls."""

    title: str = ""
    phase: str = ""
    done: int = 0
    total: int = 0
    message: str = ""
    log: list[str] = field(default_factory=list)
    cancelled: bool = False
    finished: bool = False
    error: str | None = None
    result: dict | None = None

    def add_log(self, line: str) -> None:
        self.log.append(line)
        if len(self.log) > 500:
            del self.log[:100]

    def is_cancelled(self) -> bool:
        return self.cancelled


LEGACY_VAULT_DIR = "PhotoVault"  # the program's earlier name


def upgrade_legacy(p: Path) -> Path:
    """A backup made under the old name (folder 'PhotoVault') is renamed to 'Rainbarrel' in place.
    If that isn't possible (e.g. 'Rainbarrel' already exists), the old folder keeps being used."""
    p = Path(p)
    if p.name != LEGACY_VAULT_DIR or not (p / "vault.db").exists():
        return p
    target = p.with_name(VAULT_DIR)
    if target.exists():
        return p
    try:
        p.rename(target)
        return target
    except OSError:
        return p


def resolve_vault(path: str | Path) -> Path:
    """Accept either the drive (or any folder) or the Rainbarrel folder itself."""
    p = Path(path).expanduser()
    if (p / "vault.db").exists() or p.name in (VAULT_DIR, LEGACY_VAULT_DIR):
        return upgrade_legacy(p)
    if (p / LEGACY_VAULT_DIR / "vault.db").exists() and not (p / VAULT_DIR).exists():
        return upgrade_legacy(p / LEGACY_VAULT_DIR)
    return p / VAULT_DIR


class Library:
    def __init__(self, vault: Path):
        self.vault = Path(vault)
        self.lib_dir = self.vault / "Library"
        self.q_dir = self.vault / "Quarantine"
        self.thumb_dir = self.vault / ".thumbs"
        self.tmp_dir = self.vault / ".tmp"
        for d in (self.lib_dir, self.q_dir, self.thumb_dir):
            d.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        db_path = self.vault / "vault.db"
        existed = db_path.exists()
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        version = self._stored_version()
        if version > SCHEMA_VERSION:
            self.db.close()
            raise NewerVaultError(
                "This backup drive was used with a newer version of Rainbarrel. "
                "Update Rainbarrel on this computer, then try again. (Nothing was changed.)"
            )
        if existed and 0 < version < SCHEMA_VERSION:
            backup = self.vault / f"vault.db.before-upgrade-v{version}"
            if not backup.exists():
                out = sqlite3.connect(backup)
                try:
                    self.db.backup(out)
                finally:
                    out.close()
        self.db.executescript(SCHEMA)
        for v in range(max(version, 1) + 1, SCHEMA_VERSION + 1):
            for sql in MIGRATIONS.get(v, []):
                self.db.execute(sql)
        self.db.execute("INSERT INTO meta(key, value) VALUES('schema_version', ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(SCHEMA_VERSION),))
        self.db.commit()
        if not self.get_meta("library_id"):
            self.set_meta("library_id", uuid.uuid4().hex)
        if not existed:  # new drives split photos and videos; older ones keep their folders until changed
            self.set_meta("split_media", "1")

    def _stored_version(self) -> int:
        """0 = new index, 1 = from before versions were recorded (1.0), else the recorded version."""
        tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "files" not in tables:
            return 0
        if "meta" in tables:
            row = self.db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if row:
                try:
                    return int(row[0])
                except ValueError:
                    return 1
        return 1

    # ------------------------------------------------------------ settings stored on the drive
    def get_meta(self, key: str, default: str | None = None) -> str | None:
        rows = self.q("SELECT value FROM meta WHERE key=?", (key,))
        return rows[0]["value"] if rows else default

    def set_meta(self, key: str, value: str) -> None:
        self.ex("INSERT INTO meta(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value))
        self.commit()

    @property
    def layout(self) -> str:
        v = self.get_meta("layout", DEFAULT_LAYOUT)
        return v if v in LAYOUTS else DEFAULT_LAYOUT

    @property
    def split_media(self) -> bool:
        return self.get_meta("split_media", "0") == "1"

    # ------------------------------------------------------------ helpers
    def close(self) -> None:
        with self._lock:
            self.db.close()

    def q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self._lock:
            return self.db.execute(sql, args).fetchall()

    def ex(self, sql: str, args=()) -> None:
        with self._lock:
            self.db.execute(sql, args)

    def commit(self) -> None:
        with self._lock:
            self.db.commit()

    def log_event(self, kind: str, info: str) -> None:
        self.ex("INSERT INTO events(at, kind, info) VALUES(?,?,?)", (now_iso(), kind, info))
        self.commit()

    def path_of(self, row) -> Path:
        base = self.lib_dir if row["status"] == "active" else self.q_dir / row["batch"]
        return base / row["rel_path"]

    def file_row(self, file_id: int):
        rows = self.q("SELECT * FROM files WHERE id=?", (file_id,))
        return rows[0] if rows else None

    # ------------------------------------------------------------ stats
    def stats(self) -> dict:
        r = self.q(
            """SELECT
                 SUM(status='active' AND kind='image') AS photos,
                 SUM(status='active' AND kind='video') AS videos,
                 SUM(CASE WHEN status='active' THEN size ELSE 0 END) AS bytes,
                 SUM(status='quarantined') AS quarantined,
                 SUM(CASE WHEN status='quarantined' THEN size ELSE 0 END) AS q_bytes,
                 MIN(CASE WHEN status='active' THEN taken_at END) AS oldest,
                 MAX(CASE WHEN status='active' THEN taken_at END) AS newest
               FROM files"""
        )[0]
        try:
            du = shutil.disk_usage(self.vault)
            free, total = du.free, du.total
        except OSError:
            free = total = 0
        imports = [dict(x) for x in self.q("SELECT * FROM imports ORDER BY id DESC LIMIT 8")]
        last_verify = self.q("SELECT at, info FROM events WHERE kind='verify' ORDER BY id DESC LIMIT 1")
        last_mirror = self.q("SELECT at, info FROM events WHERE kind='mirror' ORDER BY id DESC LIMIT 1")
        by_source = [
            dict(x)
            for x in self.q(
                """SELECT COALESCE(source,'(unlabeled)') AS source, COUNT(*) AS n, MAX(imported_at) AS last,
                          MAX(CASE WHEN date_source IN ('exif','video','filename') AND taken_at <= ?
                                   THEN taken_at END) AS newest_taken
                   FROM files WHERE status='active' GROUP BY source ORDER BY n DESC""",
                # only trust dates from the camera or the file name, never a download date, and none in the future
                (datetime.now().replace(microsecond=0).isoformat(sep=" "),),
            )
        ]
        return {
            "vault": str(self.vault),
            "photos": r["photos"] or 0,
            "videos": r["videos"] or 0,
            "bytes": r["bytes"] or 0,
            "quarantined": r["quarantined"] or 0,
            "q_bytes": r["q_bytes"] or 0,
            "oldest": r["oldest"],
            "newest": r["newest"],
            "disk_free": free,
            "disk_total": total,
            "imports": imports,
            "by_source": by_source,
            "last_verify": dict(last_verify[0]) if last_verify else None,
            "last_mirror": dict(last_mirror[0]) if last_mirror else None,
            "layout": self.layout,
        }

    def history(self) -> dict:
        imports = [dict(x) for x in self.q("SELECT * FROM imports ORDER BY id DESC")]
        events = [dict(x) for x in self.q("SELECT at, kind, info FROM events ORDER BY id DESC LIMIT 500")]
        return {"imports": imports, "events": events}

    # ------------------------------------------------------------ import
    def scan_source(self, source: Path, options: dict | None = None) -> dict:
        """Quick look at a folder before importing: counts and sizes only."""
        photos = videos = zips = 0
        size = 0
        for p in self._walk(source):
            if p.suffix.lower() == ".zip":
                zips += 1
                size += p.stat().st_size
                continue
            k = _wanted_kind(p, options)
            if k == "image":
                photos += 1
            elif k == "video":
                videos += 1
            else:
                continue
            size += p.stat().st_size
        try:
            free = shutil.disk_usage(self.vault).free
        except OSError:
            free = 0
        return {"photos": photos, "videos": videos, "zips": zips, "bytes": size, "disk_free": free}

    def _walk(self, source: Path):
        vault = self.vault.resolve()
        for dirpath, dirnames, filenames in os.walk(source):
            dp = Path(dirpath)
            # never import from our own vault, or hidden/system folders
            dirnames[:] = [
                d for d in dirnames
                if not d.startswith(".") and d not in ("$RECYCLE.BIN", "System Volume Information")
                and (dp / d).resolve() != vault
            ]
            for name in sorted(filenames):
                if name in SKIP_NAMES or name.startswith("._"):
                    continue
                yield dp / name

    def import_folder(self, source: Path, label: str, delete_source: bool, prog: Progress,
                      options: dict | None = None) -> dict:
        """options: include_videos (default True), skip_png (default False)."""
        source = Path(source)
        if not source.is_dir():
            raise ValueError(f"Folder not found: {source}")
        if self.vault.resolve() in [source.resolve(), *source.resolve().parents]:
            raise ValueError("That folder is inside the backup itself. Pick the folder with your new photos.")
        if delete_source and is_cloud_synced(source):
            raise ValueError("“Delete after copying” can't be used on an iCloud folder: deleting there can delete "
                             "the photos from iCloud. Untick it and try again.")

        started = now_iso()
        cur = self.db.execute(
            "INSERT INTO imports(started_at, source_path, label) VALUES(?,?,?)", (started, str(source), label)
        )
        import_id = cur.lastrowid
        self.commit()
        totals = {"added": 0, "skipped": 0, "errors": 0, "bytes_added": 0, "ignored": 0}

        prog.phase = "Looking for photos and videos"
        files, zips = [], []
        for p in self._walk(source):
            if p.suffix.lower() == ".zip":
                zips.append(p)
            elif _wanted_kind(p, options):
                files.append(p)
            elif p.suffix.lower() not in (".aae", SIDECAR_EXT):
                totals["ignored"] += 1

        try:
            # zip archives (what iCloud.com gives you for multi-photo downloads)
            for zi, zp in enumerate(zips, 1):
                if prog.is_cancelled():
                    break
                prog.phase = f"Unpacking {zp.name} ({zi}/{len(zips)})"
                self.tmp_dir.mkdir(exist_ok=True)
                tmp = Path(tempfile.mkdtemp(prefix="zip_", dir=self.tmp_dir))
                try:
                    try:
                        with zipfile.ZipFile(zp) as zf:
                            _safe_extract(zf, tmp)
                    except zipfile.BadZipFile:
                        prog.add_log(f"⚠ Not a valid zip, skipped: {zp.name}")
                        totals["errors"] += 1
                        continue
                    inner = [p for p in self._walk(tmp) if _wanted_kind(p, options)]
                    self._import_files(inner, f"{zp.name}", label, False, prog, totals)
                    if delete_source and not prog.is_cancelled():
                        zp.unlink()
                finally:
                    shutil.rmtree(tmp, ignore_errors=True)

            if not prog.is_cancelled():
                self._import_files(files, None, label, delete_source, prog, totals)
        finally:
            self.ex(
                "UPDATE imports SET finished_at=?, added=?, skipped=?, errors=?, bytes_added=? WHERE id=?",
                (now_iso(), totals["added"], totals["skipped"], totals["errors"], totals["bytes_added"], import_id),
            )
            self.commit()
        totals["cancelled"] = prog.is_cancelled()
        return totals

    def _import_files(self, files, zip_name, label, delete_source, prog: Progress, totals) -> None:
        # Group Live Photo pairs (IMG_1234.HEIC + IMG_1234.MOV) so they stay together.
        groups: dict[tuple, list[Path]] = defaultdict(list)
        for p in files:
            stem = p.stem.upper()
            if stem.endswith("_HEVC"):
                stem = stem[:-5]
            groups[(str(p.parent), stem)].append(p)

        prog.phase = f"Copying from {zip_name}" if zip_name else "Copying to backup drive"
        prog.done, prog.total = 0, len(files)
        pending_commit = 0
        layout, split = self.layout, self.split_media

        for members in groups.values():
            if prog.is_cancelled():
                return
            members.sort(key=lambda p: (media.kind_of(p) != "image", p.name))

            # fingerprint first, so we know which ones are new
            todo = []
            for p in members:
                try:
                    digest = self._fingerprint(p, prog, remember=zip_name is None)
                except InterruptedError:
                    return
                except OSError as e:
                    totals["errors"] += 1
                    prog.add_log(f"⚠ Could not read {p.name}: {e}")
                    prog.done += 1
                    continue
                if self.q("SELECT 1 FROM files WHERE sha256=?", (digest,)):
                    totals["skipped"] += 1
                    prog.done += 1
                    if delete_source:
                        _try_unlink(p)
                    continue
                todo.append((p, digest))
            if not todo:
                continue

            try:
                when, how = media.capture_date(members[0])
            except Exception:
                when, how = datetime.fromtimestamp(members[0].stat().st_mtime), "file-date"
            has_photo = any(media.kind_of(m) == "image" for m in members)
            folders = {p: media_folder(when, layout, split, media.kind_of(p), has_photo) for p, _ in todo}
            pair_key = uuid.uuid4().hex[:12] if len(members) > 1 else None
            suffix = self._free_suffix([(folders[p], p.name) for p, _ in todo])
            for p, digest in todo:
                if prog.is_cancelled():
                    return
                name = _with_suffix(p.name, suffix)
                rel = folders[p] / name
                dest = self.lib_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                part = dest.with_name(dest.name + ".partial")
                try:
                    written = media.copy_with_hash(p, part, prog.is_cancelled)
                    check = media.sha256_file(part)  # read back from the drive
                    if written != digest or check != digest:
                        raise OSError("copy check failed (file changed or drive error)")
                    os.replace(part, dest)
                except InterruptedError:
                    _try_unlink(part)
                    return
                except OSError as e:
                    _try_unlink(part)
                    totals["errors"] += 1
                    prog.add_log(f"⚠ Failed to copy {p.name}: {e}")
                    prog.done += 1
                    if "No space" in str(e) or getattr(e, "errno", None) == 28:
                        raise OSError("The backup drive is full.") from e
                    continue
                size = dest.stat().st_size
                self.ex(
                    """INSERT INTO files(sha256,size,rel_path,orig_name,kind,taken_at,date_source,source,
                                         imported_at,pair_key) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (digest, size, rel.as_posix(), p.name, media.kind_of(p), when.isoformat(sep=" "), how,
                     label or None, now_iso(), pair_key),
                )
                totals["added"] += 1
                totals["bytes_added"] += size
                prog.done += 1
                pending_commit += 1
                if pending_commit >= 25:
                    self.commit()
                    pending_commit = 0
                if delete_source:
                    _try_unlink(p)
            prog.message = f"{totals['added']} added, {totals['skipped']} already backed up"
        self.commit()

    def _fingerprint(self, p: Path, prog: Progress, remember: bool) -> str:
        """SHA-256 of a source file. A file seen before with the same size and date is not read again."""
        st = p.stat()
        key = os.path.normcase(str(p.resolve()))
        if remember:
            row = self.q("SELECT size, mtime, sha256 FROM seen WHERE path=?", (key,))
            if row and row[0]["size"] == st.st_size and abs(row[0]["mtime"] - st.st_mtime) < 0.001:
                return row[0]["sha256"]
        digest = media.sha256_file(p, prog.is_cancelled)
        if remember:
            self.ex("INSERT INTO seen(path, size, mtime, sha256) VALUES(?,?,?,?) ON CONFLICT(path) DO UPDATE SET "
                    "size=excluded.size, mtime=excluded.mtime, sha256=excluded.sha256",
                    (key, st.st_size, st.st_mtime, digest))
        return digest

    def _free_suffix(self, targets: list[tuple[Path, str]]) -> str:
        """Pick one suffix ('' or '~2', '~3'…) that is free for every file in a group (folder, name)."""
        n = 1
        while True:
            suffix = "" if n == 1 else f"~{n}"
            clash = False
            for folder, name in targets:
                rel = (folder / _with_suffix(name, suffix)).as_posix()
                if (self.lib_dir / rel).exists() or self.q("SELECT 1 FROM files WHERE rel_path=?", (rel,)):
                    clash = True
                    break
            if not clash:
                return suffix
            n += 1

    # ------------------------------------------------------------ change folder layout
    def reorganize(self, layout: str, prog: Progress, split: bool | None = None) -> dict:
        """Move every file (including removed items) into the folders of a new layout.
        Safe to cancel and run again: each move is recorded as it happens."""
        if layout not in LAYOUTS:
            raise ValueError("Unknown folder layout.")
        if split is None:
            split = self.split_media
        self.set_meta("layout", layout)
        self.set_meta("split_media", "1" if split else "0")
        rows = self.q("SELECT * FROM files WHERE status IN ('active','quarantined') ORDER BY id")
        groups: dict = defaultdict(list)
        for r in rows:
            groups[r["pair_key"] or f"id{r['id']}"].append(r)
        prog.phase = "Moving files into the new folders"
        prog.done, prog.total = 0, len(rows)
        moved = 0
        for members in groups.values():
            if prog.is_cancelled():
                break
            when = datetime.fromisoformat(members[0]["taken_at"])
            has_photo = any(m["kind"] == "image" for m in members)
            target = {m["id"]: media_folder(when, layout, split, m["kind"], has_photo) for m in members}
            if all(Path(m["rel_path"]).parent == target[m["id"]] for m in members):
                prog.done += len(members)
                continue
            own = {m["id"] for m in members}
            n = 1
            while True:  # one free name suffix for the whole Live Photo pair
                suffix = "" if n == 1 else f"~{n}"
                clash = False
                for m in members:
                    rel = (target[m["id"]] / _with_suffix(m["orig_name"], suffix)).as_posix()
                    other = self.q("SELECT id FROM files WHERE rel_path=? AND status!='deleted'", (rel,))
                    if any(o["id"] not in own for o in other) or (
                        (self.lib_dir / rel).exists() and rel != m["rel_path"]
                    ):
                        clash = True
                        break
                if not clash:
                    break
                n += 1
            for m in members:
                rel = (target[m["id"]] / _with_suffix(m["orig_name"], suffix)).as_posix()
                src = self.path_of(m)
                base = self.lib_dir if m["status"] == "active" else self.q_dir / m["batch"]
                dst = base / rel
                if src.exists() and src != dst:
                    if dst.exists():
                        prog.add_log(f"⚠ Skipped {m['rel_path']}: something is already at {rel}")
                        prog.done += 1
                        continue
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(src), str(dst))
                    _move_sidecars(src, dst)
                    moved += 1
                self.ex("UPDATE files SET rel_path=? WHERE id=?", (rel, m["id"]))
                prog.done += 1
            self.commit()
            prog.message = f"{moved} files moved"
        self.commit()
        _prune_empty_dirs(self.lib_dir)
        _prune_empty_dirs(self.q_dir)
        how = LAYOUTS[layout] + (" with Pictures / Videos / Live Photo clips" if split else "")
        self.log_event("reorganize", f"New layout {how}: {moved} files moved")
        return {"moved": moved, "cancelled": prog.is_cancelled()}

    # ------------------------------------------------------------ second copy
    def mirror(self, target: Path, prog: Progress) -> dict:
        """Make (or update) an exact copy of this backup on another drive. The copy is a complete
        Rainbarrel backup itself: if this drive fails, open the other one in Rainbarrel."""
        target = Path(target).expanduser()
        if not target.exists():
            raise ValueError(f"Can't find {target}. Is the second drive plugged in?")
        dest = resolve_vault(target)
        me = self.vault.resolve()
        d = dest.resolve()
        if d == me or me in d.parents or d in me.parents:
            raise ValueError("Pick a different drive. The second copy can't go inside this backup.")
        if os.stat(target).st_dev == os.stat(self.vault).st_dev and not os.environ.get("RAINBARREL_ALLOW_SAME_DRIVE"):
            raise ValueError("That's the same drive as your backup. A second copy only helps on a different drive.")
        if d.exists() and any(d.iterdir()):
            if not (d / "vault.db").exists():
                raise ValueError(f"{dest} already has other files in it. Pick another drive or folder.")
            other = sqlite3.connect(d / "vault.db")
            try:
                row = other.execute("SELECT value FROM meta WHERE key='library_id'").fetchone()
            except sqlite3.Error:
                row = None
            finally:
                other.close()
            if not row or row[0] != self.get_meta("library_id"):
                raise ValueError(f"{dest} holds a different Rainbarrel backup. Pick another drive.")

        prog.phase = "Comparing the two drives"
        wanted: dict[str, Path] = {}
        for top in (self.lib_dir, self.q_dir):
            for p in self._walk(top):
                if not p.name.endswith(".partial"):
                    wanted[p.relative_to(self.vault).as_posix()] = p
        hashes = {}
        for r in self.q("SELECT * FROM files WHERE status IN ('active','quarantined')"):
            hashes[self.path_of(r).relative_to(self.vault).as_posix()] = r["sha256"]

        copied = same = removed = errors = 0
        copied_bytes = 0
        prog.phase = "Copying new and changed files"
        prog.done, prog.total = 0, len(wanted)
        for rel, src in wanted.items():
            if prog.is_cancelled():
                break
            dst = dest / rel
            try:
                st = src.stat()
                if dst.exists():
                    dt = dst.stat()
                    if dt.st_size == st.st_size and abs(dt.st_mtime - st.st_mtime) <= 2:
                        same += 1
                        prog.done += 1
                        continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                part = dst.with_name(dst.name + ".partial")
                try:
                    digest = media.copy_with_hash(src, part, prog.is_cancelled)
                    check = media.sha256_file(part)
                    expected = hashes.get(rel, digest)
                    if digest != expected or check != expected:
                        raise OSError("copy check failed (file damaged on this drive, or a drive error)")
                    os.utime(part, (st.st_atime, st.st_mtime))
                    os.replace(part, dst)
                except BaseException:
                    _try_unlink(part)
                    raise
                copied += 1
                copied_bytes += st.st_size
            except InterruptedError:
                break
            except OSError as e:
                errors += 1
                prog.add_log(f"⚠ {rel}: {e}")
                if "No space" in str(e) or getattr(e, "errno", None) == 28:
                    raise OSError("The second drive is full.") from e
            prog.done += 1
            prog.message = f"{copied} copied, {same} already there"

        if not prog.is_cancelled():
            prog.phase = "Removing files that are no longer in the backup"
            for top in ("Library", "Quarantine"):
                root = dest / top
                if not root.exists():
                    continue
                for p in list(self._walk(root)):
                    if p.relative_to(dest).as_posix() not in wanted:
                        _try_unlink(p)
                        removed += 1
                _prune_empty_dirs(root)
            prog.phase = "Copying the index"
            tmp = dest / "vault.db.partial"
            _try_unlink(tmp)
            out = sqlite3.connect(tmp)
            try:
                with self._lock:
                    self.db.commit()
                    self.db.backup(out)
            finally:
                out.close()
            os.replace(tmp, dest / "vault.db")

        result = {"target": str(dest), "copied": copied, "same": same, "removed": removed, "errors": errors,
                  "bytes": copied_bytes, "cancelled": prog.is_cancelled()}
        if not prog.is_cancelled():
            self.log_event("mirror", f"{dest}: {copied} copied, {removed} removed, {errors} problems")
        return result

    # ------------------------------------------------------------ duplicates
    def fingerprint_all(self, prog: Progress) -> None:
        rows = self.q(
            """SELECT id, rel_path, status, batch FROM files
               WHERE status='active' AND kind='image' AND dhash IS NULL AND fp_error=0"""
        )
        decodable = [r for r in rows if Path(r["rel_path"]).suffix.lower() in media.DECODABLE_EXT]
        prog.phase = "Analyzing photos (first time takes a while; results are saved)"
        prog.done, prog.total = 0, len(decodable)
        for i, r in enumerate(decodable, 1):
            if prog.is_cancelled():
                break
            try:
                h, w, ht = media.fingerprint(self.path_of(r))
                self.ex("UPDATE files SET dhash=?, width=?, height=? WHERE id=?", (to_signed64(h), w, ht, r["id"]))
            except Exception as e:
                self.ex("UPDATE files SET fp_error=1 WHERE id=?", (r["id"],))
                prog.add_log(f"⚠ Could not read {r['rel_path']}: {e}")
            prog.done = i
            if i % 50 == 0:
                self.commit()
        self.commit()

    def find_similar(self, max_distance: int, prog: Progress) -> list[dict]:
        import numpy as np

        self.fingerprint_all(prog)
        if prog.is_cancelled():
            return []
        rows = self.q(
            """SELECT * FROM files WHERE status='active' AND kind='image' AND dhash IS NOT NULL
               ORDER BY taken_at"""
        )
        prog.phase = "Comparing photos"
        n = len(rows)
        prog.done, prog.total = 0, n
        if n < 2:
            return []
        hashes = np.array([to_unsigned64(r["dhash"]) for r in rows], dtype=np.uint64)
        aspect = np.array([(r["width"] or 1) / max(r["height"] or 1, 1) for r in rows])
        ones = _popcount(hashes)
        # near-blank images (all black/white) hash alike even when different; only match them exactly
        plain = (ones <= 3) | (ones >= 61)

        parent = list(range(n))

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        for i in range(n - 1):
            if prog.is_cancelled():
                return []
            d = _popcount(hashes[i + 1:] ^ hashes[i])
            limit = 0 if plain[i] else max_distance
            close = np.nonzero(d <= limit)[0]
            for j in close:
                j = int(j) + i + 1
                a, b = aspect[i], aspect[j]
                if abs(a - b) / max(a, b) > 0.08:  # different crop/orientation -> not the same shot
                    continue
                ra, rb = find(i), find(j)
                if ra != rb:
                    parent[rb] = ra
            if i % 200 == 0:
                prog.done = i
        prog.done = n

        clusters: dict[int, list] = defaultdict(list)
        for i in range(n):
            clusters[find(i)].append(rows[i])
        groups = []
        for members in clusters.values():
            if len(members) < 2:
                continue
            members.sort(key=_keeper_rank)
            exact = len({m["dhash"] for m in members}) == 1 and len({(m["width"], m["height"]) for m in members}) == 1
            groups.append({
                "exact_look": exact,
                "items": [
                    {
                        "id": m["id"],
                        "name": Path(m["rel_path"]).name,
                        "rel_path": m["rel_path"],
                        "size": m["size"],
                        "width": m["width"],
                        "height": m["height"],
                        "taken_at": m["taken_at"],
                        "source": m["source"],
                        "live": bool(m["pair_key"]),
                        "keep": idx == 0,
                    }
                    for idx, m in enumerate(members)
                ],
            })
        groups.sort(key=lambda g: g["items"][0]["taken_at"], reverse=True)
        return groups

    # ------------------------------------------------------------ quarantine
    def quarantine(self, ids: list[int]) -> dict:
        """Move files (and their Live Photo partners) out of the library into a restorable batch."""
        batch = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        moved, missing = 0, 0
        targets: dict[int, sqlite3.Row] = {}
        for fid in ids:
            row = self.file_row(int(fid))
            if not row or row["status"] != "active":
                continue
            targets[row["id"]] = row
            if row["pair_key"]:
                for partner in self.q(
                    "SELECT * FROM files WHERE pair_key=? AND status='active'", (row["pair_key"],)
                ):
                    targets[partner["id"]] = partner
        for row in targets.values():
            src = self.lib_dir / row["rel_path"]
            dst = self.q_dir / batch / row["rel_path"]
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.exists():
                shutil.move(str(src), str(dst))
                moved += 1
            else:
                missing += 1
            _move_sidecars(src, dst)
            self.ex("UPDATE files SET status='quarantined', batch=? WHERE id=?", (batch, row["id"]))
        self.commit()
        if moved or missing:
            self.log_event("quarantine", f"{batch}: {moved} files")
        _prune_empty_dirs(self.lib_dir)
        return {"batch": batch, "moved": moved, "missing": missing}

    def quarantine_batches(self) -> list[dict]:
        return [
            dict(r)
            for r in self.q(
                """SELECT batch, COUNT(*) AS n, SUM(size) AS bytes FROM files
                   WHERE status='quarantined' GROUP BY batch ORDER BY batch DESC"""
            )
        ]

    def quarantine_items(self, batch: str) -> list[dict]:
        return [
            {"id": r["id"], "name": Path(r["rel_path"]).name, "rel_path": r["rel_path"], "size": r["size"],
             "kind": r["kind"], "taken_at": r["taken_at"]}
            for r in self.q("SELECT * FROM files WHERE status='quarantined' AND batch=? ORDER BY taken_at", (batch,))
        ]

    def restore(self, batch: str | None = None, ids: list[int] | None = None) -> int:
        if ids:
            rows = [r for i in ids if (r := self.file_row(int(i))) and r["status"] == "quarantined"]
            # bring Live Photo partners back too
            extra = []
            for r in rows:
                if r["pair_key"]:
                    extra += self.q(
                        "SELECT * FROM files WHERE pair_key=? AND status='quarantined'", (r["pair_key"],)
                    )
            rows = list({r["id"]: r for r in rows + extra}.values())
        else:
            rows = self.q("SELECT * FROM files WHERE status='quarantined' AND batch=?", (batch,))
        n = 0
        for r in rows:
            src = self.q_dir / r["batch"] / r["rel_path"]
            dst = self.lib_dir / r["rel_path"]
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.exists():
                if dst.exists():
                    raise OSError(f"A different file already exists at {r['rel_path']}")
                shutil.move(str(src), str(dst))
            _move_sidecars(src, dst)
            self.ex("UPDATE files SET status='active', batch=NULL WHERE id=?", (r["id"],))
            n += 1
        self.commit()
        _prune_empty_dirs(self.q_dir)
        return n

    def purge(self, batch: str) -> int:
        """Permanently delete a quarantine batch. The fingerprints are kept, so those exact files
        are recognised and skipped if they show up in a future import."""
        rows = self.q("SELECT * FROM files WHERE status='quarantined' AND batch=?", (batch,))
        for r in rows:
            _try_unlink(self.q_dir / batch / r["rel_path"])
            _try_unlink(self.thumb_dir / f"{r['sha256']}.jpg")
            self.ex("UPDATE files SET status='deleted' WHERE id=?", (r["id"],))
        self.commit()
        shutil.rmtree(self.q_dir / batch, ignore_errors=True)
        self.log_event("purge", f"{batch}: {len(rows)} files")
        return len(rows)

    # ------------------------------------------------------------ health check
    def verify(self, prog: Progress) -> dict:
        rows = self.q("SELECT * FROM files WHERE status IN ('active','quarantined')")
        prog.phase = "Re-reading every file to check it is intact"
        prog.done, prog.total = 0, len(rows)
        missing, damaged = [], []
        known = set()
        for i, r in enumerate(rows, 1):
            if prog.is_cancelled():
                return {"cancelled": True}
            p = self.path_of(r)
            known.add(os.path.normcase(str(p.resolve())))
            if not p.exists():
                missing.append(r["rel_path"])
                prog.add_log(f"✗ Missing: {r['rel_path']}")
            else:
                try:
                    if media.sha256_file(p, prog.is_cancelled) != r["sha256"]:
                        damaged.append(r["rel_path"])
                        prog.add_log(f"✗ Damaged (contents changed): {r['rel_path']}")
                except InterruptedError:
                    return {"cancelled": True}
                except OSError:
                    damaged.append(r["rel_path"])
                    prog.add_log(f"✗ Unreadable: {r['rel_path']}")
            prog.done = i
        prog.phase = "Looking for files added outside the app"
        untracked = []
        for p in self._walk(self.lib_dir):
            if p.name.endswith(".partial") or p.suffix.lower() == SIDECAR_EXT:
                continue
            if os.path.normcase(str(p.resolve())) not in known:
                untracked.append(str(p.relative_to(self.lib_dir)))
        result = {"checked": len(rows), "missing": missing, "damaged": damaged, "untracked": untracked[:500],
                  "untracked_count": len(untracked)}
        self.log_event(
            "verify",
            f"{len(rows)} checked, {len(missing)} missing, {len(damaged)} damaged, {len(untracked)} untracked",
        )
        return result

    # ------------------------------------------------------------ thumbnails
    def thumbnail(self, file_id: int, big: bool = False) -> bytes | None:
        row = self.file_row(file_id)
        if not row or row["status"] == "deleted":
            return None
        p = self.path_of(row)
        if row["kind"] != "image" or p.suffix.lower() not in media.DECODABLE_EXT:
            return None
        if big:
            return media.thumbnail_jpeg(p, 1600)
        cache = self.thumb_dir / f"{row['sha256']}.jpg"
        if cache.exists():
            return cache.read_bytes()
        data = media.thumbnail_jpeg(p, 360)
        try:
            cache.write_bytes(data)
        except OSError:
            pass
        return data


# ---------------------------------------------------------------- module helpers

def _keeper_rank(m):
    """Best copy first: most pixels, then biggest file, then original HEIC over converted JPEG, then oldest."""
    pixels = (m["width"] or 0) * (m["height"] or 0)
    heic = Path(m["rel_path"]).suffix.lower() in (".heic", ".heif")
    return (-pixels, -m["size"], not heic, m["imported_at"], m["id"])


def _popcount(arr):
    import numpy as np

    if hasattr(np, "bitwise_count"):
        return np.bitwise_count(arr)
    return np.unpackbits(arr.view(np.uint8).reshape(-1, 8), axis=1).sum(axis=1)


def _with_suffix(name: str, suffix: str) -> str:
    if not suffix:
        return name
    stem, dot, ext = name.rpartition(".")
    return f"{stem}{suffix}.{ext}" if dot else name + suffix


def _try_unlink(p: Path) -> None:
    try:
        Path(p).unlink()
    except OSError:
        pass


def _safe_extract(zf: zipfile.ZipFile, dest: Path) -> None:
    dest = dest.resolve()
    for info in zf.infolist():
        target = (dest / info.filename).resolve()
        if dest not in target.parents and target != dest:
            continue  # skip entries that try to escape the folder
        if info.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as src, open(target, "wb") as out:
            shutil.copyfileobj(src, out, media.CHUNK)
        # keep the photo's date from the zip, for files without EXIF
        try:
            ts = datetime(*info.date_time).timestamp()
            os.utime(target, (ts, ts))
        except (ValueError, OverflowError):
            pass


def is_cloud_synced(folder: Path) -> bool:
    """True for folders kept in sync with iCloud, where deleting a file can delete it from iCloud too."""
    parts = [x.lower() for x in Path(folder).resolve().parts]
    return any("icloud" in x for x in parts)


def _wanted_kind(p: Path, options: dict | None) -> str | None:
    k = media.kind_of(p)
    opts = options or {}
    if k == "video" and not opts.get("include_videos", True):
        return None
    if k == "image" and opts.get("skip_png") and p.suffix.lower() == ".png":
        return None
    return k


def _sidecars(photo: Path) -> list[Path]:
    """Tag files that belong to a photo, in either common naming style."""
    found = []
    for folder_entry in (photo.parent.iterdir() if photo.parent.is_dir() else []):
        n = folder_entry.name.lower()
        if not n.endswith(SIDECAR_EXT) or not folder_entry.is_file():
            continue
        if n in (photo.name.lower() + SIDECAR_EXT, photo.stem.lower() + SIDECAR_EXT):
            found.append(folder_entry)
    return found


def _move_sidecars(src_photo: Path, dst_photo: Path) -> None:
    """Move a photo's tag files next to its new location. Never overwrites an existing one."""
    for sc in _sidecars(src_photo):
        target = dst_photo.parent / (dst_photo.name + sc.name[len(src_photo.name):]
                                     if sc.name.lower().startswith(src_photo.name.lower())
                                     else dst_photo.stem + sc.name[len(src_photo.stem):])
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(sc), str(target))
        except OSError:
            pass


def _prune_empty_dirs(root: Path) -> None:
    for dirpath, _dirs, _files in os.walk(root, topdown=False):
        p = Path(dirpath)
        if p == root:
            continue
        try:
            p.rmdir()
        except OSError:
            pass


ProgressFn = Callable[[Progress], None]
