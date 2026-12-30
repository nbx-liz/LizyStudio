# API Reference

LizyStudio exposes a REST API on `http://localhost:8501/api`. This document
summarizes all available endpoints. For the full specification, see
[BLUEPRINT.md](../BLUEPRINT.md) §5.

## Interactive docs

When the server is running, visit:
- **Swagger UI:** http://localhost:8501/docs
- **ReDoc:** http://localhost:8501/redoc
- **OpenAPI JSON:** http://localhost:8501/openapi.json

## Common conventions

- **Base path:** `/api`
- **Content-Type:** `application/json` (except file uploads)
- **Success means committed:** a `2xx` from `/api/workspace/**` means the side
  effect happened (P-0110). There is no `saved` flag to check.
- **Error format** of a LizyStudio error (one with a code from
  [Error codes](#error-codes)) depends on the path (P-0110):

  | Path | Media type | Body |
  |------|------------|------|
  | `/api/workspace` and below | `application/problem+json` | RFC 9457 Problem Details |
  | Every other path (`/api/jobs/**`, `/api/inference/**`, `/api/files/**`, ...) | `application/json` | Legacy `{"error": {...}}` envelope |

  Failures that are not LizyStudio errors keep the framework's default body
  on every path: a `405` (`{"detail": "Method Not Allowed"}`) and an
  unhandled `500`. A `GET` of an unknown `/api/workspace/...` route depends
  on whether the server serves the built frontend: with the build present,
  the SPA catch-all answers a LizyStudio `404 NOT_FOUND` (Problem Details);
  without it (for example a backend run before `pnpm build`), FastAPI
  answers its own `404` `{"detail": "Not Found"}`. The catch-all is
  `GET`-only, so with the build present any other method on an unknown
  route answers `405` `{"detail": "Method Not Allowed"}`.

### Problem Details (`/api/workspace/**`)

Every member is always present. `type` is always `"about:blank"`, so `title`
is the HTTP reason phrase of `status`; the problem is identified by `code`
(see [Error codes](#error-codes)). `detail` is the human-readable message,
`details` carries the structured payload (`job_id`, `recovery_hint`, ...), and
`validation_errors` is the list of validation entries on `VALIDATION_ERROR`
and `null` otherwise. The OpenAPI component is `ProblemDetails`.

`422` — blocking config validation (`PUT /config`, `POST /config/upload`,
`POST /fit`, `POST /tune`). On `PUT /config` and `POST /config/upload` the
config was **not** saved. On `POST /fit` and `POST /tune` see the ordering
note below:

```json
{
  "type": "about:blank",
  "title": "Unprocessable Entity",
  "status": 422,
  "detail": "Config validation failed",
  "code": "VALIDATION_ERROR",
  "details": {},
  "validation_errors": [
    {
      "path": "split.n_splits",
      "message": "n_splits=1000 is greater than the number of samples in the loaded dataset (n_rows=50). Reduce Folds to at most 50.",
      "severity": "error",
      "suggested_fix": "Set Folds (split.n_splits) to 50 or fewer."
    }
  ]
}
```

On `PUT /config` and `POST /config/upload`, `validation_errors` carries every
entry, warnings included; only `severity: "error"` entries cause the 422.
The backend decides first. A Tune setting that it refuses, such as an unknown
key under `tuning.optuna.params`, is an error: the answer is the `422` above and
nothing is saved. A Tune setting that the backend accepts but LizyStudio cannot
hold, such as `tuning.model_params`, `tuning.training` or a `timeout` of `1.5`,
is a warning whose `path` names it: that setting is not used, and the others are
saved (P-0139). `PATCH /config` drops such a setting too, but its answer has no
`validation_errors`; `POST /config/validate` names what a body would lose.
`POST /fit` and `POST /tune` list the blocking entries only.

**Ordering on `POST /fit` and `POST /tune`.** A request whose header
`X-Workspace-Contents` names other contents than the present ones is refused
before its config is validated: `409 JOB_CONFLICT` while a job holds the slot,
else `409 WORKSPACE_REPLACED`, and nothing is saved (P-0143, below). Then an inline
`{"config": ...}` body is validated; when it has a blocking entry the answer is `422`
and nothing is saved. When it passes, it **is saved** to the workspace
(P-0086, with its `tuning` block moved to the Tune overrides) before the
later gates run, except in these cases, where nothing is saved. A request without the
header: the workspace was reset during the request (`409 WORKSPACE_RESET`), or else a
job holds the slot (`409 JOB_CONFLICT`, P-0129). A request with the header: a job holds the
slot (`409 JOB_CONFLICT`), or else a data load, a Re-fit or a reset replaced the contents
at any time before the save (`409 WORKSPACE_REPLACED`). A later refusal does not undo the save:
`409 WORKSPACE_REPLACED` when the contents were replaced after it (the saved config
stays after a data load; a Re-fit or a reset has replaced it),
`400 WORKSPACE_NO_DATA`, `409 JOB_CONFLICT` because the config, the Tune
settings or the data changed after they were validated, on `POST /fit` the `422` of the
training memory budget (P-0118), and on `POST /tune` the `422`
of the materialized Tune config, of the Re-tune settings (P-0140, below) and of the
search-space run gate (an
inverted Range, a log Range with `low <= 0`, or no row left to search,
P-0123; a config without any row or Fixed mark, as with a backend that has no
catalog, is not refused). The search-space gate runs only at Tune time, so the same config is saved without complaint by
`PUT /config`.

**Re-tune settings on `POST /tune` (P-0140).** A `tuning.re_tune` that the Tune
cannot use answers `422 VALIDATION_ERROR`, and no job is created. There is one
entry per unusable setting, with the `path` `tuning.re_tune.n_rounds` (an integer
from 1 to 20), `tuning.re_tune.n_trials` (an integer from 1 to 10000, or `null`)
or `tuning.re_tune.boundary_threshold` (a number greater than 0 and less than
0.5, or `null`). `PUT /config`, `PATCH /config`, `POST /config/upload` and
`POST /config/validate` do not check these values.

**Training memory budget on `POST /fit` (P-0118).** A Fit whose estimated
memory is over `LIZYSTUDIO_TRAINING_MEMORY_BUDGET_GIB` (GiB, default 4, `off`
for no check) answers `422 VALIDATION_ERROR` with one entry, and no job is
created. Its `path` is the setting to change first: `model.params.max_depth`
(the number of leaves is derived from it), `model.params.num_leaves` (set
explicitly) or `model.params.n_estimators` (default leaves). A Fit that cannot
be estimated is refused the same way, with an empty `path` and the reason in
`message`. `PUT /config` does not estimate.

**A seed outside 0 to 4294967295 (P-0135).** With a budget set, `POST /fit`
answers `422 VALIDATION_ERROR` with one entry whose `path` is the seed's setting
(for example `training.seed`), and no job is created. With the budget `off`, and
always on `POST /tune`, the job starts and fails with `BACKEND_INPUT_REJECTED`
before any model is trained. `PUT /config` saves such a seed.

A `422` on these four routes can also be the legacy envelope under
`application/json`: a request body that cannot be parsed (FastAPI request
validation). The OpenAPI schema lists both media types for those 422s.

`409` — a config write while a job is running:

```json
{
  "type": "about:blank",
  "title": "Conflict",
  "status": 409,
  "detail": "Config is locked while job job_042 is running",
  "code": "WORKSPACE_LOCKED",
  "details": { "job_id": "job_042" },
  "validation_errors": null
}
```

Other workspace errors (`WORKSPACE_NO_DATA`, `PATH_NOT_FOUND`, `FILE_INVALID`,
...) use the same shape with their own `status` and `code`.

`title` is the reason phrase of the running Python's `http.HTTPStatus`; for
422 it is `"Unprocessable Content"` on Python 3.13 and later. Match on
`status` and `code`, not on `title`.

A request body that cannot be parsed at all (FastAPI's request validation)
still answers `422` with the legacy envelope below, on every path.

### Legacy envelope (every other path)

```json
{
  "error": {
    "code": "JOB_NOT_FOUND",
    "message": "Job not found: job_042",
    "details": {}
  }
}
```

## Endpoints

### Backend

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/backends` | List available ML backends |
| GET | `/api/backends/ui-schema` | UI metadata for config forms |

### Workspace — Contents

`contents_id` is a random string that names what the workspace holds. Loading
data, `POST /api/workspace/config/from-job` and a reset give it a new value, also
when the same file is loaded again; a restart of the server does too. Saving a
config or Tune settings does not.

`PUT /config`, `PATCH /config`, `PUT /config/tuning-overrides`,
`POST /config/upload`, `POST /fit` and `POST /tune` accept the optional header
`X-Workspace-Contents`. When it names other contents than the present ones, the
answer is `409 WORKSPACE_REPLACED`: a client that still shows the previous data
cannot save its settings for the new data or start a job with them. A job lock
(`WORKSPACE_LOCKED`, `JOB_CONFLICT`) answers first. On these six routes a request with the
header gets `WORKSPACE_REPLACED` instead of `WORKSPACE_RESET`. Without the header nothing
changes, and every other route ignores it (P-0143).

### Workspace — Config

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/workspace/status` | Current workspace state. `active_job` is the job that locks the workspace, `{job_id, status}` with `pending`, `running` or `paused`, or `null` (P-0129). `contents_id` names the present contents, `refit_running` tells whether a `POST /api/workspace/config/from-job` has not ended yet, and `data_ref.path` is the path of the loaded data (P-0143) |
| POST | `/api/workspace/reset` | Reset workspace |
| GET | `/api/workspace/config/schema` | JSON Schema for config form |
| GET | `/api/workspace/config/defaults` | Default config (query: `task`, `target`) |
| GET | `/api/workspace/config` | Current config |
| PUT | `/api/workspace/config` | Replace config. `200 {config, validation_errors}` when saved (`validation_errors` holds warnings only, for the submitted body); `422` Problem Details when a blocking entry refuses it; `409 WORKSPACE_LOCKED` while a job is pending, running or paused. The `200` `config` is the stored view, equal to the next `GET /api/workspace/config`, not the body (P-0124). A body without a `tuning` key keeps the Tune overrides and the stored `tuning.re_tune`; a `tuning` block replaces both (P-0122) |
| PATCH | `/api/workspace/config` | Partial config update. The operations apply to the stored view; a changed `tuning` replaces the Tune settings as in `PUT /api/workspace/config`, and removing it restores the defaults. An `unset` of a path that is not there does nothing (P-0139). The `200` `config` is the stored view, equal to the next `GET /api/workspace/config` (P-0124) |
| POST | `/api/workspace/config/validate` | Validate config (dry run). Without a body: the stored view, with the data loaded at that moment (P-0139). With a body too, the row count and the values of the data are read from one moment (P-0142) |
| POST | `/api/workspace/config/upload` | Load config from YAML/JSON file. `200` and `422` as for `PUT /api/workspace/config`; `400` when the file cannot be read or parsed. `409 WORKSPACE_LOCKED` while a job holds the slot (P-0129). Its `tuning` replaces the Tune settings; a file without one restores the defaults (P-0139). The `200` `config` is the stored view, equal to the next `GET /api/workspace/config`, not the file (P-0124) |
| POST | `/api/workspace/config/from-job` | Put a job's data and config into the workspace in one step (P-0142). Body `{job_id, replace}`; `replace` is `false` by default, and an unknown field answers `422`. The config is the job's without `tuning`; for a completed Tune its best values are laid over it, as `Apply to Fit` does. The data is the loaded one when it is the job's (`kept`), else the job's file as it is now: `loaded`, or `loaded_changed` when it is not the data that the job recorded. `200 {config, validation_errors, data, contents_id}`: `contents_id` is the name that this request gave the workspace (P-0143), `config` is the stored view, `validation_errors` holds warnings only. The stored Tune settings stay. Any other answer leaves the data, the config and the Tune settings as they were: `400 JOB_NOT_REFITTABLE` or `FILE_INVALID`, `404 JOB_NOT_FOUND` (also for a job whose record cannot be read), `409 WORKSPACE_LOCKED` (also under a paused Tune), `WORKSPACE_NOT_EMPTY`, `WORKSPACE_CHANGED`, `WORKSPACE_RESET`, `JOB_DATA_UNAVAILABLE` or `JOB_RESULT_UNAVAILABLE`, and `422` as for `PUT /api/workspace/config` |
| GET | `/api/workspace/config/download` | Download the stored view, the config of `GET /api/workspace/config`, as YAML. It includes the Tune settings (P-0139) |
| GET | `/api/workspace/config/tuning-snapshot` | Tune settings as `{tuning_effective, tuning_defaults, tuning_overrides}`: the values a Tune would use, the backend's defaults for the task, and what the user set (P-0109). A search-space row stored as `{"type": "fixed"}` is not searched: `tuning_effective.space` leaves it out, and `user_set_paths` names it (P-0123) |
| PUT | `/api/workspace/config/tuning-overrides` | Replace everything the user set for the Tune. A setting that the body leaves out uses the default; one that it holds counts as set by the user, also when it equals the default or is `timeout: null`. An unknown field answers `422`. Locked like `PUT /api/workspace/config`. Answers `{tuning_effective}` (P-0109) |

### Workspace — Data

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/workspace/data/upload` | Upload CSV/Parquet file. `409 WORKSPACE_LOCKED` while a job is pending or running; allowed while it is paused (P-0129). The answer holds the `contents_id` that this load gave the workspace (P-0143) |
| POST | `/api/workspace/data/path` | Load data from local path. Locked like the upload, with the same answer |
| GET | `/api/workspace/data/preview` | First N rows of loaded data |
| GET | `/api/workspace/data/columns` | Column info with target suggestion |
| GET | `/api/workspace/data/column-stats/{col}` | Per-column statistics |
| GET | `/api/workspace/data/split-preview` | CV split preview |
| GET | `/api/workspace/data/describe` | Basic data statistics |

### Workspace — Fit / Tune

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/workspace/fit` | Start a fit job → `{ "job_id": "..." }`. Optional body `{ "config": {...} }` overrides workspace config atomically (P-0086). `422` when its estimated memory is over the budget, or cannot be estimated (P-0118) |
| POST | `/api/workspace/tune` | Start a tune job → `{ "job_id": "..." }`. Same optional body semantics as `/fit`. A trial over the training memory budget is stopped before it trains; the job reports the count as one warning (P-0118). `422` with the path `tuning.optuna.space` when no row is left to search; a config without any row or Fixed mark, as with a backend that has no catalog, still starts (P-0123). `422` with the path `tuning.re_tune.<setting>` for an unusable Re-tune setting (P-0140) |

### Jobs

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/jobs` | List jobs (query: `status`, `sort`) |
| GET | `/api/jobs/{job_id}` | Job details (meta + result summary). `warnings: string[]` lists the distinct backend warnings the job raised (message text only, at most 50; `[]` when none or for a job written before the field, P-0117 D4) |
| GET | `/api/jobs/{job_id}/config` | Job config snapshot |
| GET | `/api/jobs/{job_id}/metrics` | Metrics table |
| GET | `/api/jobs/{job_id}/split-summary` | Per-fold CV summary |
| GET | `/api/jobs/{job_id}/importance` | Feature importance (query: `kind`) |
| GET | `/api/jobs/{job_id}/importance-kinds` | Available importance types |
| GET | `/api/jobs/{job_id}/learning-curve/metrics` | Eval metrics available for the learning-curve plot |
| GET | `/api/jobs/{job_id}/plot/{plot_type}` | Plotly JSON visualization |
| GET | `/api/jobs/{job_id}/plots` | Available plot types |
| POST | `/api/jobs/{job_id}/export` | Export model artifacts. `exported_path` is absolute, except for a relative name when neither the written path nor the full path of the submitted name is valid UTF-8 |
| GET | `/api/jobs/{job_id}/export-code` | Download standalone code (ZIP) |
| GET | `/api/jobs/{job_id}/log` | Execution log |
| POST | `/api/jobs/{job_id}/cancel` | Cancel running job |
| POST | `/api/jobs/{job_id}/pause` | Ask a running Tune to pause (P-0099, P-0128). While a round runs, it stops at the next trial that ends. During the setup it can stop before its first trial, and a request that is accepted at the very end can still leave the job `completed`. A paused job keeps the active slot. `400 JOB_NOT_PAUSEABLE` for a Fit and for a Re-tune or Resume job, `400 JOB_NOT_RUNNING` when it is not running or is being cancelled |
| POST | `/api/jobs/{job_id}/unpause` | Continue a paused Tune in the same job; it runs the trials that are left. The job's data must be loaded. Refused, for example, with `400 JOB_NOT_PAUSED`, `400 JOB_NOT_PAUSEABLE`, `400 WORKSPACE_NO_DATA`, `400 PICKLE_INCOMPATIBLE` or `409 DATA_MISMATCH`; the job then stays as it is |
| POST | `/api/jobs/{job_id}/retune` | Re-tune from a completed tune job (H-0062) |
| POST | `/api/jobs/{job_id}/resume` | Resume a failed tune job: a child job copies its study and runs only the trials that are left. The body is `{}`; naming `n_trials` answers 422 (H-0062, P-0136) |
| GET | `/api/jobs/{job_id}/lineage` | Parent / child tree for re-tune chains (H-0062) |
| DELETE | `/api/jobs/{job_id}` | Delete job (query: `cascade=true` to stop and remove descendants). It waits up to 12 seconds for whatever still writes to these jobs, and removes nothing when that has not ended (`409 JOB_STOPPING`, P-0137) |

### Inference

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/inference/upload` | Upload prediction data |
| POST | `/api/inference/run` | Run inference (`job_id`, `data`, `return_shap`) |
| GET | `/api/inference/history` | Inference history (query: `job_id`) |
| GET | `/api/inference/{inf_id}` | Inference summary |
| GET | `/api/inference/{inf_id}/predictions` | Prediction table (query: `rows`, `offset`) |
| GET | `/api/inference/{inf_id}/metrics` | Evaluation metrics (requires ground truth) |
| GET | `/api/inference/{inf_id}/plot/{plot_type}` | Evaluation plots |
| GET | `/api/inference/{inf_id}/download` | Download predictions as CSV |
| GET | `/api/inference/{inf_id}/comparison/{other_inf_id}` | Distribution comparison |

### Files

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/files` | Directory listing (query: `path`) — CSV/Parquet/TSV only, without hidden entries and links that lead to one or outside the root |

### Operations (health / metrics)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/health` | Liveness probe (always 200 while the server runs) |
| GET | `/api/health/ready` | Readiness probe — returns ok only when the backend is loaded and the jobs directory is reachable (P-0084) |
| GET | `/api/metrics` | Prometheus exposition for the per-app `MetricsRegistry` (A-9): request counters, ML job durations, progress drops, terminal-replay rate (P-0093), … |
| GET | `/api/diagnostic/export` | Snapshot of one job for a support request (query: `job_id`): status, config, data reference, error and versions. It holds the path of the data and the column names; check it before you share it |

### WebSocket

| Path | Direction | Description |
|------|-----------|-------------|
| `/ws/jobs/{job_id}/progress` | Server → Client | Real-time training progress |

**Message types:** `progress`, `completed`, `error`, `paused`, `warning`, `ping` (30s keepalive). Terminal messages (`completed` / `error`) are cached per jobId for ~5 minutes (P-0093) so a late subscriber still receives them.

`warning` (`{type, job_id, message}`, P-0117 D4) is non-terminal and not cached: it is sent once for each distinct warning the job stores, for example lizyml's H-0140 memory estimate before a Fit or the first qualifying Tune trial. A late subscriber reads the stored set from `GET /api/jobs/{job_id}` `warnings`.

## Error codes

| Code | Meaning | HTTP Status |
|------|---------|-------------|
| `WORKSPACE_NO_CONFIG` | Config not set | 400 |
| `WORKSPACE_NO_DATA` | Data not loaded | 400 |
| `WORKSPACE_LOCKED` | Config write while a job is pending, running or paused, or a data load while it is pending or running (P-0089 / #279, P-0129) | 409 |
| `WORKSPACE_RESET` | The workspace was reset during the request; nothing was saved (P-0129). On the six routes that accept the header `X-Workspace-Contents`, a request with it gets `WORKSPACE_REPLACED` instead (P-0143) | 409 |
| `WORKSPACE_REPLACED` | The header `X-Workspace-Contents` names contents that the workspace no longer holds. No job was started. A config route saved nothing; `POST /fit` and `POST /tune` may have saved the config of their body before the replacement (P-0143) | 409 |
| `WORKSPACE_NOT_EMPTY` | `POST /config/from-job` without `replace`: the workspace has data or a config. Nothing was changed (P-0142) | 409 |
| `WORKSPACE_CHANGED` | `POST /config/from-job`: the data, the config or the Tune settings changed during the request. Nothing was replaced (P-0142) | 409 |
| `JOB_NOT_REFITTABLE` | `POST /config/from-job`: the job is neither `completed` nor `failed` (P-0142) | 400 |
| `JOB_DATA_UNAVAILABLE` | `POST /config/from-job`: the job's data is not loaded and its file cannot be read. The message names the file; load that data in the workspace, then try again (P-0142) | 409 |
| `JOB_RESULT_UNAVAILABLE` | `POST /config/from-job`: the job is a completed Tune whose best values cannot be read (P-0142) | 409 |
| `JOB_NOT_FOUND` | Job does not exist | 404 |
| `JOB_NOT_COMPLETED` | Job still running or failed | 400 |
| `JOB_RUNNING` | `DELETE` of a job that is running, also with `cascade=true`; cancel it first | 400 |
| `JOB_NOT_RUNNING` | Cancel of a job that has already ended (a `pending` or `paused` one can be cancelled), or pause of a job that is not running or is being cancelled | 400 |
| `JOB_NOT_PAUSEABLE` | Pause or unpause of a Fit, or of a Re-tune or Resume job (P-0099, P-0128) | 400 |
| `JOB_NOT_PAUSED` | Unpause of a job that is not paused (P-0099) | 400 |
| `JOB_NOT_FAILED` | Resume of a job whose status is not `failed` (H-0062). A failed Fit answers `INVALID_PARAM` | 400 |
| `INFERENCE_NOT_FOUND` | Inference does not exist, or it lacks what the request asks for, such as metrics of data without ground truth | 404 |
| `PLOT_NOT_AVAILABLE` | The job or the inference has no plot of this type | 404 |
| `JOB_STOPPING` | `DELETE`: a training or a request that writes to one of the jobs did not end within 12 seconds. Nothing was deleted, and descendants that were asked to stop stay stopped. Delete again in a moment (P-0137) | 409 |
| `JOB_BEING_DELETED` | `/retune`, `/resume`, `/unpause`, or an inference that is about to be saved, on a job that is being deleted and whose record is still there. Once the record is removed, the answer is `JOB_NOT_FOUND` (P-0137) | 409 |
| `CANCEL_NOT_PERSISTED` | The cancel request could not be written, so it was not accepted. `DELETE` with `cascade=true` answers it too, when it cannot stop a running descendant; nothing was deleted (P-0119, P-0137) | 500 |
| `PAUSE_NOT_PERSISTED` | The pause request could not be written, so it was not accepted (P-0119) | 500 |
| `JOB_CONFLICT` | Another job already holds the active slot; or, on `/fit` and `/tune`, the config, the Tune settings or the data changed while the job was starting (P-0129) | 409 |
| `DATA_MISMATCH` | The loaded data is not the data the job recorded (P-0125). `POST /unpause`, `/retune` and `/resume` answer it after their other checks and change nothing: a paused job stays paused, and no child is created. The message names the original file, its rows and its columns; load that data again. A job whose worker finds other data just before training fails with this code in its error, and in the WebSocket `error.code` | 409 |
| `JOB_CANCELLED` | Job was cancelled (terminal status; reported via WS error envelope) | — |
| `PARENT_LOCKED` | A re-tune / resume child is already running for this parent (H-0062) | 409 |
| `PARENT_HAS_ACTIVE_CHILDREN` | `DELETE` without `cascade=true` on a job with an active descendant (H-0062, P-0137) | 409 |
| `PICKLE_PREFLIGHT_FAILED` | Not an HTTP answer: the launch answers `200` with the job's id. The job's worker checks before the trials that it can write the checkpoint. When it cannot, the job ends `failed` with the reason in its `error` (H-0062) | — |
| `PICKLE_INCOMPATIBLE` | Re-tune rejected because the pickle schema or the library's major.minor version differs (H-0062); unpause rejected before the relaunch because the stored study cannot be continued, e.g. one lizyml 0.15 wrote (`details.kind` `study_not_resumable`, P-0116 D4). `/resume` reads no pickle: before a child exists it is rejected when `model_meta.json` cannot be read (`corrupt_meta`), names another lizyml major.minor or no readable one (`lizyml_version_mismatch`), or the study cannot be continued (`study_not_resumable`), which includes a study without a recorded round and one whose last round ended with every trial failed (P-0136) | 400 |
| `CHECKPOINT_MISSING` | Re-tune: the job has no `model.pkl`. Resume: the job keeps no study of its own, as a Re-tune child does not, or it finished no trial (P-0136) | 400 |
| `REFIT_REQUIRED` | The stored model was written by an older backend version and lacks what the operation needs; fit again (P-0116 D4). `details.kind` is `shap_per_fold_state_missing` (SHAP importance and plots) or `export_param_names` (export-code of a Tuned job; `details.names` lists the names) | 400 |
| `VALIDATION_ERROR` | Config validation failed | 422 |
| `INVALID_PATCH` | A `PATCH /api/workspace/config` operation is not valid | 422 |
| `CONFIG_IMPORT_ERROR` | The uploaded config is not readable YAML or JSON, or its top level is not a mapping | 400 |
| `INVALID_PARAM` | A value in the request is out of range or cannot be used for this job | 400 |
| `FILE_INVALID` | File read error | 400 |
| `PATH_NOT_FOUND` | Path does not exist, or it leads outside `LIZYSTUDIO_FILES_ROOT` or to a hidden file or folder. For an export, also the files that it would write (P-0138) | 400 |
| `HOST_NOT_ALLOWED` | Any path: the `Host` header is missing, malformed or not an allowed name. Allowed are `localhost`, IP addresses, the hosts of the two origin lists and `LIZYSTUDIO_ALLOWED_HOSTS` (P-0138) | 403 |
| `ORIGIN_NOT_ALLOWED` | Any path, for methods other than `GET`, `HEAD` and `OPTIONS`: the `Origin` header names another origin that `LIZYSTUDIO_CORS_ALLOWED_ORIGINS` does not list. A request without `Origin` passes (P-0138) | 403 |
| `BACKEND_ERROR` | ML backend library error | 500 |
| `BACKEND_INPUT_REJECTED` | The backend refused the user's data, e.g. a column name an export-code project cannot hold or a category value or feature name a saved model cannot hold (P-0117 D2, #829), or, on a job, a seed outside 0 to 4294967295 (P-0135). `details`: `backend_code` (lizyml's code), `reason`, `recovery_hint`, `context` (an allowlisted subset). Also the WebSocket `error.code` of a Fit or Tune job that fails this way | 400 |
| `TRAINING_MEMORY_REFUSED` | A training was stopped before it started: its estimated memory is over the budget, it cannot be estimated, or a Tune can reach a GPU, where the budget cannot be checked (P-0118). Only on a job: its `error` and the WebSocket `error.code`. `POST /fit` answers `422 VALIDATION_ERROR` instead. A Tune whose every trial was stopped fails with `TUNING_FAILED` | — |
| `MODEL_ARTIFACT_INVALID` | The backend cannot read a stored model, in a shape lizyml names: an unknown `category_identity_version`, a corrupted `identity_columns`, a pickle whose checksum differs from the recorded one, a `format_version` it does not read (P-0117 D2), or an `analysis_context.pkl` that cannot be unpickled (`reason` `unreadable_analysis_context`, P-0121). Any other load failure (an I/O failure, a missing or unparsable file) keeps its earlier answer: 500 `BACKEND_ERROR` on the routes that go through `backend_error_from`, and 500 `EXPORT_ERROR` on `POST /api/jobs/{job_id}/export` (model or report). `details` as for `BACKEND_INPUT_REJECTED`; the message is fixed text and holds no local path | 409 |
| `EXPORT_ERROR` | An unclassified exception that reaches the generic catch of the export handler of `POST /api/jobs/{job_id}/export` (model or report) (P-0121); a refused output path answers `PATH_NOT_FOUND` instead. The message is fixed text, `Export failed (<ExceptionType>)`, and never carries the exception's own text; `details` is `{}`. The exception and its traceback are logged on the server. Classified refusals keep their own codes | 500 |
| `INTERNAL_ERROR` | Unexpected server error | 500 |

## TypeScript type generation

Frontend types are auto-generated from the OpenAPI schema:

```bash
cd frontend
pnpm generate:api    # generates types from http://localhost:8501/openapi.json
```

Never hand-write API types — always regenerate from the backend.

---

_Last reconciled: 2026-12-30 for 0.14.0. `tests/contract/test_api_reference_routes.py` fails when a route is missing from the endpoint tables above, or when a row names a route that does not exist._
