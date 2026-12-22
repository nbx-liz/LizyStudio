# Jobs written by lizyml 0.21 (#829)

Real job directories LizyStudio 0.10.0 on lizyml 0.21.1 wrote through its HTTP
routes, before the move to lizyml 0.24.
`tests/integration/test_p0117_legacy_021_jobs.py` copies them into a temporary
jobs directory and checks what the installed lizyml can and cannot do with
them. `tests/fixtures/lizyml020/` is the same for lizyml 0.20.

## Jobs

| Directory | Kind | What lizyml 0.24 does with it |
|---|---|---|
| `jobs/job_dbf2caf8/` | completed Fit | metrics, plots, inference with SHAP, export-code and model export all work |
| `jobs/job_b957fd80/` | completed Tune (3 trials) | the same as the Fit; retune is refused with 400 `PICKLE_INCOMPATIBLE`, and the job row stays |
| `jobs/job_a598af37/` | paused Tune (30 trials) | unpause is refused with 400 `PICKLE_INCOMPATIBLE` before the job starts, and the job stays paused |

The job ids are part of the fixture: the Optuna study name is derived from
the job id (`studio-tune-<job_id>`).

## Capture metadata

- **Captured**: 2026-12-22
- **lizyml**: 0.21.1, **LightGBM**: 4.6.0, **Optuna**: 4.7.0
- **Data**: titanic, 418 rows, a copy of
  `tests/fixtures/lizyml/binary_no_cal/data.csv`, which the tests use

## What was scrubbed

- `jobs/job_a598af37/execution.log`: each line's local virtualenv prefix is
  replaced with `<venv>/lib/python3.12`, from `/site-packages/` on.

Nothing else was changed. `meta.json` still holds the capture-time
`model_path` and `data_ref.path`, and `model.pkl` of both Tune jobs the
capture-time path of `optuna.db`, all under `/tmp/lizystudio-021/`. The tests
rewrite `model_path` to the copy and never write into this directory.

## Re-capture

Do not re-capture: these jobs stand for artifacts lizyml 0.21 wrote. Delete the
directory with the test once LizyStudio stops promising to open such jobs.
