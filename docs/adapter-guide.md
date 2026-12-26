# Adapter Implementation Guide

This guide explains how to add a new ML backend to LizyStudio by implementing
the `BackendAdapter` protocol.

## Overview

LizyStudio uses a **protocol-based adapter pattern** to decouple the GUI from
specific ML libraries. Each adapter translates between LizyStudio's common types
and the backend library's native API.

```
Service layer  ──►  BackendAdapter Protocol  ──►  Your ML library
  (common types)       (interface)                 (native types)
```

## The BackendAdapter protocol

The protocol is defined in `src/lizystudio/backends/base.py`. Below is a summary
of the required methods, grouped by category.

### Identification

```python
@property
def info(self) -> BackendInfo:
    """Return backend name and version."""
```

### Config management

```python
def get_config_schema(self) -> ConfigSchema:
    """Return JSON Schema for the config form."""

def get_ui_schema(self) -> dict[str, Any]:
    """Return UI metadata (labels, grouping, parameter hints)."""

def validate_config(self, config: dict) -> list[dict]:
    """Validate config, return list of error dicts (empty = valid)."""

def get_default_config(self, task: str, target: str) -> dict:
    """Return a complete, valid default config for the given task/target."""

def load_config_from_file(self, content: bytes, filename: str) -> dict:
    """Parse a YAML or JSON config file into a dict."""
```

### Model lifecycle

```python
def create_model(self, config: dict, dataframe: pd.DataFrame) -> Any:
    """Create an internal model object from config and data."""

def fit(
    self,
    model: Any,
    *,
    params: dict | None = None,
    on_progress: ProgressCallback | None = None,
) -> FitSummary:
    """Train the model. Call on_progress for real-time updates."""

def tune(
    self,
    model: Any,
    *,
    on_progress: ProgressCallback | None = None,
) -> TuningSummary:
    """Run hyperparameter tuning."""

def predict(
    self,
    model: Any,
    data: pd.DataFrame,
    *,
    return_shap: bool = False,
) -> PredictionSummary:
    """Run inference on new data."""
```

### Evaluation

```python
def evaluate_table(self, model: Any) -> list[dict]:
    """Return metrics as a list of row dicts."""

def split_summary(self, model: Any) -> list[dict]:
    """Return per-fold CV summary."""

def importance(self, model: Any, kind: str = "split") -> dict[str, float]:
    """Return feature importance scores."""

def importance_kinds(self, model: Any) -> list[str]:
    """Return available importance types (e.g. ['split', 'gain', 'shap'])."""

def learning_curve_metrics(self, model: Any) -> list[str]:
    """Return eval metric names available for the learning-curve plot."""

def confusion_matrix(self, model: Any, threshold: float = 0.5) -> dict[str, Any]:
    """Return confusion matrix (classification only)."""

def plot(self, model: Any, plot_type: str, **kwargs: Any) -> PlotData:
    """Return a Plotly-compatible visualization."""

def available_plots(self, model: Any) -> list[str]:
    """Return available plot types."""
```

### Persistence

```python
def export_model(self, model: Any, path: str) -> str:
    """Save model artifacts to the given directory. Return resolved path."""

def export_code(self, model: Any, path: str) -> str:
    """Generate standalone Python code (no LizyStudio dependency)."""

def load_model(self, path: str) -> Any:
    """Restore a model from an export directory."""

def model_info(self, model: Any) -> dict[str, Any]:
    """Return model metadata (feature count, training date, etc.)."""
```

### Re-tune checkpoints (H-0062)

These methods enable the Re-tune / Resume flow that lets users add more
trials to a completed tune, or continue a failed tune from where it
stopped. A backend that does not support multi-round tuning may raise
``NotImplementedError`` here; the routes return a clear 4xx in that case.

```python
def save_checkpoint(self, model: Any, path: Any) -> None:
    """Persist the live tuner state (Optuna study, RNG, etc.) under path."""

def load_checkpoint(self, path: Any, *, allowed_root: Any | None = None) -> Any:
    """Restore the tuner state previously saved via save_checkpoint.

    ``allowed_root`` constrains where unpickling may read from
    (defense-in-depth against arbitrary-path pickle attacks).
    """

def verify_checkpoint_compatibility(self, job_dir: Any) -> None:
    """Raise on pickle schema mismatch or library-major-version skew.

    Issued before resume / re-tune so the user sees a clear
    PICKLE_INCOMPATIBLE error instead of a deserialisation crash.
    """

def verify_study_continuable(self, storage: str, study_name: str) -> None:
    """Raise CheckpointIncompatibleError for a study tune(resume=True) refuses.

    Issued by POST /jobs/{id}/unpause before the relaunch (P-0116 D4), so
    a study the backend cannot continue is refused with
    PICKLE_INCOMPATIBLE while the job stays paused.
    """

def verify_study_resumable(self, storage_path: Path, study_name: str) -> None:
    """Raise CheckpointIncompatibleError for a failed Tune's study that a
    Resume cannot continue.

    Issued by POST /jobs/{id}/resume before a child exists (P-0136). It
    reads one snapshot and never writes beside the stored study.
    """

def copy_study_for_resume(
    self, storage_path: Path, study_name: str, to_path: Path, to_name: str
) -> None:
    """Copy the study, and its version record, for a Resume child (P-0136).

    The checks of verify_study_resumable run again on the snapshot that is
    copied. The child then continues the copy with tune(resume=True).
    """

def preflight_checkpoint_dir(self, job_dir: Any) -> None:
    """Verify writability + picklable model state before tune starts.

    Catches config issues that would otherwise only surface after the
    first trial finishes and the checkpoint write fails.
    """
```

