# Jobs written by lizyml 0.24 (#876)

Real job directories LizyStudio 0.12.0 (`develop` `5b50db6`) on lizyml 0.24.0
wrote through its HTTP routes, before the move to lizyml 0.27.
`tests/integration/test_p0135_legacy_024_jobs.py` copies them into a temporary
jobs directory and checks what the installed lizyml can and cannot do with
them. `tests/fixtures/lizyml021/` is the same for lizyml 0.21.

## Jobs

| Directory | Kind | What lizyml 0.27 does with it |
|---|---|---|
| `jobs/job_6ee7c5f4/` | completed Fit | metrics, plots, inference with SHAP, export-code and model export all work |
| `jobs/job_01d4ab97/` | completed Tune (3 trials) | the same as the Fit; retune is refused with 400 `PICKLE_INCOMPATIBLE`, and the job row stays |
| `jobs/job_01ea3ab2/` | Tune of 30 trials, paused inside its round after 2 | unpause is refused with 400 `PICKLE_INCOMPATIBLE` before the job starts, and the job stays paused |

The job ids are part of the fixture: the Optuna study name is derived from
the job id (`studio-tune-<job_id>`).

## Capture metadata

- **Captured**: 2026-12-25
- **lizyml**: 0.24.0, **LightGBM**: 4.6.0, **Optuna**: 4.7.0
- **Data**: titanic, 418 rows, a copy of
  `tests/fixtures/lizyml/binary_no_cal/data.csv`, which the tests use
- **Configs**: those of the matching jobs under `tests/fixtures/lizyml021/`

Nothing was scrubbed: the jobs were captured under `/tmp/lizystudio-024/`.
`meta.json` still holds the capture-time `model_path` and `data_ref.path`, and
`model.pkl` of both Tune jobs the capture-time path of `optuna.db`. The tests
rewrite `model_path` to the copy and never write into this directory.

## Re-capture

Do not re-capture: these jobs stand for artifacts lizyml 0.24 wrote. Delete the
directory with the test once LizyStudio stops promising to open such jobs.
