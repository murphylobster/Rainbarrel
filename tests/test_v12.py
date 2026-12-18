"""Fast repeat backups, iCloud folder safety and the 'never remind me' setting (version 1.2)."""
import json
from pathlib import Path

import pytest

from rainbarrel import library as L
from rainbarrel import media
from rainbarrel.library import Library, Progress
from tests.test_library import make_photo, run_import


@pytest.fixture
def lib(tmp_path):
    lib = Library(tmp_path / "drive" / "Rainbarrel")
    yield lib
    lib.close()


def count_hashing(monkeypatch):
    calls = []
    real = media.sha256_file

    def counting(p, *a, **k):
        if "Rainbarrel" not in Path(p).parts:   # count source reads, not the copy check
            calls.append(p)
        return real(p, *a, **k)
    monkeypatch.setattr(media, "sha256_file", counting)
    return calls


def test_repeat_backup_reads_only_new_files(lib, tmp_path, monkeypatch):
    src = tmp_path / "iCloud Photos"
    for i in range(5):
        make_photo(src / f"IMG_{i:04d}.JPG", i)
    run_import(lib, src)
    calls = count_hashing(monkeypatch)

    run_import(lib, src)                      # nothing new: nothing is read in full
    assert calls == []

    make_photo(src / "IMG_0100.JPG", 100)     # one new photo
    res = run_import(lib, src)
    assert [p.name for p in calls] == ["IMG_0100.JPG"]
    assert lib.q("SELECT COUNT(*) AS n FROM files")[0]["n"] == 6


def test_changed_file_is_read_again(lib, tmp_path, monkeypatch):
    src = tmp_path / "dl"
    make_photo(src / "IMG_0001.JPG", 1)
    run_import(lib, src)
    make_photo(src / "IMG_0001.JPG", 2)       # same name, different photo
    calls = count_hashing(monkeypatch)
    run_import(lib, src)
    assert len(calls) == 1
    assert lib.q("SELECT COUNT(*) AS n FROM files")[0]["n"] == 2


def test_delete_after_copying_refused_for_icloud_folder(lib, tmp_path):
    src = tmp_path / "Pictures" / "iCloud Photos" / "Photos"
    make_photo(src / "IMG_0001.JPG", 1)
    with pytest.raises(ValueError, match="iCloud"):
        lib.import_folder(src, "Phone", True, Progress())
    assert (src / "IMG_0001.JPG").exists()
    lib.import_folder(src, "Phone", False, Progress())   # fine without deleting


def test_upgrade_from_1_1_backs_up_index(tmp_path):
    vault = tmp_path / "drive" / "Rainbarrel"
    lib = Library(vault)
    lib.db.execute("DROP TABLE seen")
    lib.set_meta("schema_version", "2")      # what a 1.1 drive looks like
    lib.close()
    lib = Library(vault)
    assert (vault / "vault.db.before-upgrade-v2").exists()
    assert lib.get_meta("schema_version") == str(L.SCHEMA_VERSION)
    assert lib.q("SELECT COUNT(*) AS n FROM seen")[0]["n"] == 0
    lib.close()


def test_reminder_can_be_turned_off(tmp_path, monkeypatch):
    from rainbarrel import server

    monkeypatch.setattr(server, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(server, "LEGACY_SETTINGS_FILE", tmp_path / "none.json")
    app = server.App()
    app.update_settings({"backup_every_months": 0})
    assert json.loads((tmp_path / "settings.json").read_text())["backup_every_months"] == 0


def test_new_drive_splits_photos_videos_and_live_clips(lib, tmp_path):
    from datetime import datetime
    from tests.test_library import make_mov
    assert lib.split_media
    src = tmp_path / "dl"
    make_photo(src / "IMG_0400.JPG", 4)                               # Live Photo: photo…
    make_mov(src / "IMG_0400.MOV", datetime(2024, 7, 4, 15, 30))      # …and its motion clip
    make_mov(src / "IMG_0500.MOV", datetime(2024, 7, 5, 9, 0))        # a real video
    run_import(lib, src)
    got = sorted(r["rel_path"] for r in lib.q("SELECT rel_path FROM files"))
    assert got == ["2024/2024-07/Live Photo clips/IMG_0400.MOV",
                   "2024/2024-07/Pictures/IMG_0400.JPG",
                   "2024/2024-07/Videos/IMG_0500.MOV"]


def test_existing_drive_can_switch_to_split_and_back(lib, tmp_path):
    from datetime import datetime
    from tests.test_library import make_mov
    lib.set_meta("split_media", "0")                                  # an older drive
    src = tmp_path / "dl"
    make_photo(src / "IMG_0400.JPG", 4)
    make_mov(src / "IMG_0400.MOV", datetime(2024, 7, 4, 15, 30))
    make_mov(src / "IMG_0500.MOV", datetime(2024, 7, 5, 9, 0))
    run_import(lib, src)
    (lib.lib_dir / "2024" / "2024-07" / "IMG_0400.JPG.xmp").write_text("tags")

    res = lib.reorganize(lib.layout, Progress(), split=True)
    assert res["moved"] == 3 and lib.split_media
    month = lib.lib_dir / "2024" / "2024-07"
    assert (month / "Pictures" / "IMG_0400.JPG").exists()
    assert (month / "Pictures" / "IMG_0400.JPG.xmp").exists()
    assert (month / "Live Photo clips" / "IMG_0400.MOV").exists()
    assert (month / "Videos" / "IMG_0500.MOV").exists()
    assert sorted(p.name for p in month.iterdir()) == ["Live Photo clips", "Pictures", "Videos"]

    lib.reorganize(lib.layout, Progress(), split=False)
    assert sorted(p.name for p in month.iterdir()) == ["IMG_0400.JPG", "IMG_0400.JPG.xmp", "IMG_0400.MOV", "IMG_0500.MOV"]
    assert lib.verify(Progress())["missing"] == []