### Training memory budget (optional, P-0118)

`BackendMemoryGuard` is not part of `BackendAdapter`. A backend that leaves it
out trains with no memory check. One that has it is given the budget once per
process (`LIZYSTUDIO_TRAINING_MEMORY_BUDGET_GIB` in the server, the launch
arguments in a subprocess child), and must keep to it:

```python
@property
def memory_budget_bytes(self) -> int | None:
    """The budget in bytes; None when nothing is checked."""

def set_memory_budget(self, budget_bytes: int | None) -> None:
    """Take the budget, before any training."""

def estimate_fit_memory(self, config, dataframe) -> FitMemoryEstimate:
    """Estimate a Fit without training it. POST /fit calls this."""
```

- `fit` checks the model and params it is about to train, and raises
  `TrainingMemoryRefusedError` when they are over the budget (equal is within
  it) or cannot be estimated. This is the guarantee; the request's check only
  tells the user early.
- `tune` trains no trial over the budget, and fails rather than run without it.
- Record each decision, passes included, with
  `backends.memory_budget.log_decision`.

## Common types

All adapters must convert their native types to LizyStudio's common types,
defined in `src/lizystudio/backends/types.py`:

| Type | Purpose |
|------|---------|
| `BackendInfo` | Backend name and version |
| `ConfigSchema` | JSON Schema for config form |
| `FitSummary` | Training results (metrics, duration, etc.) |
| `TuningSummary` | Tuning results (best params, trials, etc.) |
| `PredictionSummary` | Inference results |
| `PlotData` | Plotly JSON figure |
| `ColumnInfo` | Column metadata (name, dtype, stats) |
| `ColumnsResponse` | Column list with target suggestion |

## ProgressCallback

The `ProgressCallback` protocol enables real-time progress reporting via
WebSocket:

```python
def on_progress(
    *,
    current: int,
    total: int,
    message: str,
    **extra: Any,
) -> None: ...
```

- When `total=0`, the operation length is unknown (show indeterminate indicator)
- The callback raises `CancelledError` or `PausedError` to stop the operation. If the library swallows an exception raised in its own callback, the adapter must carry it out another way and raise the same exception from `fit` / `tune` (P-0128)
- Call frequently during training for smooth progress bars

## Step-by-step implementation

### 1. Create the adapter module

```
src/lizystudio/backends/
├── my_backend.py          # Main adapter class
├── my_backend_constants.py  # UI schema constants (optional)
└── my_backend_metrics.py    # Metric definitions (optional)
```

### 2. Implement the protocol

```python
# src/lizystudio/backends/my_backend.py
from lizystudio.backends.base import BackendAdapter, BackendInfo
from lizystudio.backends.types import FitSummary, PlotData, ...

class MyBackendAdapter:
    """Adapter for MyMLLibrary."""

    @property
    def info(self) -> BackendInfo:
        return BackendInfo(name="my_backend", version="1.0.0")

    def get_config_schema(self) -> ConfigSchema:
        # Return JSON Schema describing all config parameters
        ...

    def fit(self, model, *, params=None, on_progress=None) -> FitSummary:
        # Train using your library, report progress, return common type
        ...

    # ... implement all other protocol methods
```

### 3. Register the adapter

Add your adapter to the registry in `src/lizystudio/backends/registry.py`:

```python
from lizystudio.backends.my_backend import MyBackendAdapter

ADAPTERS: dict[str, BackendAdapter] = {
    "lizyml": LizyMLAdapter(),
    "my_backend": MyBackendAdapter(),
}
```

### 4. Add the dependency

Add your ML library to `pyproject.toml`:

```toml
dependencies = [
    # ... existing deps
    "my-ml-library>=1.0",
]
```

### 5. Write tests

Create tests in `tests/test_my_backend.py` covering:
- Config schema generation and validation
- Model creation, fit, and predict
- Metrics, plots, and export
- Error handling for invalid inputs

### 6. Submit a proposal

Because adding a backend changes the `BackendAdapter` ecosystem, you need a
Proposal in [HISTORY.md](../HISTORY.md) before merging. See [CONTRIBUTING.md](../CONTRIBUTING.md)
for the change gate requirements.

## Reference implementation

The LizyML adapter (`src/lizystudio/backends/lizyml/` — split across
several modules per H-0070) is the reference implementation. Study it
for patterns on:

- Converting between native and common types
- Implementing progress callbacks
- Handling edge cases (empty data, missing features, etc.)
- Splitting complex logic into helper modules

---

_Last reconciled: 2026-05-01 against develop (post-PR #331). The Protocol surface lives in `src/lizystudio/backends/base.py` (split into BackendCore / BackendEvaluation / etc. via H-0068; `BackendAdapter` is the union alias). Drift between this guide and the Protocol is policed by `tests/contract/test_adapter_guide_method_names.py`._

