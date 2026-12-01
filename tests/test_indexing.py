"""End-to-end indexing tests: caching, incremental updates, crash-resume."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from conftest import legacy_schema, make_library

from photostats.core.db import connect, init_db
from photostats.core.indexer import PHASE_DONE, PHASE_PAUSED, Indexer


def scan(db: Path, root: Path, **kwargs):
    return Indexer(db, root, **kwargs).run()


def counts(db: Path, sql: str) -> list[tuple]:
    conn = connect(db, readonly=True)
    try:
        return [tuple(row) for row in conn.execute(sql)]
    finally:
        conn.close()


@pytest.fixture
def indexed(tmp_path):
    """A freshly indexed 24-photo library (8 of them with a RAW companion)."""
    root = tmp_path / "photos"
    make_library(root, count=24)
    db = root / "photo_stats.db"
    init_db(db)
    result = scan(db, root)
    assert result.ok
    return root, db, result


def test_first_scan_indexes_one_row_per_shot(indexed):
    root, db, result = indexed
    # 24 shots on disk, 8 of them also present as a .cr2 companion.
    assert counts(db, "SELECT COUNT(*) FROM photos") == [(24,)]
    assert result.extracted == 24
    assert result.stats.new == 24
    assert result.stats.cached == 0


def test_raw_wins_over_jpeg_when_grouping(indexed):
    root, db, _ = indexed
    # Only the winner of each group is stored, so the .cr2 replaces the .jpg.
    assert counts(db, "SELECT rel_path, is_raw FROM files WHERE base_name = 'IMG_4000'") == [
        ("IMG_4000.cr2", 1)
    ]
    assert counts(db, "SELECT file_type FROM photos WHERE rel_path = 'IMG_4000.cr2'") == [("raw",)]
    assert counts(db, "SELECT COUNT(*) FROM photos WHERE rel_path = 'IMG_4000.jpg'") == [(0,)]


def test_metadata_is_parsed_into_numeric_columns(indexed):
    root, db, _ = indexed
    # IMG_4000 is the first fixture photo: ISO 100, 1/500s, f/1.8, 24mm, flash fired.
    row = counts(db, "SELECT iso, shutter_seconds, fnumber, focal_mm, flash_fired, year "
                     "FROM photos WHERE rel_path = 'IMG_4000.cr2'")
    assert row == [(100, 0.002, 1.8, 24.0, 1, 2024)]


def test_rescan_is_fully_cached_but_still_walks(indexed):
    root, db, _ = indexed
    result = scan(db, root)
    assert result.ok
    assert result.extracted == 0
    assert result.stats.cached == 24
    assert result.stats.new == 0
    # A rescan must still visit the tree, otherwise changes would go unnoticed.
    assert result.stats.directories == 5


def test_added_and_deleted_files_are_picked_up(indexed):
    root, db, _ = indexed
    make_library(root / "2024" / "julio", count=6, with_pairs=False)
    (root / "2024" / "mayo" / "IMG_4001.jpg").unlink()  # index 1: no RAW companion

    result = scan(db, root)
    assert result.stats.new == 6
    assert result.stats.removed == 1
    assert counts(db, "SELECT COUNT(*) FROM photos") == [(29,)]


def test_changed_file_is_re_read(indexed):
    root, db, _ = indexed
    target = root / "2024" / "junio" / "IMG_4002.jpg"
    target.write_bytes(target.read_bytes() + b"\x00")  # size change, new mtime
    result = scan(db, root)
    assert result.stats.updated == 1
    assert result.extracted == 1
    assert counts(db, "SELECT COUNT(*) FROM photos") == [(24,)]


def test_removed_folder_is_pruned(indexed):
    root, db, _ = indexed
    before = counts(db, "SELECT COUNT(*) FROM photos")[0][0]
    shutil.rmtree(root / "vacaciones")
    result = scan(db, root)
    assert result.stats.removed > 0
    after = counts(db, "SELECT COUNT(*) FROM photos")[0][0]
    assert after < before
    assert counts(db, "SELECT COUNT(*) FROM files WHERE rel_dir = 'vacaciones'") == [(0,)]


def test_moved_file_is_reindexed_with_a_new_rel_path(indexed):
    """Grouping is per directory, so a shot moved elsewhere is one new path."""
    root, db, _ = indexed
    destination = root / "2024" / "junio"
    destination.mkdir(parents=True, exist_ok=True)
    for name in ("IMG_4000.cr2", "IMG_4000.jpg"):
        shutil.move(str(root / name), str(destination / name))
    result = scan(db, root)
    assert result.stats.new == 1
    assert result.stats.removed == 1
    # The shot is still counted once, now under its new path.
    assert counts(db, "SELECT COUNT(*) FROM photos") == [(24,)]
    assert counts(db, "SELECT rel_path FROM photos WHERE rel_path LIKE '%IMG_4000%'") == [
        ("2024/junio/IMG_4000.cr2",)
    ]


def test_cancel_midway_then_resume(tmp_path):
    """An interrupted scan must continue: no duplicates, nothing skipped."""
    root = tmp_path / "photos"
    make_library(root, count=40, with_pairs=False)
    db = root / "photo_stats.db"
    init_db(db)

    indexer = Indexer(db, root, batch=10, workers=1)
    original_write = indexer._write_batch
    batches = {"count": 0}

    def stop_after_two(conn_arg, rows):
        batches["count"] += 1
        if batches["count"] > 2:
            indexer.cancel()
        return original_write(conn_arg, rows)

    indexer._write_batch = stop_after_two
    paused = indexer.run()

    assert paused.paused
    assert paused.ok is False
    assert counts(db, "SELECT phase FROM scan_state")[0][0] == PHASE_PAUSED
    partial = counts(db, "SELECT COUNT(*) FROM photos")[0][0]
    assert 0 < partial < 40, f"expected a partial index, got {partial}"
    assert counts(db, "SELECT COUNT(*) FROM (SELECT rel_path FROM photos "
                       "GROUP BY rel_path HAVING COUNT(*) > 1)") == [(0,)]

    resumed = scan(db, root, batch=10, workers=1)
    assert resumed.ok
    assert counts(db, "SELECT COUNT(*) FROM photos") == [(40,)]
    assert counts(db, "SELECT phase FROM scan_state")[0][0] == PHASE_DONE
    # Only the photos that had not been written yet were read again.
    assert resumed.extracted == 40 - partial


def test_cancel_before_start_does_not_short_circuit(tmp_path):
    root = tmp_path / "photos"
    make_library(root, count=6, with_pairs=False)
    db = root / "photo_stats.db"
    init_db(db)
    indexer = Indexer(db, root)
    indexer.cancel()
    result = indexer.run()  # run() clears a stale cancel
    assert result.ok
    assert result.photos == 6


def test_empty_folder_produces_an_empty_index(tmp_path, empty_folder):
    db = empty_folder / "photo_stats.db"
    init_db(db)
    result = scan(db, empty_folder)
    assert result.ok
    assert result.photos == 0
    assert result.summary == "0 photos"


def test_unicode_and_spaces_in_paths(tmp_path):
    root = tmp_path / "fotos de viaje"
    folder = root / "Ärbol 東京"
    folder.mkdir(parents=True)

    from conftest import TINY_JPEG

    from photostats.core.exiftool import ExifTool, find_exiftool

    paths: list[Path] = []
    for index, name in enumerate(("viaje ñ 1.jpg", "bä japan.jpg")):  # noqa: B007
        path = folder / name
        path.write_bytes(TINY_JPEG)
        paths.append(path)
    with ExifTool(find_exiftool()) as tool:
        for index, path in enumerate(paths):
            tool.execute([
                "-overwrite_original", f"-Model=Cam {index}", f"-ISO={100 * (index + 1)}", str(path)
            ])
    db = root / "photo_stats.db"
    init_db(db)
    result = scan(db, root)
    assert result.ok
    assert result.photos == 2
    rel = {row[0] for row in counts(db, "SELECT rel_path FROM photos")}
    assert rel == {"Ärbol 東京/viaje ñ 1.jpg", "Ärbol 東京/bä japan.jpg"}


# -- release artefacts ------------------------------------------------------
# The workflow once looked for the bundle at dist/Photo Stats/Photo Stats.app,
# which PyInstaller never creates, so every macOS release failed at its first
# line. These check the paths the workflow and the spec actually agree on.

def test_the_icon_files_for_every_platform_exist():
    """macOS wants .icns, Windows wants .ico, and will not fall back to .png."""
    from pathlib import Path

    assets = Path(__file__).resolve().parents[1] / "build" / "assets"
    for name in ("icon.icns", "icon.ico", "icon.png"):
        assert (assets / name).is_file(), f"{name} is missing"
        assert (assets / name).stat().st_size > 512


def test_the_windows_icon_is_a_real_ico():
    import struct
    from pathlib import Path

    data = (Path(__file__).resolve().parents[1] / "build" / "assets" / "icon.ico").read_bytes()
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert reserved == 0 and kind == 1, "not an icon container"
    assert count >= 4, "too few sizes; Windows needs at least 16/32/48/256"
    sizes = [data[6 + 16 * i] or 256 for i in range(count)]
    assert 16 in sizes and 32 in sizes and 256 in sizes


def test_the_spec_ships_the_translation_catalogues():
    """A build without them shows raw keys everywhere.

    The 1.0 bundle was built before the package was installed, so
    ``collect_data_files`` found nothing and every ``tr()`` fell back to its
    key — the window title read "Photo Stats by {author}". The spec now reads
    the catalogues straight from the tree; this guards that.
    """
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    spec = (root / "build" / "photostats.spec").read_text()
    assert "photostats/i18n" in spec, "the spec no longer bundles the catalogues"
    for code in ("en", "es"):
        assert (root / "photostats" / "i18n" / f"{code}.json").is_file()


def test_the_windows_installer_says_picstome():
    from pathlib import Path

    script = (Path(__file__).resolve().parents[1] / "build" / "photostats.iss").read_text()
    assert 'AppPublisher "Picstome.com"' in script
    assert "picstome.com" in script
    assert "chemaphoto" not in script, "the installer still points at the old brand"
    assert "SetupIconFile" in script


def test_the_version_is_declared_in_exactly_one_place_per_artefact():
    """A release bump that misses one file ships a wrong version.

    The dmg's About box read 1.1.0 from the spec, the installer from the .iss
    and the update check from ``__version__``: three declarations that have to
    agree, so they are compared rather than trusted.
    """
    import re
    from pathlib import Path

    import photostats

    root = Path(__file__).resolve().parents[1]
    version = photostats.__version__
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), version

    spec = (root / "build" / "photostats.spec").read_text()
    assert f'"CFBundleShortVersionString": "{version}"' in spec
    assert f'"CFBundleVersion": "{version}"' in spec

    iss = (root / "build" / "photostats.iss").read_text()
    assert f'#define MyAppVersion "{version}"' in iss

    pyproject = (root / "pyproject.toml").read_text()
    assert f'version = "{version}"' in pyproject

    # The release body and the notes people read have to name it too.
    notes = (root / ".github" / "release-notes.md").read_text()
    assert f" {version}" in notes


def test_the_release_workflow_uses_the_path_pyinstaller_actually_writes():
    from pathlib import Path

    workflow = (Path(__file__).resolve().parents[1]
                / ".github" / "workflows" / "build.yml").read_text()
    # Comments are allowed to mention the wrong path to explain why it is wrong,
    # so only the runnable lines are checked.
    code = "\n".join(line for line in workflow.splitlines()
                     if not line.lstrip().startswith("#"))
    assert 'APP="dist/Photo Stats.app"' in code
    assert 'dist/Photo Stats/Photo Stats.app' not in code


def test_the_bundle_identifier_is_the_picstome_one():
    """It has to match the signing certificate, so it is pinned rather than free."""
    import re
    from pathlib import Path

    spec = (Path(__file__).resolve().parents[1] / "build" / "photostats.spec").read_text()
    match = re.search(r'bundle_identifier="([^"]+)"', spec)
    assert match, "no bundle identifier in the spec"
    assert match.group(1) == "com.picstome.photostats"
    # The README states it too; if either moves, the other must follow.
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text()
    assert match.group(1) in readme


def test_a_failed_batch_is_split_rather_than_lost(tmp_path):
    """exiftool times out on a batch too big for the drive; don't lose all of it.

    On an external drive a 250-file batch across 16 workers can exceed the
    180s timeout, and one file exiftool cannot parse kills the process. The old
    reader retried the same batch and dropped every file in it — on a real
    library that was 84,000 photos with no metadata. Halving recurses down to
    single files, so the slow part still gets read and a bad file costs one.
    """
    from photostats.core.exiftool import ExifToolError
    from photostats.core.indexer import Indexer

    root = tmp_path / "photos"
    root.mkdir()
    indexer = Indexer(tmp_path / "photo_stats.db", root)

    class Flaky:
        """Fails on anything bigger than two files, like a timeout would."""

        def __init__(self) -> None:
            self.calls = 0

        def read_paths(self, files):
            self.calls += 1
            if len(files) > 2:
                raise ExifToolError("timed out")
            return [{"SourceFile": path} for path in files]

        def close(self) -> None:
            pass

    tool = Flaky()
    batch = [(index, f"IMG_{index:04d}.jpg") for index in range(7)]
    rows = indexer._read_with(tool, batch)

    assert len(rows) == 7
    assert tool.calls > 1, "the batch was not split"
    assert indexer._errors == 0


def test_a_windows_path_still_matches_its_source_file(tmp_path, monkeypatch):
    """issue #1: on Windows every file was reported unreadable.

    exiftool rewrites FILE arguments to forward slashes before reading them, so
    ``SourceFile`` comes back as ``C:/test/R6_08015.CR3`` when we asked with
    ``C:\\test\\R6_08015.CR3``. Pairing the two strings by equality never
    matched and the whole library landed on "0 photos, N unreadable"; the
    pairing now goes through the same normalisation on both sides.
    """
    from photostats.core import exiftool as exiftool_mod
    from photostats.core.indexer import Indexer

    monkeypatch.setattr(exiftool_mod, "WINDOWS", True)
    windows = Indexer(tmp_path / "photo_stats.db", r"C:\test", workers=1)
    batch = [(1, "R6_08015.CR3"), (2, "R6_08016.CR3")]

    class AnswersWithForwardSlashes:
        """Exactly what exiftool does on Windows in -stay_open mode."""

        def read_paths(self, files):
            return [{"SourceFile": path.replace("\\", "/"), "Model": "Canon EOS R6"}
                    for path in files]

        def close(self) -> None:
            pass

    rows = windows._read_with(AnswersWithForwardSlashes(), batch)

    assert [rel for _, rel, _ in rows] == ["R6_08015.CR3", "R6_08016.CR3"]
    assert windows._errors == 0, "a full answer must not be counted as missing"


def test_source_key_only_folds_case_on_windows():
    """Linux and macOS keep case: two files there may differ only in case."""
    from photostats.core.exiftool import source_key

    assert source_key(r"C:\Photos\IMG_1.CR3", windows=True) == "c:/photos/img_1.cr3"
    assert (source_key(r"C:\Photos\IMG_1.CR3", windows=True)
            == source_key("C:/photos/img_1.cr3", windows=True))
    assert source_key("/Photos/IMG_1.CR3", windows=False) == "/Photos/IMG_1.CR3"
    assert source_key("/Photos/IMG_1.CR3", windows=False) != "/photos/img_1.cr3"


def test_a_slow_drive_shrinks_the_read_batch(tmp_path):
    """16 workers x 250 files overwhelms an external drive; it times out.

    The reader notices and asks for fewer files per batch for the rest of the
    scan, instead of timing out on every one and importing nothing.
    """
    from photostats.core.exiftool import ExifToolError
    from photostats.core.indexer import Indexer

    root = tmp_path / "photos"
    root.mkdir()
    indexer = Indexer(tmp_path / "photo_stats.db", root, workers=16, batch=250)

    class AlwaysTimesOut:
        def read_paths(self, files):
            raise ExifToolError("exiftool timed out after 180s")

        def close(self) -> None:
            pass

    batch = [(index, f"IMG_{index:04d}.jpg") for index in range(250)]
    indexer._read_with(AlwaysTimesOut(), batch)

    assert indexer._effective_batch == 50  # 250 // 5, the size that works


def test_one_unparseable_file_does_not_kill_the_scan(tmp_path, monkeypatch):
    """A value the parser cannot handle must cost one file, not the whole scan.

    A single file whose camera came back as a number raised a TypeError out of
    the worker thread and crashed the app; now it is skipped and counted.
    """
    from photostats.core import indexer as indexer_mod
    from photostats.core.indexer import Indexer

    root = tmp_path / "photos"
    make_library(root, count=12)
    db = root / "photo_stats.db"
    init_db(db)

    real = indexer_mod.build_photo_row
    seen = {"n": 0}

    def flaky(meta, rel_path, *args, **kwargs):
        seen["n"] += 1
        if seen["n"] == 3:
            raise TypeError("expected string or bytes-like object, got 'int'")
        return real(meta, rel_path, *args, **kwargs)

    monkeypatch.setattr(indexer_mod, "build_photo_row", flaky)
    result = Indexer(db, root).run()

    assert result.ok, result.message
    assert result.errors >= 1
    assert result.photos == 11  # 12 shots, minus the one that could not be parsed


def _tag_keys(tool, paths, args):
    """The tag names exiftool returned, as a set."""
    import json

    raw = tool.execute(["-j", *args, *[str(p) for p in paths]])
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = json.loads(raw[raw.find("["):])
    keys: set[str] = set()
    for record in data:
        if isinstance(record, dict):
            keys.update(record)
    return keys


def test_the_fast_flag_costs_no_tags(tmp_path):
    """exiftool's faster scanning modes trade metadata for speed — except one.

    ``-fast`` (level 1) only stops the scan for trailer information past the
    image, and measurably halves the read time on the library this app is used
    on. ``-fast2`` and above drop EXIF MakerNotes, which is where several bodies
    keep the lens model — it lost Lens and LensType on JPEGs in testing — so the
    flags are pinned to level 1 by this test rather than by convention.
    """
    from photostats.core.exiftool import EXIFTAG_ARGS, ExifTool, find_exiftool

    exe = find_exiftool()
    if not exe:
        pytest.skip("exiftool is not installed")

    root = tmp_path / "photos"
    make_library(root, count=6)
    paths = sorted(root.rglob("*.jpg"))[:6]
    without_fast = [arg for arg in EXIFTAG_ARGS if arg != "-fast"]

    assert "-fast" in EXIFTAG_ARGS, "the fast flag is what this test pins"
    with ExifTool(exe) as tool:
        baseline = _tag_keys(tool, paths, without_fast)
        with_fast = _tag_keys(tool, paths, EXIFTAG_ARGS)

    lost = baseline - with_fast
    assert not lost, f"-fast would lose {sorted(lost)}"
    assert baseline, "the fixtures produced no EXIF to compare"


def test_the_time_left_follows_the_current_speed(tmp_path, monkeypatch):
    """The estimate is measured over the last few seconds, not the whole run.

    It used to be files-divided-by-total-elapsed, which was wrong twice: the
    walk of a large library runs for minutes and lands in the same total, and on
    an external drive the throughput swings by an order of magnitude — so the
    answer never followed what the disk was doing at the moment.
    """
    from photostats.core import indexer as indexer_mod

    clock = {"t": 1000.0}
    monkeypatch.setattr(indexer_mod.time, "monotonic", lambda: clock["t"])

    progress = []
    idx = indexer_mod.Indexer(tmp_path / "photo_stats.db", tmp_path)
    idx._total = 100_000
    idx._on_progress = progress.append
    idx._started = clock["t"]

    # A slow start, then a fast burst, then a crawl: only the crawl should
    # decide the figure once it is inside the window.
    for elapsed, read in ((20.0, 0), (15.0, 1_900), (15.0, 1_950)):
        clock["t"] += elapsed
        idx._read = read
        idx._emit(indexer_mod.PHASE_EXTRACT)

    rate = progress[-1].rate
    assert rate == pytest.approx(50 / 15, rel=0.05), (
        f"rate was {rate:.2f}/s; it should reflect the last "
        f"{indexer_mod._RATE_WINDOW:.0f}s only"
    )
    # And the old whole-run figure would have been much more optimistic.
    whole_run = progress[-1].indexed / progress[-1].elapsed
    assert rate < whole_run / 2, "the estimate is still averaging the whole run"
    assert progress[-1].eta > 0


def test_a_version_1_database_gains_the_orientation_column(tmp_path):
    """A new column has to reach databases already on disk, not only new ones.

    ``CREATE TABLE IF NOT EXISTS`` is a no-op on a table that exists, so the
    migration has to ALTER the table; without it every existing cache would be
    missing the column the orientation query reads.
    """
    from photostats.core import db as dbmod

    db = tmp_path / "old.db"
    conn = dbmod.connect(db)
    conn.executescript(legacy_schema(1))
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', '1')")
    conn.commit()
    before = {row[1] for row in conn.execute("PRAGMA table_info(photos)")}
    conn.close()
    assert "orientation_tag" not in before, "the fixture should look like version 1"

    dbmod.init_db(db)

    conn = dbmod.connect(db, readonly=True)
    after = {row[1] for row in conn.execute("PRAGMA table_info(photos)")}
    version = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0]
    conn.close()
    assert "orientation_tag" in after
    assert version == str(dbmod.SCHEMA_VERSION)


def test_the_orientation_tag_is_backfilled_from_the_stored_metadata(tmp_path):
    """The tag was in raw_json all along, so no file has to be read again.

    A rescan of a large library on a slow drive is the thing this avoids: a
    single UPDATE reads the orientation out of the metadata each row already
    carries.
    """
    import json

    from photostats.core import db as dbmod

    db = tmp_path / "cache.db"
    conn = dbmod.connect(db)
    conn.executescript(legacy_schema(2))
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', '2')")
    conn.execute("INSERT INTO photos (rel_path, width, height, raw_json) VALUES (?,?,?,?)",
                 ("rotated.CR3", 6960, 4640, json.dumps({"Orientation": 8})))
    conn.execute("INSERT INTO photos (rel_path, width, height, raw_json) VALUES (?,?,?,?)",
                 ("plain.CR3", 6960, 4640, json.dumps({"Model": "X"})))
    conn.commit()
    conn.close()

    dbmod.init_db(db)

    conn = dbmod.connect(db, readonly=True)
    tags = dict(conn.execute("SELECT rel_path, orientation_tag FROM photos"))
    conn.close()
    assert tags["rotated.CR3"] == 8, "the tag stored in raw_json was not read back"
    assert tags["plain.CR3"] is None, "a row without the tag must stay NULL"


def test_the_raw_metadata_lives_in_its_own_table(indexed):
    """Schema v4: the JSON no query reads is out of the table every query scans."""
    _root, db, _ = indexed
    conn = connect(db)
    try:
        photos = conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
        raws = conn.execute("SELECT COUNT(*) FROM photo_raw").fetchone()[0]
        sample = conn.execute("SELECT raw_json FROM photo_raw LIMIT 1").fetchone()[0]
        columns = {row[1] for row in conn.execute("PRAGMA table_info(photos)")}
    finally:
        conn.close()
    assert raws == photos == 24
    assert sample and "SourceFile" in sample
    assert "raw_json" not in columns


def test_a_version_3_database_moves_the_raw_json_to_its_own_table(tmp_path):
    """The migration has to reach the 500k-row cache already on disk."""
    from photostats.core import db as dbmod

    db = tmp_path / "v3.db"
    conn = dbmod.connect(db)
    conn.executescript(legacy_schema(3))
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', '3')")
    conn.execute(
        "INSERT INTO photos (rel_path, raw_json, orientation_tag) VALUES (?,?,?)",
        ("full.jpg", '{"Model": "NIKON Z8"}', 1),
    )
    conn.execute(
        "INSERT INTO photos (rel_path, raw_json, orientation_tag) VALUES (?,?,?)",
        ("empty.jpg", None, 1),
    )
    conn.close()

    dbmod.init_db(db)
    dbmod.init_db(db)  # a second open must not try to migrate again

    conn = dbmod.connect(db, readonly=True)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(photos)")}
        raw = dict(conn.execute(
            "SELECT photos.rel_path, photo_raw.raw_json FROM photos "
            "LEFT JOIN photo_raw ON photo_raw.photo_id = photos.id"
        ))
        version = conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert "raw_json" not in columns
    assert raw["full.jpg"] == '{"Model": "NIKON Z8"}'
    assert raw["empty.jpg"] is None
    assert version == str(dbmod.SCHEMA_VERSION)


def test_a_refresh_requeues_every_photo_once(indexed):
    from photostats.core.scanner import mark_all_for_extraction, refresh_in_progress

    _root, db, _ = indexed
    conn = connect(db)
    try:
        assert not refresh_in_progress(conn), "a cache at rest is not refreshing"
        assert mark_all_for_extraction(conn) == 24, "every photo should be queued"
        assert refresh_in_progress(conn), "queued files leave a detectable gap"
        # Running the command again resumes; it must not re-queue from scratch.
        assert mark_all_for_extraction(conn) == 0
    finally:
        conn.close()


def test_a_refresh_resumes_on_the_next_scan_and_completes(indexed):
    from photostats.core.scanner import mark_all_for_extraction, refresh_in_progress

    root, db, _ = indexed
    conn = connect(db)
    mark_all_for_extraction(conn)
    conn.close()

    # The photos stay put while the re-read runs, so the numbers never blank out.
    assert counts(db, "SELECT COUNT(*) FROM photos") == [(24,)]

    result = scan(db, root)
    assert result.ok
    assert result.extracted == 24, "the queued files should be read again"
    conn = connect(db, readonly=True)
    try:
        assert not refresh_in_progress(conn)
    finally:
        conn.close()
    assert counts(
        db, "SELECT COUNT(*) FROM files WHERE representative = 1 AND photo_id IS NULL"
    ) == [(0,)]
