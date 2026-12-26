"""P-0130 legacy import, guarded deletion, and ledger compatibility."""

import errno
import shutil

import pytest
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient

from lizystudio import security
from lizystudio.server import create_app
from lizystudio.services.inference import InferenceStore
from lizystudio.services.jobs import JobStore
from tests.regression.p0119_harness import Env, Gate, env
from tests.regression.p0130_harness import (
    FIRST,
    SECOND,
    THIRD,
    assert_saved,
    candidate_ids,
    files_under,
    job_args,
    ledger_file,
    new_inference,
    predict,
    predictions,
    reaper,
    record,
    run_while_held,
    save_inference,
)

__all__ = ["env", "reaper"]


def _legacy_jobs(jobs_dir, monkeypatch, *, orphan=False):
    store = JobStore(jobs_dir)
    candidate_ids(monkeypatch, "job", FIRST, SECOND)
    old = store.create(**job_args())
    survivor = store.create(**job_args())
    save_inference(jobs_dir, old.job_id, f"inf_{FIRST}")
    save_inference(jobs_dir, survivor.job_id, f"inf_{SECOND}")
    if orphan:
        save_inference(jobs_dir, "no_metadata", f"inf_{THIRD}")
    (jobs_dir / "root-file").touch()
    (jobs_dir / survivor.job_id / "inferences" / "inference-file").touch()
    ledger_dir = jobs_dir / ".used_ids"
    if ledger_dir.is_dir():
        shutil.rmtree(ledger_dir)
    return old, survivor


@pytest.mark.parametrize("operation", ["claim", "job", "inference"])
def test_symlink_ledger_is_refused(tmp_path, tmp_jobs_dir, monkeypatch, operation):
    from lizystudio.services._id_ledger import IdLedger

    store = JobStore(tmp_jobs_dir)
    candidate_ids(monkeypatch, "job", FIRST)
    parent = store.create(**job_args())
    ledger_dir = tmp_jobs_dir / ".used_ids"
    target = tmp_path / "outside-ledger"
    target.mkdir()
    shutil.rmtree(ledger_dir)
    ledger_dir.symlink_to(target, target_is_directory=True)
    candidate_ids(monkeypatch, "job", SECOND)
    candidate_ids(monkeypatch, "inf", SECOND)
    inferences = InferenceStore(tmp_jobs_dir)

    with pytest.raises(OSError) as raised:
        if operation == "claim":
            IdLedger(tmp_jobs_dir).claim(f"job_{SECOND}")
        elif operation == "job":
            store.create(**job_args())
        else:
            new_inference(inferences, parent.job_id)
    assert raised.value.errno == errno.ELOOP
    assert list(target.iterdir()) == []
    assert {path.name for path in tmp_jobs_dir.iterdir()} == {
        ".used_ids",
        parent.job_id,
    }
    assert [job.job_id for job in store.list()] == [parent.job_id]
    assert not (store.job_dir(parent.job_id) / "inferences").exists()
    assert inferences.list_all() == []


@pytest.mark.parametrize("kind", ["job", "deleted-inference", "orphan-inference"])
def test_legacy_ids_survive_first_delete(tmp_jobs_dir, monkeypatch, reaper, kind):
    old, survivor = _legacy_jobs(tmp_jobs_dir, monkeypatch, orphan=True)
    store = JobStore(tmp_jobs_dir)
    gate = Gate()
    invoked = []
    first = THIRD if kind == "orphan-inference" else FIRST
    drawn = candidate_ids(
        monkeypatch, "job" if kind == "job" else "inf", first, "00000004"
    )

    def create():
        gate.hold()
        invoked.append(kind)
        if kind == "job":
            return store.create(**job_args()).job_id
        return predict(store, survivor, tmp_jobs_dir.parent).inf_id

    def delete():
        assert store.delete(old.job_id) == [old.job_id]
        assert not store.job_dir(old.job_id).exists()

    identifier = run_while_held(gate, create, delete)
    prefix = "job" if kind == "job" else "inf"
    assert invoked == [kind]
    assert identifier == f"{prefix}_00000004"
    assert drawn == [first, "00000004"]
    assert {p.name for p in (tmp_jobs_dir / ".used_ids").iterdir()} == {
        old.job_id,
        survivor.job_id,
        "no_metadata",
        f"inf_{FIRST}",
        f"inf_{SECOND}",
        f"inf_{THIRD}",
        identifier,
    }


