"""Shared test fixtures."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Importing the server constructs its module-level app with the test Host.
os.environ["LIZYSTUDIO_ALLOWED_HOSTS"] = "testserver"

from lizystudio.server import create_app  # noqa: E402


@pytest.hookimpl(trylast=True)
def pytest_configure(config: pytest.Config) -> None:
    """Under an explicit --basetemp, drop a passing test's tmp_path at its end (#847).

    pytest keeps the last three runs in a directory it chose, but never removes a given
    one. ``-o tmp_path_retention_policy=all`` still keeps everything.
    """
    chosen = config.option.override_ini or []
    if config.option.basetemp and not any(
        option.startswith("tmp_path_retention_policy=") for option in chosen
    ):
        config._tmp_path_factory._retention_policy = "failed"  # type: ignore[attr-defined]


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Remove an explicit --basetemp after a fully passing run (#847).

    pytest removes the base directory itself only when it chose the location. It
    empties a given basetemp on first use, so nothing kept there was safe before. A run
    that never used it has not emptied it, and the directory is left alone.
    """
    config = session.config
    if not config.option.basetemp or exitstatus != 0:
        return
    factory = config._tmp_path_factory  # type: ignore[attr-defined]
    # The path pytest resolved and emptied: the option can name another directory.
    base = factory._basetemp
    if factory._retention_policy != "failed" or base is None:
        return
    try:
        shutil.rmtree(base)
    except OSError as exc:
        if isinstance(exc, FileNotFoundError) and not os.path.lexists(base):
            return  # a test removed it already
        # Not a warning: ``-W error`` would turn a passing run into a failing one.
        print(f"could not remove basetemp {base}: {exc}", file=sys.stderr)


@pytest.fixture(autouse=True)
def _disable_subprocess_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default all tests to thread mode (H-0036).

    Subprocess-specific tests override this by patching directly.
    """
    monkeypatch.setattr(
        "lizystudio.services.openmp_detect.should_use_subprocess",
        lambda: False,
    )


@pytest.fixture(autouse=True)
def _reset_ws_origin_cache() -> Iterator[None]:
    """Clear the WS origin allowlist cache before and after each test
    (H-0083). ``get_allowed_ws_origins`` is ``lru_cache``'d to avoid
    re-parsing ``os.environ`` on every WS handshake in production, but
    that process-wide memoisation otherwise leaks state between tests
    that monkeypatch ``LIZYSTUDIO_WS_ALLOWED_ORIGINS``.
    """
    from lizystudio.ws.progress import get_allowed_ws_origins

    get_allowed_ws_origins.cache_clear()
    yield
    get_allowed_ws_origins.cache_clear()


@pytest.fixture()
def tmp_jobs_dir(tmp_path: Path) -> Path:
    """Return a temporary directory for job storage."""
    return tmp_path / "jobs"


@pytest.fixture()
def client(
    tmp_jobs_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    """TestClient with isolated job storage. Enters lifespan context."""
    monkeypatch.setenv("LIZYSTUDIO_JOBS_DIR", str(tmp_jobs_dir))
    # Test CSVs live under the system temp root.
    tmp_root = Path(tempfile.gettempdir()).resolve()
    monkeypatch.setenv("LIZYSTUDIO_FILES_ROOT", str(tmp_root))
    # Force re-evaluation of module-level constant
    import lizystudio.security as sec

    monkeypatch.setattr(sec, "ALLOWED_FILES_ROOT", tmp_root)
    application = create_app()
    with TestClient(application) as c:
        yield c
