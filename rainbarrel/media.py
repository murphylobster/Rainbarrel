"""File-level helpers: hashing, capture dates, image fingerprints, thumbnails."""

from __future__ import annotations

import hashlib
import io
import os
import re
import struct
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageOps

try:  # HEIC/HEIF support (iPhone default format)
    from pillow_heif import register_heif_opener

    register_heif_opener()
    HEIF_OK = True
except Exception:  # pragma: no cover
    HEIF_OK = False

Image.MAX_IMAGE_PIXELS = 400_000_000

IMAGE_EXT = {
    ".heic", ".heif", ".jpg", ".jpeg", ".png", ".gif", ".tif", ".tiff", ".webp",
    ".bmp", ".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf",
}
VIDEO_EXT = {".mov", ".mp4", ".m4v", ".avi", ".3gp", ".mts", ".m2ts", ".mkv"}
# Formats Pillow can decode for fingerprints/thumbnails (RAW files are backed up but not compared).
DECODABLE_EXT = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".gif", ".tif", ".tiff", ".webp", ".bmp"}
MEDIA_EXT = IMAGE_EXT | VIDEO_EXT

CHUNK = 1024 * 1024


def kind_of(path: Path) -> str | None:
    ext = path.suffix.lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext in VIDEO_EXT:
        return "video"
    return None


def sha256_file(path: Path, cancel=None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            if cancel is not None and cancel():
                raise InterruptedError
            block = f.read(CHUNK)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def copy_with_hash(src: Path, dst: Path, cancel=None) -> str:
    """Copy src to dst and return the sha256 of what was written."""
    h = hashlib.sha256()
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        while True:
            if cancel is not None and cancel():
                raise InterruptedError
            block = fin.read(CHUNK)
            if not block:
                break
            fout.write(block)
            h.update(block)
        fout.flush()
        os.fsync(fout.fileno())
    st = src.stat()
    os.utime(dst, (st.st_atime, st.st_mtime))
    return h.hexdigest()


# ---------------------------------------------------------------- capture date

_EXIF_FMT = "%Y:%m:%d %H:%M:%S"
_NAME_PATTERNS = [
    re.compile(r"(?<!\d)(20\d{2}|19\d{2})(\d{2})(\d{2})[_\-T ]?(\d{2})(\d{2})(\d{2})(?!\d)"),
    re.compile(r"(?<!\d)(20\d{2}|19\d{2})-(\d{2})-(\d{2})[ _T.](\d{2})[.\-:](\d{2})[.\-:](\d{2})"),
    re.compile(r"(?<!\d)(20\d{2}|19\d{2})-(\d{2})-(\d{2})(?!\d)"),
]


def _valid(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.year < 1990 or dt > datetime.now().replace(year=datetime.now().year + 1):
        return None
    return dt


def exif_date(img: Image.Image) -> datetime | None:
    try:
        exif = img.getexif()
    except Exception:
        return None
    candidates = []
    try:
        sub = exif.get_ifd(0x8769)
        candidates += [sub.get(36867), sub.get(36868)]  # DateTimeOriginal, DateTimeDigitized
    except Exception:
        pass
    candidates.append(exif.get(306))  # DateTime
    for raw in candidates:
        if not raw:
            continue
        if isinstance(raw, bytes):
            raw = raw.decode("ascii", "ignore")
        try:
            return _valid(datetime.strptime(str(raw).strip("\x00 ")[:19], _EXIF_FMT))
        except ValueError:
            continue
    return None


def quicktime_date(path: Path) -> datetime | None:
    """Read creation_time from the 'mvhd' box of a MOV/MP4 (seconds since 1904, UTC)."""
    try:
        with open(path, "rb") as f:
            size_total = os.fstat(f.fileno()).st_size
            moov = _find_box(f, 0, size_total, b"moov")
            if moov is None:
                return None
            mvhd = _find_box(f, moov[0], moov[1], b"mvhd")
            if mvhd is None:
                return None
            f.seek(mvhd[0])
            version = f.read(1)[0]
            f.read(3)
            if version == 1:
                secs = struct.unpack(">Q", f.read(8))[0]
            else:
                secs = struct.unpack(">I", f.read(4))[0]
            if secs == 0:
                return None
            unix = secs - 2082844800
            dt = datetime.fromtimestamp(unix, tz=timezone.utc).astimezone().replace(tzinfo=None)
            return _valid(dt)
    except Exception:
        return None


def _find_box(f, start: int, end: int, name: bytes):
    """Return (payload_start, payload_end) of the first child box called `name`."""
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        header = f.read(8)
        if len(header) < 8:
            return None
        size, typ = struct.unpack(">I4s", header)
        hdr = 8
        if size == 1:
            size = struct.unpack(">Q", f.read(8))[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr:
            return None
        if typ == name:
            return pos + hdr, pos + size
        pos += size
    return None


def filename_date(name: str) -> datetime | None:
    for pat in _NAME_PATTERNS:
        m = pat.search(name)
        if not m:
            continue
        parts = [int(x) for x in m.groups()]
        try:
            return _valid(datetime(*parts))
        except ValueError:
            continue
    return None


def capture_date(path: Path) -> tuple[datetime, str]:
    """Best guess of when the photo/video was taken, plus where the guess came from."""
    kind = kind_of(path)
    if kind == "image" and path.suffix.lower() in DECODABLE_EXT | {".dng"}:
        try:
            with Image.open(path) as img:
                dt = exif_date(img)
            if dt:
                return dt, "exif"
        except Exception:
            pass
    if kind == "video":
        dt = quicktime_date(path)
        if dt:
            return dt, "video"
    dt = filename_date(path.name)
    if dt:
        return dt, "filename"
    return datetime.fromtimestamp(path.stat().st_mtime), "file-date"


# ---------------------------------------------------------------- fingerprints

def fingerprint(path: Path) -> tuple[int, int, int]:
    """Return (dhash64, width, height). dHash survives resizing and re-compression."""
    with Image.open(path) as img:
        width, height = _true_size(img)
        try:
            img.draft("RGB", (512, 512))
        except Exception:
            pass
        img = ImageOps.exif_transpose(img)
        small = img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    px = small.tobytes()  # one byte per pixel in "L" mode
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (1 if px[row * 9 + col] > px[row * 9 + col + 1] else 0)
    return bits, width, height


def _true_size(img: Image.Image) -> tuple[int, int]:
    # Call before draft(), which may shrink JPEGs. Rotated per EXIF orientation.
    w, h = img.size
    try:
        if img.getexif().get(0x0112) in (5, 6, 7, 8):
            w, h = h, w
    except Exception:
        pass
    return w, h


def thumbnail_jpeg(path: Path, max_side: int) -> bytes:
    with Image.open(path) as img:
        try:
            img.draft("RGB", (max_side * 2, max_side * 2))
        except Exception:
            pass
        img = ImageOps.exif_transpose(img)
        img = img.convert("RGB")
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=82)
        return buf.getvalue()