@pytest.mark.parametrize("kind", ["job", "inf"])
def test_import_retry_precedes_claim(tmp_jobs_dir, monkeypatch, reaper, caplog, kind):
    from lizystudio.services._id_ledger import IdLedger

    old, survivor = _legacy_jobs(tmp_jobs_dir, monkeypatch)
    error = OSError("legacy import temporarily unavailable")
    import_existing = IdLedger.import_existing
    claim = IdLedger.claim
    claims = []
    gate = Gate()
    target = f"{kind}_{FIRST}"

    def fail_import(self):
        raise error

    def track_claim(self, identifier):
        if drawn:
            if identifier == target:
                gate.hold()
            claims.append(identifier)
        return claim(self, identifier)

    drawn = candidate_ids(monkeypatch, kind, FIRST, THIRD)
    with monkeypatch.context() as fault:
        fault.setattr(IdLedger, "import_existing", fail_import)
        fault.setattr(IdLedger, "claim", track_claim)
        a = JobStore(tmp_jobs_dir) if kind == "job" else InferenceStore(tmp_jobs_dir)
        b = JobStore(tmp_jobs_dir)
        with pytest.raises(OSError) as raised:
            if kind == "job":
                a.create(**job_args())
            else:
                a.save(record(survivor.job_id, f"inf_{THIRD}"), predictions())
        assert raised.value is error
        assert drawn == claims == []
        assert any(
            entry.exc_info and entry.exc_info[1] is error for entry in caplog.records
        )
    assert IdLedger.import_existing is import_existing
    monkeypatch.setattr(IdLedger, "claim", track_claim)

    def delete():
        assert ledger_file(tmp_jobs_dir, target).read_bytes() == b""
        assert b.delete(old.job_id) == [old.job_id]
        assert not b.job_dir(old.job_id).exists()
        assert ledger_file(tmp_jobs_dir, target).is_file()

    def create():
        if kind == "job":
            return a.create(**job_args()).job_id
        return new_inference(a, survivor.job_id).inf_id

    assert run_while_held(gate, create, delete) == f"{kind}_{THIRD}"
    assert claims == [target, f"{kind}_{THIRD}"]
    assert drawn == [FIRST, THIRD]


