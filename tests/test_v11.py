"""Settings, folder layouts, second copy, file-type options and safe upgrades (version 1.1)."""
import json
import sqlite3
from datetime import datetime

import pytest

from rainbarrel import library as L
from rainbarrel.library import Library, NewerVaultError, Progress
from tests.test_library import make_mov, make_photo, run_import


@pytest.fixture
def lib(tmp_path):
    lib = Library(tmp_path / "drive" / "Rainbarrel")
    lib.set_meta("split_media", "0")  # these tests check the date folders on their own
    yield lib
    lib.close()


def paths(lib):
    return sorted(r["rel_path"] for r in lib.q("SELECT rel_path FROM files WHERE status='active'"))


def test_layout_change_moves_everything_and_keeps_pairs(lib, tmp_path):
    src = tmp_path / "dl"
    make_photo(src / "a" / "IMG_0001.JPG", 1, when="2024:01:05 10:00:00")
    make_photo(src / "b" / "IMG_0001.JPG", 2, when="2024:12:24 10:00:00")  # same name, other month
    make_photo(src / "IMG_0400.JPG", 4)
    make_mov(src / "IMG_0400.MOV", datetime(2024, 7, 4, 15, 30))
    run_import(lib, src)
    (lib.lib_dir / "2024" / "2024-07" / "IMG_0400.JPG.xmp").write_text("tags")
    assert "2024/2024-01/IMG_0001.JPG" in paths(lib)

    res = lib.reorganize("year", Progress())
    assert res["moved"] == 4 and lib.layout == "year"
    ps = paths(lib)
    # both IMG_0001 kept (one renamed), Live Photo pair keeps matching names
    assert ps == ["2024/IMG_0001.JPG", "2024/IMG_0001~2.JPG", "2024/IMG_0400.JPG", "2024/IMG_0400.MOV"]
    assert (lib.lib_dir / "2024" / "IMG_0400.JPG.xmp").exists()
    assert not (lib.lib_dir / "2024" / "2024-07").exists()
    assert lib.verify(Progress())["damaged"] == [] and lib.verify(Progress())["missing"] == []

    # new imports follow the new layout; running again changes nothing
    make_photo(tmp_path / "dl2" / "IMG_0500.JPG", 5, when="2025:03:01 09:00:00")
    run_import(lib, tmp_path / "dl2")
    assert "2025/IMG_0500.JPG" in paths(lib)
    assert lib.reorganize("year", Progress())["moved"] == 0

    lib.reorganize("year-monthname", Progress())
    assert "2024/12 December/IMG_0001~2.JPG" in paths(lib) or "2024/12 December/IMG_0001.JPG" in paths(lib)
    assert lib.verify(Progress())["missing"] == []


def test_removed_items_follow_layout_change(lib, tmp_path):
    src = tmp_path / "dl"
    make_photo(src / "IMG_0600.JPG", 6)
    run_import(lib, src)
    fid = lib.q("SELECT id FROM files")[0]["id"]
    batch = lib.quarantine([fid])["batch"]
    lib.reorganize("month", Progress())
    row = lib.file_row(fid)
    assert row["rel_path"] == "2024-07/IMG_0600.JPG"
    assert lib.path_of(row).exists()
    assert lib.restore(batch=batch) == 1
    assert (lib.lib_dir / "2024-07" / "IMG_0600.JPG").exists()


def test_second_copy(lib, tmp_path, monkeypatch):
    monkeypatch.setenv("RAINBARREL_ALLOW_SAME_DRIVE", "1")  # the test's "drives" are folders on one disk
    src = tmp_path / "dl"
    make_photo(src / "IMG_0700.JPG", 7)
    make_photo(src / "IMG_0701.JPG", 71)
    run_import(lib, src)
    second = tmp_path / "second"
    second.mkdir()

    r = lib.mirror(second, Progress())
    assert r["copied"] == 2 and r["errors"] == 0
    copy = Library(second / "Rainbarrel")  # the copy is a working backup of its own
    assert copy.verify(Progress())["missing"] == [] and copy.stats()["photos"] == 2
    copy.close()

    # only changes are copied; removed-for-good files disappear from the copy too
    assert lib.mirror(second, Progress())["copied"] == 0
    fid = lib.q("SELECT id FROM files WHERE orig_name='IMG_0701.JPG'")[0]["id"]
    lib.purge(lib.quarantine([fid])["batch"])
    r = lib.mirror(second, Progress())
    assert r["removed"] == 1
    assert not list((second / "Rainbarrel" / "Library").rglob("IMG_0701.JPG"))


