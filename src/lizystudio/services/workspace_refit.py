"""Read the config and data to use for Re-fit (P-0142)."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from lizystudio.api.errors import (
    FileInvalidError,
    JobDataUnavailableError,
    JobResultUnavailableError,
    PathNotFoundError,
)
from lizystudio.security import check_dataframe_memory, resolve_user_path
from lizystudio.services.data import load_dataframe, make_data_ref, matches_data_ref

if TYPE_CHECKING:
    import pandas as pd

    from lizystudio.backends.types import DataRef
    from lizystudio.services.jobs import Job, JobStore
    from lizystudio.services.workspace import WorkspaceState


def _config_section(config: dict[str, Any], key: str) -> dict[str, Any]:
    section = config.get(key)
    if isinstance(section, dict):
        return section
    new_section: dict[str, Any] = {}
    config[key] = new_section
    return new_section


def refit_config(job_store: JobStore, job: Job) -> dict[str, Any]:
    """Build the Fit config from the job's row and completed Tune values."""
    config = deepcopy(job.config)
    config.pop("tuning", None)
    if job.job_type == "tune" and job.status == "completed":
        best_params = job_store.read_best_params(job.job_id)
        if best_params is None:
            raise JobResultUnavailableError(job.job_id)
        model = _config_section(config, "model")
        _config_section(model, "params").update(best_params)
        training = _config_section(config, "training")
        _config_section(training, "early_stopping")["inner_valid_explicit"] = False
    return config


def refit_data(
    view: WorkspaceState, ref: DataRef
) -> tuple[pd.DataFrame, DataRef, Literal["kept", "loaded", "loaded_changed"]]:
    """Reuse matching workspace data or read and fingerprint the job's file."""
    dataframe, data_ref = view.dataframe, view.data_ref
    if matches_data_ref(dataframe, ref):
        assert dataframe is not None and data_ref is not None
        return dataframe, data_ref, "kept"

    path = ref.path
    if ref.source_type == "upload" and not view.is_tracked_temp_file(path):
        raise JobDataUnavailableError(ref.filename)
    try:
        if ref.source_type != "upload":
            path = str(resolve_user_path(Path(path)))
        dataframe = load_dataframe(path)
        check_dataframe_memory(dataframe)
        data_ref = make_data_ref(
            dataframe, source_type=ref.source_type, path=path, filename=ref.filename
        )
    except PathNotFoundError as exc:
        raise JobDataUnavailableError(ref.filename) from exc
    except OSError as exc:
        # Gzip and Parquet readers report damaged content without an errno.
        if exc.errno is None:
            raise FileInvalidError(str(exc)) from exc
        raise JobDataUnavailableError(ref.filename) from exc
    except FileInvalidError:
        raise
    except Exception as exc:  # noqa: BLE001 - pandas raises a wide variety
        raise FileInvalidError(str(exc)) from exc

    if matches_data_ref(dataframe, ref):
        return dataframe, data_ref, "loaded"
    return dataframe, data_ref, "loaded_changed"
