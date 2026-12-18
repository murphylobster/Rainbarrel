import os
import struct
import zipfile
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from rainbarrel import media
from rainbarrel.library import Library, Progress


def make_photo(path: Path, seed: int, when: str | None = "2024:07:04 15:30:00", size=(800, 600), fmt=None):
    img = Image.new("RGB", size, (seed * 37 % 255, 90, 160))
    d = ImageDraw.Draw(img)
    for i in range(12):
        x = (seed * 53 + i * 71) % size[0]
        y = (seed * 29 + i * 43) % size[1]
        d.ellipse([x, y, x + 120, y + 90], fill=((i * 40 + seed * 13) % 255, (i * 90) % 255, (seed * 7) % 255))
    exif = Image.Exif()
    if when:
        exif.get_ifd(0x8769)[36867] = when
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, fmt or None, exif=exif.tobytes(), quality=92)
    return path


def make_mov(path: Path, when: datetime):
    secs = int(when.timestamp()) + 2082844800
    mvhd = struct.pack(">B3sII", 0, b"\0\0\0", secs, secs) + b"\0" * 88
    mvhd_box = struct.pack(">I4s", 8 + len(mvhd), b"mvhd") + mvhd
    moov = struct.pack(">I4s", 8 + len(mvhd_box), b"moov") + mvhd_box
    ftyp = struct.pack(">I4s", 16, b"ftyp") + b"qt  \0\0\0\0"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ftyp + struct.pack(">I4s", 1008, b"mdat") + os.urandom(1000) + moov)
    return path


@pytest.fixture
def lib(tmp_path):
    lib = Library(tmp_path / "drive" / "Rainbarrel")
    lib.set_meta("split_media", "0")  # these tests check the date folders on their own
    yield lib
    lib.close()


def run_import(lib, src, label="Phone A", delete=False):
    p = Progress()
    res = lib.import_folder(src, label, delete, p)
    return res, p


def test_dates():
    when = datetime(2023, 5, 6, 7, 8, 9)
    assert media.filename_date("IMG_20230506_070809.jpg") == when
    assert media.filename_date("Photo 2023-05-06 07.08.09.png") == when


def test_import_sorts_by_date_and_skips_existing(lib, tmp_path):
    src = tmp_path / "dl"
    make_photo(src / "IMG_0001.JPG", 1)
    make_photo(src / "sub" / "IMG_0002.JPG", 2, when="2025:01:02 10:00:00")
    make_mov(src / "IMG_0003.MOV", datetime(2022, 3, 4, 12, 0, 0))

    res, p = run_import(lib, src)
    assert res["added"] == 3 and res["skipped"] == 0 and res["errors"] == 0, p.log
    assert (lib.lib_dir / "2024/2024-07/IMG_0001.JPG").exists()
    assert (lib.lib_dir / "2025/2025-01/IMG_0002.JPG").exists()
    assert (lib.lib_dir / "2022/2022-03/IMG_0003.MOV").exists()

    res2, _ = run_import(lib, src)
    assert res2["added"] == 0 and res2["skipped"] == 3
    s = lib.stats()
    assert s["photos"] == 2 and s["videos"] == 1


