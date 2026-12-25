"""P-0134: the preflight admits only an absent study with a missing sidecar."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import lizyml
import optuna
import pytest
from lizyml.tuning import RoundRecord, StudyLineage, read_study_lineage

from lizystudio.backends.exceptions import (
    CheckpointIncompatibleError,
    StudyNotResumableError,
)
from lizystudio.backends.lizyml import study_continuation
from lizystudio.backends.lizyml.adapter import LizyMLAdapter
from lizystudio.backends.lizyml.pickle_compat import major_minor

pytestmark = pytest.mark.unit

STUDY_NAME = "studio-tune-p0134"


def _round(status: Any) -> RoundRecord:
    return RoundRecord(
        round=1,
        status=status,
        n_trials=3,
        n_finished=1 if status == "open" else 3,
        best_score_before=None,
        best_score_after=0.9 if status == "completed" else None,
    )


@pytest.mark.parametrize(
    "lineage",
    [
        StudyLineage(state="uninitialized"),
        StudyLineage(state="no_round"),
        StudyLineage(state="open", rounds=(_round("open"),), open_round=1),
        StudyLineage(state="completed", rounds=(_round("completed"),)),
        StudyLineage(state="failed", rounds=(_round("failed"),)),
    ],
    ids=lambda lineage: lineage.state,
)
def test_other_study_without_sidecar_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lineage: StudyLineage
) -> None:
    storage = f"sqlite:///{tmp_path / 'optuna.db'}"
    (tmp_path / "optuna.db").touch()
    monkeypatch.setattr(study_continuation, "read_study_lineage", lambda *_: lineage)

    with pytest.raises(CheckpointIncompatibleError) as excinfo:
        LizyMLAdapter().verify_study_continuable(storage, STUDY_NAME)

    assert type(excinfo.value) is CheckpointIncompatibleError
    assert excinfo.value.kind == "missing_meta"
    assert "The paused job has no checkpoint sidecar" in str(excinfo.value)


@pytest.mark.parametrize("state", ["legacy", "unreadable", "inconsistent", "open"])
@pytest.mark.parametrize("with_sidecar", [False, True], ids=["missing", "matching"])
def test_unresumable_lineage_refuses_before_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: Any, with_sidecar: bool
) -> None:
    # The open state here deliberately has no round number.
    lineage = StudyLineage(state=state)
    storage = f"sqlite:///{tmp_path / 'optuna.db'}"
    (tmp_path / "optuna.db").touch()
    if with_sidecar:
        (tmp_path / "model_meta.json").write_text(
            json.dumps({"lizyml_version": lizyml.__version__})
        )
    monkeypatch.setattr(study_continuation, "read_study_lineage", lambda *_: lineage)

    with pytest.raises(StudyNotResumableError) as excinfo:
        LizyMLAdapter().verify_study_continuable(storage, STUDY_NAME)

    assert excinfo.value.kind == "study_not_resumable"
    assert excinfo.value.state == state
    expected = (
        "The stored study has an open round lizyml did not number."
        if state == "open"
        else f"The stored study cannot be continued (lizyml state {state!r})."
    )
    assert str(excinfo.value) == expected


@pytest.mark.parametrize(
    ("case", "kind"),
    [
        ("missing_sidecar", None),
        ("other_minor", "lizyml_version_mismatch"),
        ("invalid_json", "corrupt_meta"),
        ("invalid_utf8", "corrupt_meta"),
        ("not_an_object", "corrupt_meta"),
        ("no_version_key", "lizyml_version_mismatch"),
        ("empty_version", "lizyml_version_mismatch"),
        ("non_string_version", "lizyml_version_mismatch"),
        ("unparseable_version", "lizyml_version_mismatch"),
        ("directory", "corrupt_meta"),
        ("installed_version", None),
        ("another_patch", None),
    ],
    ids=[
        "missing_sidecar",
        "other_minor",
        "invalid_json",
        "invalid_utf8",
        "not_an_object",
        "no_version_key",
        "empty_version",
        "non_string_version",
        "unparseable_version",
        "directory",
        "installed_version",
        "another_patch",
    ],
)
def test_absent_study_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, kind: str | None
) -> None:
    db = tmp_path / "optuna.db"
    storage = f"sqlite:///{db}"
    optuna.storages.RDBStorage(storage)
    assert db.is_file()
    assert read_study_lineage(storage, STUDY_NAME).state == "absent"

    mm = major_minor(lizyml.__version__)
    assert mm is not None
    major, minor = mm
    sidecar = tmp_path / "model_meta.json"
    versions = {
        "other_minor": f"{major}.{minor + 1}.0",
        "empty_version": "",
        "non_string_version": 21,
        "unparseable_version": "unknown",
        "installed_version": lizyml.__version__,
        "another_patch": f"{major}.{minor}.999",
    }
    payloads = {
        "invalid_json": b"{",
        "invalid_utf8": b'{"lizyml_version": "\xff"}',
        "not_an_object": b"[]",
        "no_version_key": b"{}",
        **{
            name: json.dumps({"lizyml_version": version}).encode()
            for name, version in versions.items()
        },
    }
    if case == "directory":
        sidecar.mkdir()
    elif case != "missing_sidecar":
        sidecar.write_bytes(payloads[case])

    calls: list[tuple[str, str]] = []

    def read(storage: str, study_name: str) -> StudyLineage:
        calls.append((storage, study_name))
        lineage = read_study_lineage(storage, study_name)
        assert lineage.state == "absent"
        return lineage

    monkeypatch.setattr(study_continuation, "read_study_lineage", read)
    adapter = LizyMLAdapter()
    if kind is None:
        adapter.verify_study_continuable(storage, STUDY_NAME)
    else:
        with pytest.raises(CheckpointIncompatibleError) as excinfo:
            adapter.verify_study_continuable(storage, STUDY_NAME)
        assert type(excinfo.value) is CheckpointIncompatibleError
        assert excinfo.value.kind == kind
        assert excinfo.value.recovery_hint == "Start a new Tune"
        assert "Start a new Tune" in str(excinfo.value)
    assert calls == [(storage, STUDY_NAME)]
