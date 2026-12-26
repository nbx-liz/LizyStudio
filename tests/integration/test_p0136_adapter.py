"""Resume's adapter boundary works with read-only URI paths and locked files."""

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from lizystudio.backends.exceptions import CheckpointIncompatibleError
from lizystudio.backends.lizyml.adapter import LizyMLAdapter
from tests.p0125_support import files_of
from tests.p0136_support import seed_study_files

pytestmark = pytest.mark.integration


def test_capture_uri_and_copy_keep_the_original_bytes(tmp_path: Path) -> None:
    ordinary = tmp_path / "ordinary"
    ordinary.mkdir()
    seed_study_files(ordinary, "parent")
    (ordinary / "model.pkl").write_bytes(b"unreadable checkpoint")
    source = tmp_path / "study with ? # % characters"
    shutil.move(ordinary, source)
    before = files_of(source)
    destination = tmp_path / "child with ? # % characters"
    destination.mkdir()
    adapter = LizyMLAdapter()
    adapter.verify_study_resumable(source / "optuna.db", "studio-tune-parent")
    adapter.copy_study_for_resume(
        source / "optuna.db",
        "studio-tune-parent",
        destination / "optuna.db",
        "studio-tune-child",
    )
    adapter.verify_study_resumable(destination / "optuna.db", "studio-tune-child")
    assert files_of(source) == before
    assert (destination / "model_meta.json").read_bytes() == before["model_meta.json"]
    assert set(files_of(destination)) == {"model_meta.json", "optuna.db"}


def test_exclusively_locked_study_refuses_without_writes(tmp_path: Path) -> None:
    seed_study_files(tmp_path, "parent")
    db = tmp_path / "optuna.db"
    before = files_of(tmp_path)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("BEGIN EXCLUSIVE")
        with pytest.raises(CheckpointIncompatibleError) as error:
            LizyMLAdapter().verify_study_resumable(db, "studio-tune-parent")
        assert error.value.kind == "study_not_resumable"
        assert "Start a new Tune" in str(error.value)
        assert "locked" not in str(error.value).lower()
    assert files_of(tmp_path) == before


@pytest.mark.parametrize("suffix", ["+local", ".dev3+local", "a1", "rc1"])
def test_build_suffix_keeps_the_same_minor(tmp_path: Path, suffix: str) -> None:
    seed_study_files(tmp_path, "parent")
    meta = tmp_path / "model_meta.json"
    record = json.loads(meta.read_text())
    record["lizyml_version"] += suffix
    meta.write_text(json.dumps(record))
    before = files_of(tmp_path)
    LizyMLAdapter().verify_study_resumable(tmp_path / "optuna.db", "studio-tune-parent")
    assert files_of(tmp_path) == before
