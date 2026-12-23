"""A small frame and the reference a job that uses it records.

A worker trains only on the data its job's ``data_ref`` was made from (P-0125),
so a test that runs one builds both from the same frame.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from lizystudio.backends.types import DataRef
from lizystudio.services.data import make_data_ref


def small_frame() -> pd.DataFrame:
    return pd.DataFrame({"x": [1, 2, 3], "y": [0, 1, 0]})


def ref_of(frame: pd.DataFrame, path: str | Path = "/data/x.csv") -> DataRef:
    """The reference a load of *frame* from *path* records; nothing is read."""
    return make_data_ref(
        frame, source_type="path", path=str(path), filename=Path(path).name
    )