@pytest.mark.parametrize("kind", ["job", "inf"])
@pytest.mark.parametrize("method", ["iterdir", "stat"])
def test_failed_real_import_stays_unfinished(tmp_jobs_dir, monkeypatch, kind, method):
    from pathlib import Path

    from lizystudio.services._id_ledger import IdLedger

    old, survivor = _legacy_jobs(tmp_jobs_dir, monkeypatch)
    older_ids = {old.job_id, survivor.job_id, f"inf_{FIRST}", f"inf_{SECOND}"}
    before = files_under(tmp_jobs_dir)
    target = tmp_jobs_dir / old.job_id
    if method == "iterdir":
        target = target / "inferences"
    scan = getattr(Path, method)
    error = PermissionError(f"legacy scan denied: {target}")
    failures = []
    claim = IdLedger.claim
    claims = []

    def fail_scan(path, *args, **kwargs):
        if path == target:
            failures.append(path)
            raise error
        return scan(path, *args, **kwargs)

    def track_claim(self, identifier):
        won = claim(self, identifier)
        claims.append((identifier, won))
        return won

    def create():
        if kind == "job":
            return store.create(**job_args()).job_id
        return new_inference(store, survivor.job_id).inf_id

    fresh_candidates = (THIRD, "00000004")
    drawn = candidate_ids(monkeypatch, kind, *fresh_candidates)
    monkeypatch.setattr(IdLedger, "claim", track_claim)
    with monkeypatch.context() as fault:
        fault.setattr(Path, method, fail_scan)
        store = (
            JobStore(tmp_jobs_dir) if kind == "job" else InferenceStore(tmp_jobs_dir)
        )
        assert len(failures) == (1 if kind == "job" else 0)
        for _ in range(2):
            previous_failures = len(failures)
            with pytest.raises(PermissionError) as raised:
                create()
            assert raised.value is error
            assert len(failures) == previous_failures + 1
            assert drawn == []
            assert {identifier for identifier, _ in claims} <= older_ids
            for candidate in fresh_candidates:
                identifier = f"{kind}_{candidate}"
                assert not ledger_file(tmp_jobs_dir, identifier).exists()
                if kind == "job":
                    assert not store.job_dir(identifier).exists()
                    assert store.get(identifier) is None
                else:
                    path = tmp_jobs_dir / survivor.job_id / "inferences" / identifier
                    assert not path.exists()
                    assert store.get(survivor.job_id, identifier) is None

    assert {
        name: data
        for name, data in files_under(tmp_jobs_dir).items()
        if Path(name).parts[0] != ".used_ids"
    } == before

    drawn = candidate_ids(monkeypatch, kind, FIRST, THIRD)
    claims.clear()
    identifier = create()
    assert identifier == f"{kind}_{THIRD}"
    assert drawn == [FIRST, THIRD]
    assert {claimed for claimed, _ in claims[:-2]} == older_ids
    assert claims[-2:] == [(f"{kind}_{FIRST}", False), (identifier, True)]
    for used in older_ids | {identifier}:
        assert ledger_file(tmp_jobs_dir, used).read_bytes() == b""
    if kind == "job":
        assert store.get(identifier).job_id == identifier
    else:
        saved = store.get(survivor.job_id, identifier)
        assert saved.inf_id == identifier
        assert_saved(tmp_jobs_dir, saved)


@pytest.mark.parametrize(
    "target",
    [
        "ledger",
        "dot",
        "absolute-ledger",
        "absolute-root",
        "relative-ledger",
        "parent",
        "file",
        "nested",
    ],
)
def test_delete_accepts_only_direct_job_directories(tmp_jobs_dir, target):
    store = JobStore(tmp_jobs_dir)
    job = store.create(**job_args())
    marker = ledger_file(tmp_jobs_dir, job.job_id)
    marker.parent.mkdir(exist_ok=True)
    marker.touch(exist_ok=True)
    job_dir = store.job_dir(job.job_id)
    nested = job_dir / "nested"
    nested.mkdir()
    (nested / "keep").touch()
    (tmp_jobs_dir / "file").touch()
    paths = {
        "ledger": ".used_ids",
        "dot": ".",
        "absolute-ledger": str(tmp_jobs_dir / ".used_ids"),
        "absolute-root": str(tmp_jobs_dir),
        "relative-ledger": "./.used_ids",
        "parent": f"{job.job_id}/..",
        "file": "file",
        "nested": f"{job.job_id}/nested",
    }
    snapshot = files_under(tmp_jobs_dir)
    assert store.delete(paths[target]) == []
    assert files_under(tmp_jobs_dir) == snapshot
    assert ledger_file(tmp_jobs_dir, job.job_id).is_file()
    with pytest.raises(ValueError, match="outside allowed root"):
        store.delete("..")


def test_cascade_checks_resolved_targets(tmp_jobs_dir, monkeypatch):
    store = JobStore(tmp_jobs_dir)
    root = store.create(**job_args())
    survivor = store.create(**job_args())
    nested = store.job_dir(survivor.job_id) / "nested"
    nested.mkdir()
    (nested / "keep").touch()
    before = files_under(store.job_dir(survivor.job_id))

    def children(job_id):
        if job_id == root.job_id:
            return [".used_ids", f"{survivor.job_id}/nested", f"{root.job_id}/.."]
        return []

    monkeypatch.setattr(store._lineage, "get_child_job_ids", children)
    assert store.delete(root.job_id, cascade=True) == [root.job_id]
    assert not store.job_dir(root.job_id).exists()
    assert files_under(store.job_dir(survivor.job_id)) == before
    assert ledger_file(tmp_jobs_dir, root.job_id).is_file()