def test_second_copy_refuses_wrong_places(lib, tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="same drive"):
        lib.mirror(tmp_path, Progress())
    monkeypatch.setenv("RAINBARREL_ALLOW_SAME_DRIVE", "1")
    with pytest.raises(ValueError):
        lib.mirror(lib.vault / "Library", Progress())       # inside the backup
    busy = tmp_path / "busy"
    (busy / "Rainbarrel").mkdir(parents=True)
    (busy / "Rainbarrel" / "my taxes.pdf").write_text("x")
    with pytest.raises(ValueError, match="other files"):
        lib.mirror(busy, Progress())
    other = Library(tmp_path / "other" / "Rainbarrel")
    other.close()
    with pytest.raises(ValueError, match="different Rainbarrel"):
        lib.mirror(tmp_path / "other", Progress())


def test_file_type_options(lib, tmp_path):
    src = tmp_path / "dl"
    make_photo(src / "IMG_0800.JPG", 8)
    make_photo(src / "IMG_0801.PNG", 81, when=None, fmt="PNG")
    make_mov(src / "IMG_0802.MOV", datetime(2024, 1, 1))
    opts = {"include_videos": False, "skip_png": True}
    scan = lib.scan_source(src, opts)
    assert (scan["photos"], scan["videos"]) == (1, 0)
    res = lib.import_folder(src, "A", False, Progress(), opts)
    assert res["added"] == 1 and res["ignored"] == 2
    res = lib.import_folder(src, "A", False, Progress())
    assert res["added"] == 2  # the defaults take everything


def test_old_index_is_backed_up_then_upgraded(tmp_path):
    vault = tmp_path / "drive" / "Rainbarrel"
    lib = Library(vault)
    lib.db.execute("DROP TABLE meta")  # what a 1.0 drive looks like
    lib.db.commit()
    lib.close()
    lib = Library(vault)
    assert (vault / "vault.db.before-upgrade-v1").exists()
    assert lib.get_meta("schema_version") == str(L.SCHEMA_VERSION)
    lib.close()


def test_newer_index_is_refused_untouched(tmp_path):
    vault = tmp_path / "drive" / "Rainbarrel"
    lib = Library(vault)
    lib.set_meta("schema_version", str(L.SCHEMA_VERSION + 1))
    lib.close()
    before = (vault / "vault.db").read_bytes()
    with pytest.raises(NewerVaultError):
        Library(vault)
    assert (vault / "vault.db").read_bytes() == before


def test_settings_survive_updates(tmp_path, monkeypatch):
    from rainbarrel import server

    f = tmp_path / "settings.json"
    monkeypatch.setattr(server, "SETTINGS_FILE", f)
    monkeypatch.setattr(server, "LEGACY_SETTINGS_FILE", tmp_path / "none.json")
    # a settings file from an older version, plus one from a newer version we don't know
    f.write_text(json.dumps({"labels": ["My iPhone"], "last_source": "E:/Processing", "future_option": 42,
                             "last_version": "1.0.0"}))
    app = server.App()
    assert app.settings["labels"] == ["My iPhone"]
    assert app.settings["backup_every_months"] == 3          # new setting, default
    assert app.settings["future_option"] == 42               # unknown setting kept
    assert app.updated_from == "1.0.0"
    app.update_settings({"theme": "dark", "backup_every_months": 6})
    saved = json.loads(f.read_text())
    assert saved["theme"] == "dark" and saved["future_option"] == 42 and saved["labels"] == ["My iPhone"]
    with pytest.raises(ValueError):
        app.update_settings({"theme": "purple"})
    with pytest.raises(ValueError):
        app.update_settings({"vault": "C:/"})                # not a user setting
    assert server.App().updated_from is None                 # "updated" is said only once


def test_newest_photo_per_person_ignores_unreliable_dates(lib, tmp_path):
    import os
    make_photo(tmp_path / "a" / "IMG_0900.JPG", 9, when="2026:11:20 08:00:00")
    make_photo(tmp_path / "a" / "IMG_0901.JPG", 91, when="2026:10:02 08:00:00")
    run_import(lib, tmp_path / "a", label="My iPhone")
    make_photo(tmp_path / "b" / "IMG_0950.JPG", 95, when="2026:09:15 08:00:00")
    saved = make_photo(tmp_path / "b" / "saved.JPG", 96, when=None)  # no camera date: only the file's date
    os.utime(saved, (datetime(2026, 12, 16).timestamp(),) * 2)
    run_import(lib, tmp_path / "b", label="Wife's iPhone")
    by = {r["source"]: r["newest_taken"] for r in lib.stats()["by_source"]}
    assert by["My iPhone"].startswith("2026-11-20")
    assert by["Wife's iPhone"].startswith("2026-09-15")  # the download-dated file doesn't count
