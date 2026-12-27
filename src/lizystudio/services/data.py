"""Data loading and column analysis service (BLUEPRINT §4.2.1, §5.2 Data)."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
from pandas.io.common import infer_compression  # type: ignore[import-not-found]

from lizystudio.api.errors import DataMismatchError, FileInvalidError
from lizystudio.backends.types import (
    ColumnInfo,
    ColumnsResponse,
    DataRef,
    FoldInfo,
    SplitPreview,
)
from lizystudio.security import get_max_df_memory

_logger = logging.getLogger(__name__)

# PR-B3 / R-5.2: above this on-disk size, route CSV reads through a
# chunked iterator that monitors deep memory usage between chunks. The
# 50 MB threshold is well below the 100 MB ``MAX_UPLOAD_BYTES`` ceiling,
# so most uploads still take the fast direct-read path; files that
# arrive via ``data/path`` from disk (no upload size cap) get the
# fail-fast guarantee.
CHUNKED_LOAD_THRESHOLD_BYTES = 50 * 1024 * 1024
# Tuned for ~50 MB of typical numeric data per chunk so memory
# accounting catches an oversize file within one extra chunk of slack.
_CSV_CHUNK_ROWS = 100_000

# P-0125: marks a fingerprint made from the column names and the values. One
# without it was made from the values alone, by an earlier Studio.
_NAMED_PREFIX = "n1:"
# The widest dtype of each kind of number, by ``dtype.kind``.
_WIDEST = {
    "b": "bool",
    "i": "int64",
    "u": "uint64",
    "f": "float64",
    "c": "complex128",
}
# What pandas gives a missing string or category.
_MISSING_HASH = np.uint64(2**64 - 1)


def _load_csv_chunked(p: Path, *, compression: Any = "infer") -> pd.DataFrame:
    """Stream a CSV in row-batches with a fail-fast memory guard.

    The function accumulates pandas chunks into a list and concatenates
    them at the end. Between chunks it sums each chunk's deep memory
    usage and raises ``FileInvalidError`` as soon as the running total
    exceeds the configured ``LIZYSTUDIO_MAX_DF_MEMORY`` limit — without
    waiting for ``check_dataframe_memory`` to run on the fully
    materialised frame.
    """
    max_bytes = get_max_df_memory()
    chunks: list[pd.DataFrame] = []
    running_bytes = 0
    for chunk in pd.read_csv(p, chunksize=_CSV_CHUNK_ROWS, compression=compression):
        running_bytes += int(chunk.memory_usage(deep=True).sum())
        if running_bytes > max_bytes:
            mem_mb = running_bytes / (1024 * 1024)
            limit_mb = max_bytes / (1024 * 1024)
            raise FileInvalidError(
                f"DataFrame memory usage ({mem_mb:.1f} MB) "
                f"exceeds limit ({limit_mb:.1f} MB). "
                f"Set LIZYSTUDIO_MAX_DF_MEMORY to increase."
            )
        chunks.append(chunk)
    if not chunks:
        # An empty CSV (header-only) still needs a DataFrame with the
        # declared columns. Re-read directly so the column dtypes match
        # what pandas would have inferred.
        return pd.read_csv(p, compression=compression)
    return pd.concat(chunks, ignore_index=True)


def load_dataframe(path: str, *, submitted_name: str | None = None) -> pd.DataFrame:
    """Load a CSV or Parquet file into a DataFrame.

    Files above ``CHUNKED_LOAD_THRESHOLD_BYTES`` are read through a
    chunked iterator that fails fast when the running deep-memory
    total would exceed ``LIZYSTUDIO_MAX_DF_MEMORY``. Smaller files,
    and parquet files of any size, take the direct ``pd.read_csv`` /
    ``pd.read_parquet`` path because the chunked overhead is wasted
    when there is no risk of OOM.
    """
    p = Path(path)
    name = Path(submitted_name) if submitted_name is not None else p
    if name.suffix == ".parquet":
        return pd.read_parquet(p)
    compression = infer_compression(str(name), "infer")
    try:
        size = p.stat().st_size
    except OSError:
        # Stat failures (broken symlinks, permission denied) are best
        # surfaced by pandas itself — fall through to the direct path.
        size = 0
    if size > CHUNKED_LOAD_THRESHOLD_BYTES:
        return _load_csv_chunked(p, compression=compression)
    return pd.read_csv(p, compression=compression)


def _values_fingerprint(df: pd.DataFrame) -> str:
    """The fingerprint before P-0125, still needed for the jobs that hold it.

    It does not see the column names, nor how the bits of a number are read.
    """
    rows: bytes = pd.util.hash_pandas_object(df).values.tobytes()  # type: ignore[union-attr]
    return hashlib.sha256(rows).hexdigest()[:16]


def _named_fingerprint(df: pd.DataFrame) -> str:
    """The fingerprint of the column names, in order, and the rows (P-0125).

    The names are a JSON array, so ``["a,b", "c"]`` and ``["a", "b,c"]``
    differ. ``repr`` stands in for a label JSON has no form for, because every
    data load makes a fingerprint and no label may fail it. The rows are the
    columns and then the index levels, each as its kind and one hash per value.
    """
    columns: list[Any] = [column for _, column in df.items()]
    levels = [df.index.get_level_values(i) for i in range(df.index.nlevels)]
    digest = hashlib.sha256(json.dumps(df.columns.tolist(), default=repr).encode())
    for values in (*columns, *levels):
        kind, hashes = _kind_and_hashes(values)
        digest.update(json.dumps(kind).encode())
        digest.update(hashes.tobytes())
    return _NAMED_PREFIX + digest.hexdigest()[:16]


def _kind_and_hashes(values: pd.Series | pd.Index) -> tuple[str, np.ndarray]:
    """How *values* are to be read, and one hash per value.

    pandas hashes the bits of a number or a date, and the text of most other
    objects, so ``1.0`` and ``4607182418800017408`` get one hash. The kind
    tells such values apart. Numbers are widened first, so their width is not
    part of it, and a category counts as its value.
    """
    dtype: Any = values.dtype
    if isinstance(dtype, pd.CategoricalDtype):
        kind, hashes = _kind_and_hashes(dtype.categories)
        codes = pd.Categorical(values).codes  # -1, the missing one, reads the last
        return kind, np.append(hashes, _MISSING_HASH)[codes]
    if dtype.kind in _WIDEST:
        return dtype.kind, _number_hashes(values, _WIDEST[dtype.kind])
    if isinstance(dtype, pd.StringDtype):
        kind = "string"
    elif dtype == "object":
        kind = pd.api.types.infer_dtype(values, skipna=True)
    else:
        kind = str(dtype)  # a date's unit and zone, a period's frequency
    raw = values.to_numpy() if isinstance(dtype, np.dtype) else values.array
    return kind, pd.util.hash_array(raw)


def _number_hashes(values: pd.Series | pd.Index, widest: str) -> np.ndarray:
    if isinstance(values.dtype, np.dtype):
        return pd.util.hash_array(values.to_numpy(dtype=widest))
    zero = np.zeros((), widest).item()
    hashes = pd.util.hash_array(values.to_numpy(dtype=widest, na_value=zero))
    hashes[np.asarray(values.isna())] = _MISSING_HASH
    return hashes


def matches_data_ref(dataframe: pd.DataFrame | None, ref: DataRef | None) -> bool:
    """Whether *dataframe* is the data *ref* was made from (P-0125).

    The shape and the fingerprint decide, not the path or the file name, so a
    copy or a new upload of the same file matches. The fingerprint is computed
    again by the formula that made the one in *ref*. Whatever cannot be
    compared does not match: values with no hash (dicts, lists, arrays) never
    got a fingerprint, so they are not the recorded data.
    """
    if dataframe is None or ref is None or dataframe.shape != tuple(ref.shape):
        return False
    named = ref.fingerprint.startswith(_NAMED_PREFIX)
    fingerprint = _named_fingerprint if named else _values_fingerprint
    try:
        return fingerprint(dataframe) == ref.fingerprint
    except TypeError as exc:
        _logger.warning("event='data.no_fingerprint' error=%s", exc)
        return False


def require_job_data(
    dataframe: pd.DataFrame | None, ref: DataRef, *, training: bool = False
) -> None:
    """Refuse *dataframe* when it is not the data the job recorded (P-0125).

    The relaunch routes call it before they touch the job, and every worker
    calls it (*training*) before its first training and before it copies a
    checkpoint, on the frame it is about to train on: the data can be replaced
    between the two, and a child process reads the file again.

    Raises:
        DataMismatchError: naming the job's file and shape.
    """
    if not matches_data_ref(dataframe, ref):
        raise DataMismatchError(ref, training=training)


def make_data_ref(
    df: pd.DataFrame,
    *,
    source_type: Literal["path", "upload"],
    path: str,
    filename: str,
) -> DataRef:
    """Build a DataRef with a fingerprint of the column names and the rows."""
    return DataRef(
        source_type=source_type,
        path=path,
        filename=filename,
        fingerprint=_named_fingerprint(df),
        shape=(df.shape[0], df.shape[1]),
    )


def get_preview(
    df: pd.DataFrame,
    rows: int = 50,
    max_cols: int | None = None,
) -> dict[str, Any]:
    """Return first N rows as a JSON-serialisable dict.

    Parameters
    ----------
    df:
        Source DataFrame.
    rows:
        Number of leading rows to include.
    max_cols:
        Optional column cap (P-0097). When provided, only the first
        ``max_cols`` columns are emitted in ``columns`` and ``data``;
        ``total_cols`` always reports the ground-truth column count so
        the SPA can show "showing N of M" without an extra round-trip.
        ``None`` preserves the pre-P-0097 behaviour of returning every
        column.
    """
    total_cols = len(df.columns)
    if max_cols is not None and max_cols < total_cols:
        preview = df.iloc[:rows, :max_cols]
    else:
        preview = df.head(rows)
    # Issue #855: as objects first, since a category or a nullable number
    # refuses the empty string and a missing date cannot be serialized.
    shown = preview.astype(object).where(preview.notna(), "")
    return {
        "columns": list(preview.columns),
        "data": shown.to_dict("records"),
        "total_rows": len(df),
        "total_cols": total_cols,
    }


def analyze_columns(
    df: pd.DataFrame,
    target: str | None = None,
) -> ColumnsResponse:
    """Analyze columns with auto-detection per BLUEPRINT §4.2.1."""
    n_rows = len(df)
    columns: list[ColumnInfo] = []

    for col in df.columns:
        if col == target:
            continue
        series = df[col]
        dtype_str = str(series.dtype)
        unique_count = int(series.nunique())

        suggested_excluded = False
        exclude_reason: Literal["id", "constant"] | None = None
        suggested_type: Literal["numeric", "categorical"]

        # Auto-exclusion rules
        if unique_count == n_rows:
            suggested_excluded = True
            exclude_reason = "id"
        elif unique_count <= 1:
            suggested_excluded = True
            exclude_reason = "constant"

        # Type suggestion
        if series.dtype == "object" or series.dtype.name in (
            "string",
            "category",
            "bool",
            "boolean",
        ):
            suggested_type = "categorical"
        elif pd.api.types.is_numeric_dtype(series):
            threshold = max(20, int(n_rows * 0.05))
            suggested_type = "categorical" if unique_count <= threshold else "numeric"
        else:
            suggested_type = "categorical"

        columns.append(
            ColumnInfo(
                name=str(col),
                dtype=dtype_str,
                unique_count=unique_count,
                suggested_type=suggested_type,
                suggested_excluded=suggested_excluded,
                exclude_reason=exclude_reason,
            )
        )

    # Auto-detect task from target column (BLUEPRINT §4.2.1).
    # Issue #270: a single-class target is ill-posed (no signal to predict),
    # so we leave suggested_task=None and let the user pick a different
    # target. Otherwise the previous heuristic would suggest "multiclass"
    # for an all-zero target and trigger a confusing LightGBM failure.
    suggested_task: Literal["binary", "multiclass", "regression"] | None = None
    if target and target in df.columns:
        target_series = df[target]
        target_unique = int(target_series.nunique())
        threshold = max(20, int(n_rows * 0.05))
        if target_unique < 2:
            suggested_task = None
        elif target_unique == 2:
            suggested_task = "binary"
        elif target_series.dtype == "object" or target_series.dtype.name == "category":
            # Object/category dtype is always multiclass (BLUEPRINT §4.2.1)
            suggested_task = "multiclass"
        elif target_unique <= threshold:
            suggested_task = "multiclass"
        else:
            suggested_task = "regression"

    return ColumnsResponse(
        target=target, suggested_task=suggested_task, columns=columns
    )


def get_describe(df: pd.DataFrame) -> list[dict[str, Any]]:
    """Return descriptive statistics for numeric columns."""
    desc = df.describe(include="all")
    col_stats: dict[str, Any] = desc.to_dict()  # type: ignore[assignment]
    return [{"column": col, **stats} for col, stats in col_stats.items()]


@dataclass
class ValueCount:
    """A single value-count pair for distribution display."""

    value: str
    count: int


@dataclass
class ColumnStats:
    """Column statistics with value distribution (H-0046)."""

    name: str
    dtype: str
    unique_count: int
    total_count: int
    null_count: int
    value_counts: list[ValueCount]


def get_column_value_counts(
    df: pd.DataFrame, col: str, *, top_n: int = 20
) -> ColumnStats:
    """Return value counts for a column, with top_n values and an 'other' bucket.

    Raises ``KeyError`` if the column does not exist.
    """
    if col not in df.columns:
        msg = f"Column '{col}' not found in DataFrame"
        raise KeyError(msg)

    series = df[col]
    total_count = len(series)
    null_count = int(series.isna().sum())
    unique_count = int(series.nunique())

    counts = series.value_counts(dropna=True)
    top = counts.head(top_n)

    value_counts: list[ValueCount] = [
        ValueCount(value=str(v), count=int(c)) for v, c in top.items()
    ]

    # Add "other" bucket if there are more values beyond top_n
    if len(counts) > top_n:
        other_count = int(counts.iloc[top_n:].sum())
        value_counts.append(ValueCount(value="__other__", count=other_count))

    return ColumnStats(
        name=col,
        dtype=str(series.dtype),
        unique_count=unique_count,
        total_count=total_count,
        null_count=null_count,
        value_counts=value_counts,
    )


# KFold-family strategies where fold sizes are computed from n_rows / n_splits
_KFOLD_STRATEGIES = frozenset(
    {
        "kfold",
        "stratified_kfold",
        "group_kfold",
        "stratified_group_kfold",
    }
)

# TimeSeriesSplit-family strategies with expanding/sliding window semantics
_TIME_SERIES_STRATEGIES = frozenset(
    {
        "time_series",
        "purged_time_series",
        "group_time_series",
    }
)


def split_preview_options(
    split: dict[str, Any],
) -> tuple[int, int | None, int | None]:
    """Map persisted limit names to splitter arguments and merge legacy gap aliases."""
    strategy = split.get("method")
    if strategy not in _TIME_SERIES_STRATEGIES:
        return 0, None, None
    if strategy == "purged_time_series":
        gap = int(split.get("purge_gap", split.get("purge_window", 0)))
        for key in ("embargo", "embargo_pct", "gap"):
            if key in split:
                gap += int(split[key])
                break
    else:
        gap = int(split.get("gap", 0))
    if strategy == "group_time_series":
        # Group limits count groups, which the row preview cannot represent.
        return gap, None, None
    train_limit = split.get("train_size_max")
    test_limit = split.get("test_size_max")
    return (
        gap,
        int(train_limit) if train_limit is not None else None,
        int(test_limit) if test_limit is not None else None,
    )


def compute_split_preview(
    n_rows: int,
    strategy: str,
    n_splits: int,
    *,
    gap: int = 0,
    max_train_size: int | None = None,
    max_test_size: int | None = None,
) -> SplitPreview:
    """Compute approximate fold sizes for a CV strategy using arithmetic only.

    No sklearn or backend calls are needed.  The calculation mirrors the
    splitters' row arithmetic:

    * KFold-family: each fold has ``n_rows - fold_size`` train rows and
      ``fold_size`` valid rows, where ``fold_size = n_rows // n_splits``
      (larger folds get +1 row for the remainder).
    * time_series: validation windows are aligned to the end of the data.
    * purged_time_series: validation uses equal chunks; folds with no training
      rows after the purge are omitted.
    * group_time_series: row-based approximation using equal chunks.
    * Time-series previews apply gaps and row limits without checking whether
      the splitter accepts the config.
    * blocked_group_kfold: not calculable without data — returns empty folds.

    Raises ``ValueError`` if ``n_splits < 2`` or ``n_rows < n_splits``.
    """
    if n_splits < 2:
        msg = f"n_splits must be >= 2, got {n_splits}"
        raise ValueError(msg)
    if n_rows < n_splits:
        msg = f"n_rows ({n_rows}) must be >= n_splits ({n_splits})"
        raise ValueError(msg)

    folds: list[FoldInfo] = []

    if strategy in _KFOLD_STRATEGIES:
        folds = _compute_kfold(n_rows, n_splits)
    elif strategy in _TIME_SERIES_STRATEGIES:
        folds = _compute_time_series(
            n_rows,
            n_splits,
            strategy=strategy,
            gap=gap,
            max_train_size=max_train_size,
            max_test_size=max_test_size,
        )
    # blocked_group_kfold: cannot compute without actual data columns

    return SplitPreview(strategy=strategy, n_splits=n_splits, folds=folds)


def _compute_kfold(n_rows: int, n_splits: int) -> list[FoldInfo]:
    """KFold-family: each fold uses one partition as valid, rest as train."""
    fold_size = n_rows // n_splits
    remainder = n_rows % n_splits
    folds: list[FoldInfo] = []
    for i in range(n_splits):
        # First `remainder` folds get one extra sample
        valid_size = fold_size + (1 if i < remainder else 0)
        train_size = n_rows - valid_size
        folds.append(FoldInfo(fold=i, train_size=train_size, valid_size=valid_size))
    return folds


def _compute_time_series(
    n_rows: int,
    n_splits: int,
    *,
    strategy: str,
    gap: int = 0,
    max_train_size: int | None = None,
    max_test_size: int | None = None,
) -> list[FoldInfo]:
    """Forward-chaining fold sizes with optional gap and row limits."""
    fold_size = n_rows // (n_splits + 1)
    test_size = fold_size
    if max_test_size is not None:
        test_size = (
            max_test_size
            if strategy == "time_series"
            else min(fold_size, max_test_size)
        )
    if strategy != "group_time_series" and max_train_size == 0:
        max_train_size = None

    folds: list[FoldInfo] = []
    for i in range(n_splits):
        if strategy == "time_series":
            train_size = max(n_rows - (n_splits - i) * test_size - gap, 0)
        elif strategy == "purged_time_series":
            train_size = (i + 1) * fold_size - gap
            if train_size <= 0:
                continue
        else:
            train_size = (i + 1) * test_size - gap
        if max_train_size is not None:
            train_size = min(train_size, max_train_size)
        if strategy == "group_time_series":
            train_size = max(train_size, 0)
        folds.append(
            FoldInfo(fold=len(folds), train_size=train_size, valid_size=test_size)
        )
    return folds