def test_cascade_visits_concurrently_deleted_child(tmp_jobs_dir, monkeypatch, reaper):
    store = JobStore(tmp_jobs_dir)
    root = store.create(**job_args())
    child = store.create(**job_args(parent_job_id=root.job_id))
    grandchild = store.create(**job_args(parent_job_id=child.job_id))
    gate = Gate()
    get_children = store._lineage.get_child_job_ids

    def hold_after_scan(job_id):
        children = get_children(job_id)
        if job_id == root.job_id:
            assert children == [child.job_id]
            gate.hold()
        return children

    def delete_child():
        assert store.delete(child.job_id) == [child.job_id]
        assert not store.job_dir(child.job_id).exists()
        assert store.job_dir(grandchild.job_id).is_dir()

    monkeypatch.setattr(store._lineage, "get_child_job_ids", hold_after_scan)
    deleted = run_while_held(
        gate, lambda: store.delete(root.job_id, cascade=True), delete_child
    )
    assert deleted == [root.job_id, child.job_id, grandchild.job_id]
    for identifier in deleted:
        assert not store.job_dir(identifier).exists()
        assert ledger_file(tmp_jobs_dir, identifier).read_bytes() == b""


def _legacy_inferences_name(jobs_dir, with_inference):
    expected = []
    if with_inference:
        job = JobStore(jobs_dir).create(**job_args())
        expected.append(save_inference(jobs_dir, job.job_id, f"inf_{FIRST}"))
    (jobs_dir / "inferences").mkdir(parents=True)
    ledger = ledger_file(jobs_dir, "inferences").parent
    if ledger.is_dir():
        shutil.rmtree(ledger)
    return expected


@pytest.mark.parametrize("with_inference", [False, True], ids=["empty", "populated"])
def test_list_all_ignores_imported_inferences_name(tmp_jobs_dir, with_inference):
    expected = _legacy_inferences_name(tmp_jobs_dir, with_inference)
    reader = InferenceStore(tmp_jobs_dir)
    assert reader.list_all() == expected
    JobStore(tmp_jobs_dir)
    marker = ledger_file(tmp_jobs_dir, "inferences")
    assert marker.read_bytes() == b""
    assert reader.list_all() == expected
    assert marker.read_bytes() == b""


def test_disk_readers_and_recovery_match_without_ledger(tmp_path, tmp_jobs_dir):
    store = JobStore(tmp_jobs_dir)
    root = store.create(**job_args())
    child, _ = store.create_child(**job_args(parent_job_id=root.job_id))
    saved = save_inference(tmp_jobs_dir, root.job_id, f"inf_{FIRST}")
    assert ledger_file(tmp_jobs_dir, saved.inf_id).read_bytes() == b""

    legacy = tmp_path / "legacy"
    shutil.copytree(tmp_jobs_dir, legacy, ignore=shutil.ignore_patterns(".used_ids"))
    legacy_store = JobStore(legacy)
    shutil.rmtree(legacy / ".used_ids")
    with_ledger = InferenceStore(tmp_jobs_dir)
    without_ledger = InferenceStore(legacy)
    assert store.list() == legacy_store.list()
    assert store.get_lineage_tree(root.job_id) == legacy_store.get_lineage_tree(
        root.job_id
    )
    assert with_ledger.list(root.job_id) == without_ledger.list(root.job_id) == [saved]
    assert with_ledger.list_all() == without_ledger.list_all() == [saved]
    assert store.recover() == legacy_store.recover()
    assert {job.job_id: job.status for job in store.list()} == {
        root.job_id: "failed",
        child.job_id: "failed",
    }
    assert store.get_lineage_tree(root.job_id) == legacy_store.get_lineage_tree(
        root.job_id
    )