def test_same_name_from_two_phones_both_kept(lib, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    make_photo(a / "IMG_0001.JPG", 1)
    make_photo(b / "IMG_0001.JPG", 99)  # same name, different photo, same month
    run_import(lib, a, "Phone A")
    run_import(lib, b, "Phone B")
    names = sorted(p.name for p in (lib.lib_dir / "2024/2024-07").iterdir())
    assert names == ["IMG_0001.JPG", "IMG_0001~2.JPG"]


def test_live_photo_pair_stays_together(lib, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    make_photo(a / "IMG_0005.JPG", 5)
    make_photo(b / "IMG_0005.JPG", 6)
    make_mov(b / "IMG_0005.MOV", datetime(2019, 1, 1))  # video date ignored: follows its photo
    run_import(lib, a)
    run_import(lib, b)
    folder = lib.lib_dir / "2024/2024-07"
    assert (folder / "IMG_0005~2.JPG").exists() and (folder / "IMG_0005~2.MOV").exists()


def test_zip_import_and_delete_source(lib, tmp_path):
    staging = tmp_path / "stage"
    make_photo(staging / "x" / "IMG_0100.JPG", 10)
    src = tmp_path / "dl"
    src.mkdir()
    with zipfile.ZipFile(src / "iCloud Photos.zip", "w") as zf:
        zf.write(staging / "x" / "IMG_0100.JPG", "iCloud Photos/IMG_0100.JPG")
    loose = make_photo(src / "IMG_0101.JPG", 11)
    res, p = run_import(lib, src, delete=True)
    assert res["added"] == 2, p.log
    assert not (src / "iCloud Photos.zip").exists() and not loose.exists()
    assert not any(lib.tmp_dir.iterdir())


def test_heic(lib, tmp_path):
    src = tmp_path / "dl"
    src.mkdir()
    img = Image.new("RGB", (640, 480), (10, 200, 30))
    exif = Image.Exif()
    exif.get_ifd(0x8769)[36867] = "2021:12:25 08:00:00"
    img.save(src / "IMG_0200.HEIC", exif=exif.tobytes())
    res, p = run_import(lib, src)
    assert res["added"] == 1, p.log
    assert (lib.lib_dir / "2021/2021-12/IMG_0200.HEIC").exists()
    assert lib.thumbnail(1)[:2] == b"\xff\xd8"


def test_refuses_importing_from_inside_vault(lib):
    with pytest.raises(ValueError):
        run_import(lib, lib.lib_dir)


def test_similar_quarantine_restore_purge(lib, tmp_path):
    src = tmp_path / "dl"
    orig = make_photo(src / "IMG_0300.JPG", 3, size=(1600, 1200))
    # a smaller, recompressed copy (like one sent by text) under another name
    with Image.open(orig) as im:
        exif = im.getexif()
        im.resize((800, 600)).save(src / "IMG_9999.JPG", quality=60, exif=exif.tobytes())
    make_photo(src / "IMG_0301.JPG", 77)  # unrelated
    run_import(lib, src)

    groups = lib.find_similar(6, Progress())
    assert len(groups) == 1
    items = groups[0]["items"]
    assert [i["name"] for i in items] == ["IMG_0300.JPG", "IMG_9999.JPG"]
    assert items[0]["keep"] and not items[1]["keep"]

    res = lib.quarantine([items[1]["id"]])
    assert res["moved"] == 1
    assert not (lib.lib_dir / items[1]["rel_path"]).exists()
    assert lib.find_similar(6, Progress()) == []

    batch = lib.quarantine_batches()[0]["batch"]
    assert lib.restore(batch=batch) == 1
    assert (lib.lib_dir / items[1]["rel_path"]).exists()

    res = lib.quarantine([items[1]["id"]])
    assert lib.purge(res["batch"]) == 1
    # the deleted copy is remembered: re-importing it does not bring it back
    res2, _ = run_import(lib, src)
    assert res2["added"] == 0 and res2["skipped"] == 3


def test_live_partner_quarantined_with_photo(lib, tmp_path):
    src = tmp_path / "dl"
    make_photo(src / "IMG_0400.JPG", 4)
    make_mov(src / "IMG_0400.MOV", datetime(2024, 7, 4))
    run_import(lib, src)
    photo_id = lib.q("SELECT id FROM files WHERE kind='image'")[0]["id"]
    assert lib.quarantine([photo_id])["moved"] == 2


def test_verify_finds_missing_and_damaged(lib, tmp_path):
    src = tmp_path / "dl"
    make_photo(src / "IMG_0500.JPG", 50)
    make_photo(src / "IMG_0501.JPG", 51)
    run_import(lib, src)
    ok = lib.verify(Progress())
    assert not ok["missing"] and not ok["damaged"] and ok["untracked_count"] == 0

    (lib.lib_dir / "2024/2024-07/IMG_0500.JPG").unlink()
    with open(lib.lib_dir / "2024/2024-07/IMG_0501.JPG", "r+b") as f:
        f.seek(500)
        f.write(b"\x00\x01\x02")
    make_photo(lib.lib_dir / "extra" / "stray.jpg", 9)
    bad = lib.verify(Progress())
    assert bad["missing"] == ["2024/2024-07/IMG_0500.JPG"]
    assert bad["damaged"] == ["2024/2024-07/IMG_0501.JPG"]
    assert bad["untracked"] == [str(Path("extra/stray.jpg"))]


def test_cancel_leaves_no_partial_files(lib, tmp_path):
    src = tmp_path / "dl"
    for i in range(5):
        make_photo(src / f"IMG_06{i:02d}.JPG", 60 + i)
    p = Progress()
    p.cancelled = True
    res = lib.import_folder(src, "x", False, p)
    assert res["cancelled"] and res["added"] == 0
    assert not list(lib.lib_dir.rglob("*.partial"))


def test_old_photovault_folder_is_renamed_and_kept(tmp_path):
    from rainbarrel.library import resolve_vault

    drive = tmp_path / "E"
    old = Library(drive / "PhotoVault")
    src = tmp_path / "dl"
    make_photo(src / "IMG_0700.JPG", 70)
    old.import_folder(src, "A", False, Progress())
    old.close()

    vault = resolve_vault(drive)  # user picks the drive, as before
    assert vault == drive / "Rainbarrel" and not (drive / "PhotoVault").exists()
    lib = Library(vault)
    assert lib.stats()["photos"] == 1
    res = lib.import_folder(src, "A", False, Progress())
    assert res["added"] == 0 and res["skipped"] == 1  # still remembers what was backed up
    lib.close()


def test_saved_settings_from_old_name_are_upgraded(tmp_path, monkeypatch):
    import json

    from rainbarrel import server

    drive = tmp_path / "E"
    Library(drive / "PhotoVault").close()
    legacy = tmp_path / ".photovault.json"
    legacy.write_text(json.dumps({"vault": str(drive / "PhotoVault"), "labels": ["Phone A"]}))
    monkeypatch.setattr(server, "SETTINGS_FILE", tmp_path / ".rainbarrel.json")
    monkeypatch.setattr(server, "LEGACY_SETTINGS_FILE", legacy)
    app = server.App()
    assert app.lib is not None and app.lib.vault == drive / "Rainbarrel"
    assert json.loads((tmp_path / ".rainbarrel.json").read_text())["vault"] == str(drive / "Rainbarrel")
    assert app.settings["labels"] == ["Phone A"]
    app.lib.close()


def test_digikam_sidecars_follow_photo_and_are_not_untracked(lib, tmp_path):
    src = tmp_path / "dl"
    make_photo(src / "IMG_0500.JPG", 5)
    make_photo(src / "IMG_0501.JPG", 51)
    run_import(lib, src)
    rows = {r["rel_path"].split("/")[-1]: r for r in lib.q("SELECT * FROM files")}
    p500 = lib.lib_dir / rows["IMG_0500.JPG"]["rel_path"]
    p501 = lib.lib_dir / rows["IMG_0501.JPG"]["rel_path"]
    # digiKam style ("photo.ext.xmp") and Adobe style ("photo.xmp")
    (p500.parent / "IMG_0500.JPG.xmp").write_text("<x:xmpmeta>William</x:xmpmeta>")
    (p501.parent / "IMG_0501.xmp").write_text("<x:xmpmeta>Vacation</x:xmpmeta>")

    # tag files don't count as damaged or untracked
    res = lib.verify(Progress())
    assert res["damaged"] == [] and res["missing"] == [] and res["untracked_count"] == 0

    # removing a photo takes its tags along; restoring brings them back
    q = lib.quarantine([rows["IMG_0500.JPG"]["id"], rows["IMG_0501.JPG"]["id"]])
    assert not (p500.parent / "IMG_0500.JPG.xmp").exists()
    assert not (p501.parent / "IMG_0501.xmp").exists()
    qdir = lib.q_dir / q["batch"] / rows["IMG_0500.JPG"]["rel_path"]
    assert (qdir.parent / "IMG_0500.JPG.xmp").exists()
    lib.restore(batch=q["batch"])
    assert (p500.parent / "IMG_0500.JPG.xmp").read_text().endswith("William</x:xmpmeta>")
    assert (p501.parent / "IMG_0501.xmp").read_text().endswith("Vacation</x:xmpmeta>")

    # purging deletes the tag files with the photo
    q = lib.quarantine([rows["IMG_0500.JPG"]["id"]])
    lib.purge(q["batch"])
    assert not (lib.q_dir / q["batch"]).exists()


def test_sidecars_in_processing_folder_are_not_imported(lib, tmp_path):
    src = tmp_path / "dl"
    make_photo(src / "IMG_0600.JPG", 6)
    (src / "IMG_0600.JPG.xmp").write_text("<x:xmpmeta/>")
    res, _ = run_import(lib, src)
    assert res["added"] == 1