@pytest.mark.integration
class TestLedgerHttp:
    @pytest.mark.parametrize(
        "with_inference", [False, True], ids=["empty", "populated"]
    )
    def test_history_ignores_imported_inferences_name(
        self, client, tmp_jobs_dir, with_inference
    ):
        expected = _legacy_inferences_name(tmp_jobs_dir, with_inference)
        before = client.get("/api/inference/history")
        assert before.status_code == 200
        assert before.json() == jsonable_encoder(expected)
        JobStore(tmp_jobs_dir)
        marker = ledger_file(tmp_jobs_dir, "inferences")
        assert marker.read_bytes() == b""
        after = client.get("/api/inference/history")
        assert after.status_code == 200
        assert after.json() == before.json()
        assert marker.read_bytes() == b""

    @pytest.mark.parametrize("kind", ["job", "inf"])
    def test_import_failure_keeps_server_readable(
        self, tmp_path, tmp_jobs_dir, monkeypatch, caplog, kind
    ):
        from lizystudio.services._id_ledger import IdLedger

        old, survivor = _legacy_jobs(tmp_jobs_dir, monkeypatch)
        error = PermissionError("legacy import denied")
        tried_claims = []
        claim = IdLedger.claim

        def fail_import(self):
            raise error

        def record_claim(self, identifier):
            tried_claims.append(identifier)
            return claim(self, identifier)

        monkeypatch.setattr(IdLedger, "import_existing", fail_import)
        monkeypatch.setattr(IdLedger, "claim", record_claim)
        monkeypatch.setenv("LIZYSTUDIO_JOBS_DIR", str(tmp_jobs_dir))
        monkeypatch.setattr(security, "ALLOWED_FILES_ROOT", tmp_path)
        with TestClient(create_app()) as client:
            assert any(
                entry.exc_info and entry.exc_info[1] is error
                for entry in caplog.records
            )
            assert client.get("/api/health/ready").status_code == 200
            rows = client.get("/api/jobs").json()
            assert {row["job_id"] for row in rows} == {old.job_id, survivor.job_id}
            assert client.delete(f"/api/jobs/{old.job_id}").status_code == 200
            assert not (tmp_jobs_dir / old.job_id).exists()
            # The ledger is writable. Import is the only fault injected.
            assert claim(IdLedger(tmp_jobs_dir), "writability-probe")
            with pytest.raises(PermissionError) as raised:
                if kind == "job":
                    server = Env(client, tmp_path, monkeypatch)
                    candidate_ids(monkeypatch, "job", THIRD)
                    server.post("/api/workspace/fit")
                else:
                    InferenceStore(tmp_jobs_dir).save(
                        record(survivor.job_id, f"inf_{THIRD}"), predictions()
                    )
            assert raised.value is error
            assert tried_claims == []

    def test_health_and_file_browser_ignore_ledger(self, env):
        store = env.store
        job = store.create(**job_args())
        saved = save_inference(store.jobs_dir, job.job_id, f"inf_{FIRST}")
        assert_saved(store.jobs_dir, saved)
        ledger_dir = ledger_file(store.jobs_dir, job.job_id).parent
        assert ledger_file(store.jobs_dir, job.job_id).read_bytes() == b""

        def observe():
            paths = ("/api/health", "/api/health/ready", "/api/files")
            responses = [
                env.client.get(path, params={"path": str(store.jobs_dir)})
                for path in paths
            ]
            assert [response.status_code for response in responses] == [200, 200, 200]
            return [response.json() for response in responses]

        with_ledger = observe()
        assert [entry["name"] for entry in with_ledger[-1]["entries"]] == [job.job_id]
        direct = env.client.get("/api/files", params={"path": str(ledger_dir)}).json()
        assert direct["entries"] == [] and direct["parent"] == str(
            store.jobs_dir.resolve()
        )
        shutil.rmtree(ledger_dir)
        assert observe() == with_ledger
        missing = env.client.get("/api/files", params={"path": str(ledger_dir)}).json()
        assert missing["entries"] == [] and missing["parent"] is None
