# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **An endpoint that puts a job's data and settings into the workspace (P-0142, #628).** `POST /api/workspace/config/from-job` takes the id of a completed or failed job. It uses the loaded data when it is the job's, and reads the job's file otherwise; the answer says which, and whether the file has changed since. A completed Tune brings its best values. The Tune settings of the workspace stay, and a request that is refused changes nothing. The `Re-fit` button uses it.
- **Requests can say which workspace contents they are for (P-0143, #924).** `GET /api/workspace/status` returns `contents_id`, a name that changes when data is loaded, a job is loaded for `Re-fit` or the workspace is reset. A config write, a Fit or a Tune that sends it in the header `X-Workspace-Contents` is refused with `409 WORKSPACE_REPLACED` once the workspace holds something else, so settings made for one dataset are not combined with another. Requests without the header work as before. The status also returns `refit_running` and the path of the loaded data. The page names its contents in every such request.

### Fixed

- **`Re-fit` on the Jobs page loads the job into the Workspace (P-0142, #628).** Before, it only opened the Workspace and nothing of the job arrived there. Now the job's data and settings are loaded together, for a completed Tune with its best values. When the Workspace holds data or settings, a dialog asks before they are replaced; Undo cannot bring them back. The settings of the Tune tab stay. A warning tells when the data file has changed since the job ran. When the file is gone, nothing changes and the message names it. A Workspace that is opened before the `Re-fit` has ended waits for it, also after a reload of the browser once the server has received the request.
- **A Workspace that shows replaced data no longer saves or starts anything (P-0143, #924).** When another tab or an API client loads data, or a `Re-fit` ends after the page was opened, the page used to combine its old settings with the new data without a word. Now the first save, `Fit` or `Tune` is refused, and the page says that the Workspace has changed and shows the current data and settings; the refused edit is not kept. Returning to the window switches the page as well. While the page loads data of its own, its settings, `Fit` and `Tune` wait until the new data is shown, and Undo starts anew.
- **An automatic correction no longer changes the Tune settings (P-0142, #628).** When the page corrects a setting by itself, for example a metric that does not fit the task, the save leaves the stored Tune settings alone. Before, it sent them along, and a metric list that had been set to `null` through the API became unset.

## [0.14.0] - 2026-12-30

A release about the Tune settings and the local server: a config file carries the Tune settings (P-0139), a search-space row that is not in the saved settings follows the defaults (P-0123), a Tune without a stored metric setting optimizes the metric that its tab shows (P-0141), a Tune with nothing to search or with an unusable Re-tune setting is refused before a job is made (P-0123, P-0140), and a web page from an origin that you did not allow can no longer drive the server (P-0138). The storage format does not change: `STUDIO_FORMAT_VERSION` stays at 2.

### Upgrade notes

- **Opening LizyStudio under a name of your own needs a setting (P-0138, #620).** `localhost` and IP addresses work as before, on any port. For another name, such as `http://mybox:8501`, or a service name that a proxy or a monitoring tool uses, set `LIZYSTUDIO_ALLOWED_HOSTS=mybox`. The value is a comma-separated list of names without scheme or port; an entry in another form, such as `mybox:8501` or `*`, stops the server at its start. Without the setting every HTTP request under that name answers `403 HOST_NOT_ALLOWED`, and the connection for live progress is refused. The hosts in `LIZYSTUDIO_CORS_ALLOWED_ORIGINS` and `LIZYSTUDIO_WS_ALLOWED_ORIGINS` are allowed already.
- **A deployment behind a proxy that ends TLS has to list its public origin (P-0138).** The README has always asked for it. List it in `LIZYSTUDIO_CORS_ALLOWED_ORIGINS` for the requests of the page and in `LIZYSTUDIO_WS_ALLOWED_ORIGINS` for live progress; neither list covers the other. Without the first, writes from the page now answer `403 ORIGIN_NOT_ALLOWED`, and without the second the progress connection is refused. They can be left out only when the server sees the same scheme, host and port as the browser: the proxy has to pass the public `Host`, with its port if it has one, and `X-Forwarded-Proto` on, and the server has to trust that proxy. A proxy that sends another `Host`, such as `backend:8501`, always needs both lists. The server has to know that name as well, by the rules of the note above.
- **A `*`, or a value that is not an origin, in one of those two origin lists stops the server at its start (P-0138).** The message names the variable.
- **Hidden files and folders can no longer be read by path or exported to (P-0138).** What counts is the place that a path leads to after its links are followed. A visible link whose target lies in a hidden folder, as git-annex makes them, is refused; a link with a hidden name that leads to a visible file inside the root still works, but is not listed. To work in a hidden folder, make it the root: `LIZYSTUDIO_FILES_ROOT=~/.data`.
- **Importing a config file now also sets the Tune settings (P-0139, #799).** A file without any restores the defaults of the Tune. Files that v0.13.0 or older exported usually lack what you had changed on the Tune tab, except Re-tune, so importing one resets those settings; export again with this version to keep them.
- **Tune settings that the backend accepts but LizyStudio cannot use are ignored, with a warning (P-0139).** This includes `tuning.model_params` and `tuning.training`, which reached the next Tune in some cases before. Write them as `model.params` and `training`, which apply to a Fit as well. A setting that the backend refuses is still an error, and nothing is saved. `PATCH /api/workspace/config` ignores such settings as well, but its answer has no field for the warning.
- **An API client that sets `direction` keeps it (P-0139).** A `direction` set through `PUT /api/workspace/config/tuning-overrides` no longer disappears when a config that carries it is saved again. A config whose `tuning` block leaves it out still removes it, because the block replaces the Tune settings. When it disagrees with the metric that the Tune optimizes, the Tune fails, as a Tune started without a body already did.
- **A Tune that would search nothing is refused (P-0123, #788).** `POST /api/workspace/tune` answers `422` with the path `tuning.optuna.space` when every search-space row is Fixed, or when the rows that are left do not apply to the config, such as `num_leaves_ratio` with `auto_num_leaves` off. Before, the backend searched ranges of its own instead. A Fixed row is refused with `422` as well when another row searches the same lizyml parameter under its other name, such as `early_stopping.rounds` and `early_stopping_rounds`; keep one of the two names. Saving such a config still works.
- **Search-space rows saved by an older version stay as they are (P-0123).** One edit used to store the whole table, so a config or a preset from before can hold rows that you never touched. They keep their values and the `Modified` badge, and do not follow later defaults.
- **A config or a preset with a Fixed row of this kind does not run in v0.13.0 or older (P-0123).** Those versions save it but refuse the Tune with `422`; remove the rows with `type: fixed` from the file first.
- **A regression or multiclass Tune without a stored metric setting now optimizes the metric that the Tune tab shows (P-0141, #896).** That is `rmse` for regression and `auc` for multiclass. An empty metric list is a stored setting: the tab shows the same defaults for it, but the Tune still uses the Fit metrics. Before, the job took the first metric of the Fit, so after a change of the Fit metrics the best trial can now be another one. To keep the old target, choose the metric on the Tune tab.
- **Such a Tune fails when a stored `direction` disagrees with that metric (P-0141).** This concerns `maximize` for regression and `minimize` for multiclass, which only the API or an imported file can set. Remove `tuning.optuna.params.direction`, or choose a Tune metric with that direction.
- **For multiclass without a Tune metric, a config that brings a new `direction: maximize` no longer stores it, and `minimize` is stored (P-0141).** A new direction that equals the default is dropped, and the default is now `maximize`. This applies to `PUT` and `PATCH /api/workspace/config`, an imported file, and the body of a Fit or a Tune. A direction that is stored already stays when the same value is sent again, and `PUT /api/workspace/config/tuning-overrides` still stores what it gets. The same holds for an empty metric list, which still makes the Tune use the Fit metrics: with `minimize` and a first Fit metric such as `accuracy`, the Tune now fails.
- **A Tune with an unusable Re-tune setting is refused (P-0140, #804).** `POST /api/workspace/tune` answers `422` with a path such as `tuning.re_tune.boundary_threshold` and creates no job. Before, it returned a job id, and that job failed. Saving such a value still works.
- **A backend of your own needs the new method `validate_re_tune` if it does not inherit from `BackendCore` (P-0140).** The inherited one refuses nothing.

### Security

- A web page that you open can no longer drive the local server (P-0138, #620). One check at the entry refuses a request whose `Host` is not a known name, which stops DNS rebinding, and a write or a WebSocket connection whose `Origin` is another site that you did not list in `LIZYSTUDIO_CORS_ALLOWED_ORIGINS` or `LIZYSTUDIO_WS_ALLOWED_ORIGINS`. A page from an origin in the first list can still write. Before, such a page could load and read local files, and could reset the workspace.

### Changed

- The progress WebSocket accepts a page of the server's own origin on every port, so live progress also works with `--port` (P-0138). Before, without `LIZYSTUDIO_WS_ALLOWED_ORIGINS`, only the ports 8501 and 5173 worked.
- `POST /api/jobs/{id}/export` answers with an absolute `exported_path`, except for a relative name when neither the written path nor the full path of the submitted name is valid UTF-8 (P-0138).

### Fixed

- The Tune tab shows why a Tune was refused until the config changes or you try the next Fit or Tune, not only in a passing toast (P-0140, #804). This also covers the refusals of the search space.
- The Re-tune section says so when the stored number of rounds cannot be used, and states that the boundary threshold has to be greater than 0 and less than 0.5 (P-0140).
- A Tune whose number of rounds, trials per round or boundary threshold for Re-tune is NaN, infinite or a very large integer from a YAML file is refused with `422` as well when that value reaches the check, as in `POST /api/workspace/tune` without a body; before, it answered `409` or `500` or started a job that failed (P-0140). The page reads NaN, infinity and an integer too large for a double as `null` and sends that: a `null` number of rounds is refused, and a `null` for the other two means that they are not set, so the Tune runs. A NaN as `expand_boundary` still answers `409`.
- The metric that the Tune tab shows and the one that the job optimizes are the same when no metric setting is stored (P-0141, #896). An empty metric list is not covered. `GET /api/workspace/config/tuning-snapshot` now reports these defaults for regression and multiclass, where it had an empty list and no direction.
- A search-space row that is searched by default can be set to Fixed (P-0123, #788). Before, it came back as a range and the Tune searched it. It is stored as `{"type": "fixed"}`, which also works through the API and in a config file.
- Editing one search-space row stores that row only (P-0123). The other rows keep following the defaults and get no `Modified` badge, which now appears right after the edit. Leaving a number field without a change stores nothing.
- Exporting a config writes the Tune settings, and importing it applies them (P-0139, #799). Before, the file lacked the number of trials, the timeout, the metrics and the search space that you had set, and imported values were shown but not used by the Tune. The file keeps the order of the settings, because the first metric decides the direction of the Tune.
- `PATCH /api/workspace/config` changes Tune settings, and a malformed `op` or `path` answers 422 instead of 500 (P-0139).
- One Tune setting of the wrong type no longer erases all the others without a word (P-0139). The custom fields for the number of trials and the timeout accept whole numbers only.
- `POST /api/workspace/config/validate` without a body checks the Tune settings that are in use (P-0139).
- An export to a folder outside the allowed root answers `400 PATH_NOT_FOUND` instead of a 500, and the page shows the reason of a failed export (P-0138). Links are followed before the check, so an export cannot reach a place outside the root or a hidden one; another visible place inside the root is allowed. A model export also checks every link that is directly in an existing target folder, and is refused when one of them leads to such a place, even if it would not write to it.
- Inference by path opens the file that was checked, also when the submitted path is a link that changes in between (P-0138).

## [0.13.0] - 2026-12-26

A job-lifecycle release: a Resume of a failed Tune finishes the trials that are left (P-0136), a delete waits for the trainings that it stops (P-0137), and lizyml 0.27 lets a paused Tune go on with new random draws (P-0135). The storage format does not change: `STUDIO_FORMAT_VERSION` stays at 2.

### Upgrade notes

- **Finish a paused Tune before the upgrade (P-0135, #876).** lizyml moves from 0.24 to 0.27, and a Tune is continued only by the lizyml minor that wrote it. A Tune that was paused after at least one finished trial, and Re-tune and Resume of a Tune from an earlier version, are refused; start a new Tune instead. The answer is `400 PICKLE_INCOMPATIBLE`, or `400 CHECKPOINT_MISSING` when the job has no checkpoint or no study of its own: no trial finished, or, for Resume, the job is itself a Re-tune or Resume. As before, Re-tune does not check the version of a checkpoint that has no record of it (no `model_meta.json`), and starts. A Tune paused before its first trial can still be resumed. Completed jobs keep their metrics, plots, inference and exports.
- **A client that resumes jobs must not send `n_trials` (P-0136).** `POST /api/jobs/{id}/resume` answers 422 to a request that names it.
- **A client that deletes jobs gets new refusals (P-0137).** `DELETE /api/jobs/{id}` first waits up to 12 seconds for trainings and saves to end, so the whole request can take longer. When they have not ended, it answers `409 JOB_STOPPING` and deletes nothing; repeat it then. Without `cascade=true` it now refuses a job with an active grandchild too (`409 PARENT_HAS_ACTIVE_CHILDREN`). Re-tune, Resume and Unpause of a job that is being deleted, and saving an inference on it, answer `409 JOB_BEING_DELETED` while its record is still there, and `404 JOB_NOT_FOUND` as soon as the record is removed.
- **A Fit with a seed out of range can be refused at once (P-0135).** While the memory budget is on, which is the default, `POST /api/workspace/fit` answers `422 VALIDATION_ERROR` and creates no job. It used to return a job that then failed. Without the budget, and for a Tune, the job still starts and fails, now with a message that names the range.

### Changed

- lizyml is now `>=0.27.0,<0.28.0` (P-0135, #876).
- `POST /api/jobs/{id}/resume` takes no `n_trials`: a request that names it answers 422, and the dialog has no number field (P-0136, #733). A Resume runs the trials the Tune has left. To add trials, use Re-tune on the completed job.
- `BackendAdapter` has two more methods, `verify_study_resumable` and `copy_study_for_resume` (P-0136, #733).
- `DELETE /api/jobs/{id}` waits up to 12 seconds for a training, or for a request that is saving, to end before it removes anything (P-0137, #626). When that has not ended, it answers `409 JOB_STOPPING` and deletes nothing; descendants that were asked to stop stay stopped, and the delete can be repeated.
  - Without `cascade=true` it now also refuses a job with an active grandchild (`409 PARENT_HAS_ACTIVE_CHILDREN`), not only one with an active child.
  - While a job is being deleted and its record is still there, Re-tune, Resume and Unpause of it, and saving an inference on it, answer `409 JOB_BEING_DELETED`. The record is removed first; from then on they answer `404 JOB_NOT_FOUND`.

### Fixed

- A Tune that is paused early and resumed goes on with new random draws (P-0135, #876). lizyml started its random phase again after a pause, so the first trials after it repeated earlier ones. In a measured Tune of 8 trials paused after 4, 4 different settings were tried before, and 8 now. A search space with few settings can still repeat one.
- Resume of a failed Tune finishes the trials that are left (P-0136, #733). It used to fail for a Tune that stopped in its first round, or in a later round whose budget differs from the number the page sent, and it added trials to a Tune that had finished them and failed in its final training. The new job now continues a copy of the stopped study, by the same rules as an unpause, and when every trial has run it only repeats the final training. It keeps that copy, so it can be resumed itself, and it can be re-tuned after the original job is deleted.
  - A Tune that cannot be continued is refused with the reason before a job is created: one that finished no trial, one whose last round ended with every trial failed, one written by another lizyml minor, and a Re-tune child, which keeps no study of its own.
- A training that is still running no longer brings a deleted job back (P-0137, #626). When a job was deleted together with a Re-tune or Resume that was still running, that training went on for a moment and created its folder again, with a log and sometimes results in it, and a running job further down the chain was not asked to stop at all. The delete now stops them and waits for them.
  - Not covered: a job whose record the file system refuses to remove stays in the list. When a job in the middle of a chain of Re-tunes was deleted before, or its record cannot be read, a Re-tune further down can still write to the first job while that one is deleted.
  - An inference whose job is gone when its result is to be saved answers `404 JOB_NOT_FOUND`. It used to create the job's folder again to save the result. When the model file is already gone as the inference loads the model, the answer is still `500 BACKEND_ERROR`.
  - One job with an unreadable `meta.json` no longer makes the delete of every other job fail.
  - When a delete fails, the page shows the server's reason, and not only "Failed to delete job".
- A seed outside 0 to 4294967295 is refused before any training, with the range in the message (P-0135, #876). It used to end as a failed job whose error did not name the setting. While the memory budget is on, a Fit is refused before a job is created, and the answer names the setting.
- When a Fit or Tune is refused at its start, the Workspace page shows the reason (P-0135, #876). It said only "Config validation failed", for example for a Fit over the memory budget or a search space with an inverted range.
- The fold preview of a `time_series` or `purged_time_series` split shows the train and valid sizes that the training uses (#870). It ignored Train Size Max, Test Size Max and Purge Gap, and for `time_series` the rows left over when the data cannot be divided evenly. A purged fold with no training rows left is not listed, as lizyml skips it. The page loads the preview again after a changed split is saved, not while the save is under way.
  - Not covered: the limits of `group_time_series`, which count groups and not rows, are still not shown. For a `time_series` split that lizyml refuses, because its gap or test size is too large for the data, the preview still shows sizes; it does not check whether the training can start.
- After an upload that could not be read completely and a reset from another client, the Path field of the Workspace no longer keeps the path of the uploaded file, which the server has deleted (#854). A path that you typed in the meantime stays.

## [0.12.0] - 2026-12-25

A workspace-consistency release: while a job holds the workspace, its configuration cannot change, however the page was opened (P-0129); after a preset, Undo, Redo, Import or Apply to Fit the whole page shows the configuration that is stored (P-0131); and a started job trains on the data that its request checked (P-0133). A Tune that is paused while a round runs now stops at the next trial that ends, not after the whole round (P-0128). The storage format does not change: `STUDIO_FORMAT_VERSION` stays at 2, and lizyml stays at `>=0.24.0,<0.25.0`.

### Upgrade notes

- **More workspace writes are refused while a job runs (P-0129, #843).** `POST /api/workspace/config/upload` answers `409 WORKSPACE_LOCKED` while a job is pending, running or paused. `POST /api/workspace/data/path` and `/data/upload` answer it while a job is pending or running. A script that loads the next data during a training has to wait for its end.
- **A refused launch can leave the workspace as it was, and there are two new reasons for a refusal (P-0129).** A `/fit` or `/tune` that is refused because another job holds the slot no longer saves the config in its body; save it with `PUT /api/workspace/config` after that job has ended. A launch also answers `409 JOB_CONFLICT` when the config, the Tune settings or the data changed while it was starting, and a write that a reset overtakes answers `409 WORKSPACE_RESET`. In both cases read the workspace again before you retry.
- **`current_job_id` in `GET /api/workspace/status` can name a job that is still running (P-0127, #617).** It now names a job from its launch, for every kind of job. Before, a Fit, a Tune and a resumed Tune normally appeared there only when they ended, and a Re-tune or Resume job already while it ran. A client that reads the results of that job has to check the job's status first.
- **A Re-tune or Resume job can be neither paused nor resumed any more (P-0128, #848).** `POST /api/jobs/{id}/pause` answers `400 JOB_NOT_PAUSEABLE` for a running one; let it finish or cancel it. One that an earlier version left paused has to be cancelled and started again from its original job. A Tune that was started as a new job is not affected.
- **After a reset, look at the status of a Re-tune or Resume job (P-0133).** When the workspace is reset and data is loaded again while such a job is starting, the request can answer `200` although the job then ends as `failed` or `cancelled` and trains nothing.
- **The jobs directory gets a `.used_ids` folder (P-0130, #819).** Keep it, and include it in backups of the jobs directory. Under Fixed is what it does and what it cannot cover.

### Fixed

- The Workspace returns to a training that is still running (P-0127, #617). After a browser reload, or on the way back from the Jobs page, it used to come back empty or show the previous job's results as if they were the running job's. `GET /api/workspace/status` now names a job in `current_job_id` from its launch, not from its end. `has_result` is as before: a launch leaves it alone, and a job's end or a reset can change it. When a worker thread cannot be started, the id stays on that job.
- A Tune that is paused while a round runs stops at the next trial that ends (P-0128, #719). Until now the rest of the round ran first, so a Tune of one round ran every trial before it was paused. Resume runs the trials that are left. A trial that is running is not cut short, and one more can start right after the request. Outside a round nothing changes: a pause during the setup can stop the Tune before its first trial, and one that is accepted at the very end can still end as `completed`.
  - After an early pause, the first resumed trials can repeat trials that already ran, because lizyml starts its random phase again (nbx-liz/LizyML#482). In a Tune of 20 trials paused after 4, 4 trials were repeated; paused after 13, none.
- The live trial table and chart keep the study's trial numbers after Resume. They started again from 0 (P-0128).
- A config import no longer changes the workspace under a pending, running or paused job, nor does a data load under a pending or running one, and a `/fit` or `/tune` refused with `409 JOB_CONFLICT` because another job holds the slot no longer saves the config in its body (P-0129, #843).
- `/fit` and `/tune` start a job only with the config, the Tune settings and the data they validated. When one of them changes while the job is starting, the answer is `409 JOB_CONFLICT` and no job is created; of two launches at once with different settings, the one that saved its config last can start. Saving the same values again does not refuse a launch (P-0129).
- The Workspace page locks its inputs whenever a job holds the workspace, however the page was opened (P-0129, #843). After a browser reload, on the way back from the Jobs page, or with another job's results open, the inputs used to look editable during a training while nothing was saved. The page unlocks by itself when the job ends, and then shows the configuration the server holds.
- The page sends no configuration while a job runs. A reload during a training sent one save and showed "Config is locked while a job is running"; with a configuration that has no metrics, it sent about 16 saves a second until the training ended (P-0129).
- After a Fit or Tune that was started on a page opened with a link to an older job, the results stay on the new job when it ends. They used to go back to the older one (P-0129).
- A stored BlockedGroupKFold split keeps its cutoffs when the Workspace is opened again, also when they are numbers or not among the listed values. The page replaced them with the default ones (P-0129).
- An edit made just before Re-tune or Resume is saved before the job starts, as with Fit and Tune (P-0129).
- A stored BlockedGroupKFold split shows its own number of splits. The page showed 5 after a reload and saved that with the next edit (P-0129).
- A path typed into the data field but not loaded is no longer saved as the path of the data with the next edit (P-0129).
- `POST /api/workspace/reset` and the start of the server no longer fail when the metadata file of a job cannot be read, names another job, or has a value of a wrong type that makes the reader reject the file: the reset clears the workspace, and the start leaves that job out. Malformed `warnings` do not reject the file; they are still read as an empty list (P-0129).
- A `PATCH /api/workspace/config` no longer undoes another config write that lands at the same time (P-0129).
- A new job or inference no longer gets an id that was used before (P-0130, #819). When a new id happened to repeat, the new job replaced the record of the earlier one without an error, or late writes of a deleted job reached the new one. The jobs directory now has a `.used_ids` folder with one empty file for each id. Deleting a job does not remove its file, so do not remove the folder. A version before this one ignores it.
  - The server records the ids of the existing jobs and inferences when it starts. When that fails, the server log says so, and no new job or inference can be created until a later attempt succeeds; each creation tries again.
  - An id can still repeat in three cases: its job or inference was deleted before the ids were first recorded; an older version runs on the same jobs directory; or the `.used_ids` folder was lost. After the last two, only the ids of the jobs and inferences that are still there are recorded again.
- An inference whose files cannot all be written no longer appears in the history (P-0130).
- Load Preset, Undo, Redo, Import and Apply to Fit now change the whole Workspace page (P-0131, #727). The Data panel kept its own target, task and columns, so the next save and the next Fit put them back: a regression preset loaded on a binary page trained a binary model.
- Loading a preset keeps the excluded columns and column types you set. They were dropped from the saved configuration (P-0131).
- The evaluation metrics of a loaded configuration stay as they are when its task can use them. A change of task used to select all metrics (P-0131).
- When a configuration has no Tune metrics of its own, and the page does not have the suggested ones for its task yet, the metrics of the Tune tab cannot be changed until those have loaded or failed to load. A change made before that saved a list without them (P-0131).
- Cancelling a job while a cascade delete removes it no longer answers `500` and no longer leaves the job's directory behind. The cancel comes before or after the whole removal: it is accepted, or the answer is `404 JOB_NOT_FOUND` or `400 JOB_NOT_RUNNING` (P-0132, #856).
- Opening a job while it is deleted answers `404 JOB_NOT_FOUND`, not `500`, when a file is missing and the job's record is gone. A request that read the record just before can still answer `200` with the job, with or without its result, and one that meets a delete that could not remove the record can still answer `500` (P-0132).
- When some files of a deleted job cannot be removed, the server log now says so and names the job (P-0132).
- Resume of a paused Tune, Re-tune and Resume of a failed Tune no longer fail with `DATA_MISMATCH` when other data is loaded while the job is starting (P-0133, #851). The job trains on the data that the request checked, and the Workspace shows the newer data.
  - A Re-tune or Resume that ends at its start because its data is gone is named in `current_job_id` although it trains nothing. The id is written before the active slot is free again, so it no longer replaces the id of a job that was started after it. It is not written when the workspace was reset after the launcher read the reset generation (the epoch) of the workspace, which it does after the job is created.
- A Re-tune or a Resume of a failed Tune no longer trains when the workspace is reset, and the same data loaded again, after its request checked the data and before its job was created. The job fails with "No data loaded in workspace; cannot re-tune" (P-0133). A reset while the job waits for the previous one to end cancels it, as before; the answer is `409 JOB_CONFLICT` when data was loaded again by then, except for a request that began without data, which now answers `200`.
- A Tune that was paused more than once before its first trial can be resumed. The second Resume answered `400 PICKLE_INCOMPATIBLE`, and the job had to be cancelled and started again (P-0134, #849).
- The preview of a Parquet file shows a missing value as an empty cell also in a category, a nullable number or boolean, a date or a duration column (#855). `GET /api/workspace/data/preview` answered `500` when a previewed row had one, so the Workspace page could not use the file.
- A live-progress connection that has nothing to send ends once a keepalive ping, sent every 30 seconds, finds that its client is gone (#622). It stayed open until the server stopped, and could keep the server from stopping.

### Added

- `GET /api/workspace/status` has `active_job`: the pending, running or paused job that locks the workspace, or `null` (P-0129, #843).

### Changed

- When you change the task yourself, the evaluation metrics also stay if the new task can use every selected one (P-0131).
- During any configuration save, Import and Apply to Fit are off, as Load Preset, Undo and Redo already were. While one of these five saves, the inputs of the Data and Model panels are off too (P-0131).
- While a Tune is paused, the Workspace page locks the configuration, says so, and points to the Jobs page. Data can still be loaded, as a paused Tune needs its data again after a server restart (P-0129).
- A Re-tune or Resume job can no longer be paused (P-0128, #848). `POST /api/jobs/{id}/pause` answers `400 JOB_NOT_PAUSEABLE` and the Pause button is not shown. Resuming such a job dropped its trials and the parent's and ran a new Tune, without an error. One that an earlier version left paused cannot be resumed either: cancel it, and start again from its original job.
- `POST /api/workspace/config/upload` answers `409 WORKSPACE_LOCKED` while a job is pending, running or paused, like the other config writes. `POST /api/workspace/data/path` and `/data/upload` answer it while a job is pending or running, and still work while a Tune is paused. A script that loaded the next data during a training has to wait for its end (P-0129, #843).
- A workspace write that a reset overtakes answers `409 WORKSPACE_RESET` and saves nothing. It used to write into the cleared workspace (P-0129).

### Internal

- The pickle compatibility matrix of the Nightly run fails when a past lizyml version was not verified, and names it. Such a version dropped out, and the run still reported success (#836).
- A passing test run removes the directory it was given with `--basetemp`, if it used it and the retention policy is `failed`, now the default for such a run. Another `-o tmp_path_retention_policy` keeps the directory, and a removal that fails is reported without failing the run (#847).
- The browser test of the stored configuration view counts the config writes from before the page opens, so a write in flight no longer makes its setup time out (#845).

## [0.11.0] - 2026-12-23

A job-safety release: a training whose estimated memory is over a budget is stopped before it starts (P-0118), a job is not continued when the loaded data does not match the fingerprint it recorded (P-0125), and a training process ends with its server (P-0126). lizyml moves to 0.24. The storage format does not change: `STUDIO_FORMAT_VERSION` stays at 2.

### Upgrade notes

- **Training now has a memory budget, 4 GiB by default (P-0118, #729).** A Fit whose estimated memory is over it answers `422` instead of starting. With Auto Num Leaves on, that is a Max Depth of about 13 or more under the default settings. A Fit whose memory cannot be estimated also answers `422`. A Tune stops only the trials that are over the budget or cannot be estimated. The whole Tune fails before its first trial when the memory of its config cannot be estimated, or when its space or config can use a GPU, because the estimate is for CPU training. Set `LIZYSTUDIO_TRAINING_MEMORY_BUDGET_GIB` to another number of GiB (0.1 to 1,000,000), or to `off` for no check. Any other value stops the server from starting.
- **lizyml moves from 0.21 to 0.24 (`lizyml>=0.24.0,<0.25.0`, #829).** `STUDIO_FORMAT_VERSION` stays at 2, and lizyml still writes model format 5. Jobs made under lizyml 0.20 and 0.21 still open, predict and export. As with every lizyml minor, a Tune made under an earlier one cannot be unpaused, re-tuned or resumed: the request is refused with `400 PICKLE_INCOMPATIBLE`, whatever data is loaded, and the job stays as it was. Finish a paused Tune before you upgrade, or start a new one.
- **A Fit or Tune on a feature column whose name a saved model cannot hold now fails (lizyml H-0147, #829).** These names are an empty name, a name with a line break, and a name that puts an `=` at the very start or end of the list of feature names. Under 0.21, a Fit with an empty name saved a model that could not be opened, and the other two completed. Rename the column in the data file and run the job again.
- **Unpause, Re-tune and Resume now need the job's own data (P-0125, #625).** With other data loaded, Re-tune and Resume used to run and mix two datasets, and an Unpause ended the job as `failed`. All three now answer `409 DATA_MISMATCH`, and a paused job stays paused. Load the original file and send the request again; a copy or a new upload of it also works. This does not help against `PICKLE_INCOMPATIBLE` above, which is checked first.

### Added

- **A training whose estimated memory is over the budget is stopped before it starts (P-0118, #729).** LightGBM allocates memory for every configured leaf, so a deep Max Depth could end the process, and the server with it.
  - `POST /fit` answers `422 VALIDATION_ERROR`; for a Fit over the budget, with the estimate, the budget and the setting to lower. The worker checks again just before training, the Fit after a Tune included; such a job fails with `TRAINING_MEMORY_REFUSED`.
  - A Tune stops the trials whose estimate is over the budget or cannot be made, and goes on with the others. Each run that stopped trials adds one warning with their number to the job, in place of one per trial, so a Tune that was paused and unpaused can show two. When a Tune fails because a round completed no trial, and at least one trial of that round was stopped for memory in this run, the `TUNING_FAILED` message says how many. A trial may use a little less than the whole budget (5/6 with 5 folds), so that the final Fit of the same parameters fits too.
  - The estimate leaves out the data itself, isotonic calibration and the process's own memory.

### Changed

- The data fingerprint covers the column names as well as the rows, and starts with `n1:` (P-0125, #625). Saved jobs keep theirs and can still be compared, but for them data that differs only in its column names, or in numbers that have the same bits (`1.0` and `4607182418800017408`), is not noticed.
- An unreadable `analysis_context.pkl` is recognised by the file name and reason lizyml 0.24 reports, not by the wording of its message. The answer is unchanged: 409 `MODEL_ARTIFACT_INVALID` with reason `unreadable_analysis_context` (P-0121, #829).
- A Fit or Tune refused because of such a column name fails with `BACKEND_INPUT_REJECTED` and advice to rename the column (#829).

### Fixed

- Unpause, Re-tune and Resume no longer run when the loaded data does not match the job's fingerprint (P-0125, #625). Under Changed is what the fingerprint of an older job cannot notice.
  - An unpause with other data ended a paused Tune as `failed`, and it could not be unpaused again. It is now refused with `409 DATA_MISMATCH`, and the job stays paused.
  - Every Fit and Tune checks its data once more just before training. A training that runs in its own process reads the file again. When the file was overwritten after it was loaded and the data now read from it does not match, the job fails with `DATA_MISMATCH` instead of training on it. A training inside the server uses the data that was loaded.
  - The three buttons show the server's message, which names the file to load, instead of only the HTTP status.
- A training process no longer outlives its server (P-0126, #621). When the server stopped, was killed or crashed during a job that ran in its own process, the training went on to its end, took CPU and memory from the next job, and wrote a model into the directory of a job already marked `failed`. It now ends with the server. The job's status after a restart is unchanged.
- Cancelling the selected job reports its end once. It ran the end-of-job handling twice, which sent two background notifications while the tab was not focused (#616).

## [0.10.0] - 2026-12-22

A config-consistency release: a successful `PUT /config`, `PATCH /config` or `POST /config/upload` answers with the stored config view (P-0124), and the Tune tab's Re-tune setting reaches the Tune job (P-0122). The storage format does not change: `STUDIO_FORMAT_VERSION` stays at 2, and lizyml stays at `>=0.21.1,<0.22.0`.

### Upgrade notes

- **API clients that read `config` from the answer of `PUT /api/workspace/config`, `PATCH /api/workspace/config` or `POST /api/workspace/config/upload` get the stored view (P-0124, #799).** The status codes and the types are unchanged, but the top-level `tuning` block of the answer can differ from the body you sent. A client that compared the answer with its request, or reused it as an echo, should treat it as the next `GET /api/workspace/config`. Details are under Changed.
- **`tuning.re_tune` is no longer dropped (P-0122, #734).** A Tune whose config was written through `PUT /config` or the body of `POST /tune`, as the web UI does, now runs the rounds `re_tune` asks for, so it can take longer than on 0.9.0. In `PUT /config` and in the config body of `POST /fit` / `/tune`, leaving out the `tuning` key keeps the stored `re_tune`, and `"tuning": null` clears it. An upload replaces the whole config, so a file without `tuning.re_tune` clears it. A value the worker refuses (for example a threshold of 0) fails the job with a message that names the field; #804 tracks refusing it at launch.

### Changed

- **The 2xx answer of the config writes is the stored view (P-0124, #799).** `PUT /api/workspace/config`, `PATCH /api/workspace/config` and `POST /api/workspace/config/upload` now answer `config` with what the next `GET /api/workspace/config` returns, not the request body (PUT), the raw stored config (PATCH) or the file that was read (upload). The difference is in the top-level `tuning` block only: the PUT answer carries the `tuning` the Tune overrides project (no `model_params`, `training`, other optuna params, a metric-derived `direction` or an empty block), and a PUT without a `tuning` key answers the stored overrides' `tuning`. `validation_errors` is still the result for the submitted input. The status codes, the OpenAPI types and the storage format (`STUDIO_FORMAT_VERSION` 2) do not change. In the web UI, when the answer of a `PUT /config` write holds a `config` object, the write caches that object, and the writers that record undo history (form edits, preset load, undo and redo) record it, not the body they sent. Apply to Fit, CV sync and target selection add no history entry, and a config import still re-fetches `GET /config`. Loading a preset without `tuning`, or undoing or redoing to an entry without it, now switches Tune settings, Re-tune included, off.

### Fixed

- Undo, redo and preset load are now disabled from the moment a target is picked until its write has committed or failed. Before, the target-select replace could overwrite a preset or Undo that had already reported success (#783, case 1).
- A refused config import is no longer cleared by an older debounced or in-flight validation, which used to re-enable Fit about 1.8 s later (#783, case 4).
- The Tune tab's Re-tune setting now reaches the Tune job (P-0122, #734). `PUT /config` and the body of `POST /fit` / `/tune` dropped `tuning.re_tune`, so a Tune started from the Tune tab always ran one round and the switch showed OFF after a reload. `GET /config` now shows the stored `re_tune`; a `PUT /config` or a `/fit` / `/tune` config body without a `tuning` key keeps it, and one with a `tuning` key replaces it (removed when it is not an object). Apply to Fit keeps Re-tune on.
- Picking an `anyOf` variant that is told apart by a constant field and has no default no longer falls back to the first variant on the next render (#760, #800). A variant whose value an earlier variant also matches still snaps back; #821 tracks it.
- The progress bars of the job detail, the workspace results and the Re-tune boundary panel have accessible names, and the Failed badge meets the contrast requirement in both themes (#754, #810).

### Internal

- The two frontend helpers that write into the config by path ignore a non-integer array index and treat an empty path the same way (#800). The forms never produce such a path.
- Dependabot minor and patch updates merge by themselves again: the workflow runs on `pull_request`, because GitHub blocks `pull_request_target` by default in public repositories (#822). The `@vitejs/plugin-react` and `@types/node` majors are held (#796).
- The job-lifecycle regression tests wait on explicit gates, fail loudly on leaked child processes and prove the interleavings they name (#797, #814). The tests take the temporary root from the environment (#812).
- Dependency updates of the frontend: the production minor/patch group (#794, #808, #824), the storybook group (#792, #807, #815) and `@types/react` (#805).

## [0.9.0] - 2026-11-27

An API-contract and toolchain release: the workspace endpoints answer RFC 9457 Problem Details (P-0110), Python 3.11 is the new floor (P-0120), and an unreadable saved model is refused with a reason (P-0121). The storage format does not change: `STUDIO_FORMAT_VERSION` stays at 2, and lizyml stays at `>=0.21.1,<0.22.0`. The Tune-tab write path (P-0111, #528) and the `tuning.re_tune` fix (#734) are not part of this release.

### Upgrade notes

- **Python 3.11 or later is required** (P-0120, #775). Python 3.10 reached its end of life in 2026-10. On Python 3.10, pip keeps installing the 0.8.x line, which continues to work there.
  - Under Python 3.10, pandas resolves to 2.x. A past job whose model was saved under pandas 3 could then fail to open.
- **Breaking API change for external clients of `/api/workspace/**` (P-0110, #536).** A config the server refuses is no longer answered `200 OK` with `{"saved": false}`. Update scripts that call these endpoints:
  - `PUT /api/workspace/config` and `POST /api/workspace/config/upload` answer `422` when a `severity: "error"` entry refuses the config. Before, they answered `200` with `saved: false` and did not save it. A client that treated `200` as success silently lost those writes; it now gets an error. curl's `--fail-with-body` and other status-based checks now see the refusal.
  - The `200` body is `{"config", "validation_errors"}`. The `saved` field is gone, and `errors` is renamed `validation_errors`. It holds only `warning` / `info` entries, which do not block the save (P-0100, unchanged).
  - Every LizyStudio error (one with an error code) from `/api/workspace/**` is RFC 9457 Problem Details (`application/problem+json`): read `code` instead of `error.code`, `detail` instead of `error.message`, `details` instead of `error.details`, and `validation_errors` instead of `error.details.errors`. This also covers `409 WORKSPACE_LOCKED`, `400 WORKSPACE_NO_DATA` and the existing `422` of `POST /api/workspace/fit` and `/tune`.
  - `/api/jobs/**`, `/api/inference/**` and `/api/files/**` keep the `{"error": {...}}` envelope. So does every `422` from FastAPI request validation, whether the body cannot be parsed or a query parameter is invalid (for example `rows=0` on `GET /api/workspace/data/preview`): it answers `error.code` `VALIDATION_ERROR` as `application/json`. Only a LizyStudio error raised under `/api/workspace` is Problem Details, so tell the two envelopes apart by the media type of the response (`application/problem+json` or `application/json`), not by the status. A `405` and an unhandled `500` keep the framework's default body on every path. See `docs/api.md`.
  - The storage format does not change (`STUDIO_FORMAT_VERSION` stays 2).

### Changed

- **Workspace endpoints answer RFC 9457 Problem Details (P-0110, #536).** See the upgrade note above. The OpenAPI schema exports the `ProblemDetails` component under `application/problem+json` for the 4xx answers of `PUT /config`, `POST /config/upload`, `POST /fit` and `POST /tune`, and `ConfigUpdateResponse` no longer has `saved`.
- The web UI treats a refused config write as an error everywhere it writes the config. Importing a config that fails validation now shows `Import failed: ...` instead of `Config imported`. A refused target change or form auto-reset now shows `Config not saved: ...` instead of nothing, once per refused write. A refused target change puts the Target, Task and CV controls back to the values they had before the selection (see #783 for a write that lands while the selection is being prepared). A `409` lock refusal (`WORKSPACE_LOCKED`) shows the info toast `Config is locked while a job is running` for target changes, form auto-reset, undo and redo as well. CV sync and Apply to Fit now include the first blocking validation message when the server refuses the write.
- A refused Load Preset no longer shows `Preset "..." loaded`. A refused undo or redo does not move the history cursor, and its toast names the first blocking entry (`Undo failed: ...`).
- The Target selector, Load Preset and Undo / Redo are disabled while a config write is queued or in flight. This does not serialize whole actions: for example, Target selection fetches columns and defaults before it queues its write, and Load Preset can proceed in that time. Import YAML is disabled only while a job runs and calls the upload endpoint directly. These remaining overlaps are tracked in #783.
- The OpenAPI schema types each validation entry as `ValidationEntry` (`path`, `message`, `severity`, `suggested_fix`), and the 422 of the four converted routes lists both media types: `application/problem+json` (`ProblemDetails`) and `application/json` (`LegacyErrorEnvelope`, for a request body that cannot be parsed). A refused undo or redo now shows `Undo failed` / `Redo failed` instead of `Config undone` / `Config redone`.
- The PR backend matrix is now Python 3.11 and 3.12, and the Nightly matrix is 3.11 to 3.14. The required check `backend (3.10)` is replaced by `backend (3.12)`.

### Fixed

- **An unreadable saved model answers 409, and the generic export failure no longer echoes exception text (P-0121, #777).** A classified model-export input refusal keeps its documented D2 behaviour: 400 `BACKEND_INPUT_REJECTED` with lizyml's own message.
  - A model whose `analysis_context.pkl` cannot be unpickled (for example one saved under another pandas major) answers 409 `MODEL_ARTIFACT_INVALID` with `reason` `unreadable_analysis_context` and a "run a new Fit" hint on every route that reads a saved model, instead of 500 `BACKEND_ERROR` (on `POST /api/jobs/{id}/export`, instead of 500 `EXPORT_ERROR`). The other classified artifact refusals (a checksum mismatch, an unsupported format version, an unknown category identity version, malformed identity columns) answer 409 `MODEL_ARTIFACT_INVALID` on every one of these routes, export included. An unclassified load failure (for example an I/O failure or a missing file) keeps its status and code: 500 `BACKEND_ERROR` on the other routes, and 500 `EXPORT_ERROR` on export (see the next item for its message).
  - An unclassified exception that reaches the generic catch of the export handler of `POST /api/jobs/{id}/export` (model or report) answers 500 `EXPORT_ERROR` with the fixed message `Export failed (<ExceptionType>)` and `details: {}`. The exception text, which could hold training data values or local paths, is logged on the server only. The output-path check runs before that catch and is not covered.

### Internal

- Regression tests pin the result-before-status order and the single terminal effects of a job (#711, #767, #780).
- Dependency updates: the prod minor/patch group of the frontend (#778) and the storybook group (#772). The msw major is held in Dependabot until #762 (#779).

## [0.8.1] - 2026-11-20

A job-lifecycle reliability release. Job status, the cancel and pause flags, and the active slot now move through one parent-side transition (P-0119, #613, #697). There is no API shape change, no dependency range change and no storage format change: `STUDIO_FORMAT_VERSION` stays at 2, and lizyml stays at `>=0.21.1,<0.22.0`.

### Upgrade notes

- **Some answers change** when a request races another one, or arrives while a job is still being set up. Clients that only call each endpoint once and wait for the job are not affected. The changed answers are listed under Changed.
- **Stop running jobs before upgrading.** A job that is running or paused during the upgrade is settled by startup recovery when the new server starts.
  - A job whose cancel had been accepted ends `cancelled`.
  - A job that was running ends `failed`.
  - The newest paused job without an accepted cancel stays paused. Any other paused job ends `failed`, as before.

### Fixed

- **Unpause, cancel and reset races (#613).** These could double-start a worker or bring a cancelled job back:
  - Two concurrent `POST /jobs/{id}/unpause` requests start exactly one worker.
  - A cancel of a paused job that races its unpause is no longer lost, and a cancelled job is never written back to `running`.
  - Reset during a launch no longer lets the old launch run.
- **SIGTERM during subprocess setup (#697).** A cancel or reset that stops a subprocess job while it is still setting up now ends it `cancelled` and releases the slot. Before, an unpaused tune could stay `paused`, holding the slot.
- **A launcher thread that fails before or around the core releases the active slot (#612).** For example, a tune whose pickle preflight fails. Later `/fit` and `/tune` no longer get `JOB_CONFLICT` until a reset or restart.
- **The subprocess child no longer writes job status.** It hands its outcome to the server, and the status becomes visible only when the server commits it. The terminal frame and the job metric are each sent once, after that commit.
  - A client that reads `paused` and unpauses at once, or reads `completed` and starts a Re-tune at once, no longer gets 409.
  - A `completed` job's result files exist before its status reads `completed`.
- **Config writes (#614).** Each config write resolves with the PUT that carried it. Before, a burst of same-reason writes could resolve against a different PUT, and an earlier failure could be reported as a later success.
- **Form renderer (#627).** Editing a field inside an array item keeps the array. A discriminated `anyOf` union field shows the variant its value matches, not always the first.
- **CLI (#737).** `lizystudio` keeps `LIZYSTUDIO_JOBS_DIR` and `LIZYSTUDIO_BACKEND` when they are already set. The precedence is: an explicit flag, then an existing variable, then the default.

### Changed

- **A second concurrent `POST /jobs/{id}/unpause`** answers 400 `JOB_NOT_PAUSED` at once.
- **A new job is `running` from the moment it is admitted,** so Cancel works during setup. A cancel of a `pending` job is accepted.
- **`DELETE /jobs/{id}` refuses a job that is being set up** with 400 `JOB_RUNNING`, as it refuses a running job. That includes a job admitted while the delete request is in flight.
- **409 `JOB_CONFLICT` also answers a launch refused at admission.** This applies to `POST /workspace/fit`, `/workspace/tune` and `/jobs/{id}/unpause`. A launch is refused in three cases: the workspace was reset after the request was received, a cancel was accepted before admission (fit and tune only), or the previous worker does not finish in time.
  - A refusal caused by a reset ends the job `cancelled`, for new fit and tune jobs and for unpaused ones.
  - A refusal caused by an accepted cancel ends a new fit or tune job `cancelled`. An unpause of a job cancelled in the meantime answers 400 `JOB_NOT_PAUSED` instead, as above.
  - Any other refusal (the previous worker did not finish in time) ends a new fit or tune job `failed`, and leaves an unpaused job `paused`.
- **`POST /jobs/{id}/pause` after an accepted cancel** answers 400 `JOB_NOT_RUNNING`, even while the job still reads `running`. The cancel wins.
- **A cancel accepted before a job's terminal write wins:** the job ends `cancelled` even if its work had finished. The result files stay on disk.
- **`POST /jobs/{id}/retune` and `/resume`** answer 409 `JOB_CONFLICT` when another job holds the active slot. They also claim the slot in subprocess mode, as `/fit` and `/tune` do.
- **`POST /jobs/{id}/cancel` and `/pause`** answer 500 `CANCEL_NOT_PERSISTED` / `PAUSE_NOT_PERSISTED` when the flag file cannot be written. Before, they answered 200 for a cancel that a restart would lose.
- **Startup recovery settles each stored job on its own.** A job whose write fails is logged and retried at the next start. Recovered terminal statuses are counted once and can be replayed by a client that reconnects.
- **The server logs the worker mode at startup** (`event='server.worker_mode'`).

### Internal

- A non-blocking Nightly job runs the three `@ci-flaky` E2E specs, and the streak monitor tracks it (#617, #766).
- Dependency updates: the prod minor/patch group (#747). TypeScript 7 is held for now (#762, #763). The radix var utilities use the Tailwind v4 paren form (#757).

## [0.8.0] - 2026-11-05

The **lizyml 0.21** follow-up (P-0117, #748). LizyStudio moves from lizyml
0.20.0 to 0.21.1 (`lizyml>=0.21.1,<0.22.0`). `STUDIO_FORMAT_VERSION` stays
at 2: saved configs and jobs keep their shape.

### Upgrade notes

- **Back up your jobs directory before upgrading.** lizyml 0.21 writes models
  in its `format_version` 5, and lizyml 0.20 or older cannot read it. The
  change is one way: a model exported under 0.21 (including a Model export of
  a job made under 0.20) cannot be opened again by LizyStudio 0.7.x or any
  other lizyml 0.20 install.
- **Jobs made under lizyml 0.20 keep working**: they list, open, show metrics,
  plots and split or SHAP importance, predict (with SHAP), export code and
  export the model.
- **Re-tune of a Tune made under lizyml 0.20 is refused** with 400
  `PICKLE_INCOMPATIBLE`: its checkpoint was saved by another lizyml minor.
  The Tune itself stays; start a new Tune to tune again.
- **Unpause of a Tune paused under lizyml 0.20 is refused** with 400
  `PICKLE_INCOMPATIBLE` (`details.kind` `lizyml_version_mismatch`) before the
  job starts (P-0117 D3). The job stays paused and its study is not touched;
  start a new Tune. lizyml 0.21 would continue such a study with only a log
  warning, mixing trials scored under 0.20's and 0.21's rules (for example the
  new meaning of `max_depth=0`). The version is read from the job's checkpoint
  file `model_meta.json`, on major.minor, the rule Re-tune already applies. A
  paused Tune whose `model_meta.json` is missing or unreadable is refused the
  same way (`missing_meta` / `corrupt_meta`). Unpause of a Tune paused under
  the installed lizyml minor works as before.
- **Generated export-code projects keep their bundled behaviour.** A project
  exported before the upgrade runs its own bundled code and does not change.
  A project exported now carries `column_name_policy: "str_alias_v1"` and
  `category_identity_version` in its `config.json`, and its `predict.py`
  checks the input header.

### Results can differ from 0.20

- **Categorical values are matched by value, not by Python type** (lizyml
  H-0138, H-0139, H-0142). lizyml 0.21 keys a category structurally, so
  `Decimal("2")`, `2` and `2.0` are one category, and aware date-times are one
  category when they are the same instant. A new Fit or Tune on a column whose
  values pandas confused can give different results, and so can one with an
  int-named categorical column (LightGBM used to read the name as a
  position). For a model trained under 0.21, inference on a file whose
  category column has another numeric type than the training file (for
  example integers against a Parquet `Decimal` column) finds the trained
  categories instead of treating them as unseen. Models saved under 0.20 keep
  the lookup they were trained with, so their predictions do not change. CSV
  string columns are unchanged.
- **`max_depth=0` now means no limit, as in LightGBM** (H-0140). With Auto Num
  Leaves, `max_depth=0` used to derive 8 leaves; it now derives like `-1`.
  The Max Depth search range is no longer capped at 30: the bound is
  `min: -1` only. Studies already recorded keep their recorded range.
- **A frozenset category value that would not read back as written is
  outside the saveable set** (lizyml 0.21.1, H-0145): the Fit warns, the
  column takes pandas' path, and model export and export-code refuse it
  instead of failing later.

### Added

- **lizyml's refusals of your data or of a saved model now say why**
  (P-0117 D2). They used to be 500 `BACKEND_ERROR`. One classification table
  in the lizyml adapter maps them:
  - **400 `BACKEND_INPUT_REJECTED`** when lizyml refuses the data. Examples:
    export-code of a model whose data has a column name a project cannot
    hold (for example one with a NUL character), and a Fit whose categorical
    column holds values a saved model cannot hold (`Period`, `Interval`,
    `time`).
  - **409 `MODEL_ARTIFACT_INVALID`** when lizyml cannot read a saved model.
    The cases: an unknown `category_identity_version`, a corrupted
    `identity_columns`, a pickle whose checksum differs from the one
    recorded, or a `format_version` lizyml does not read. An I/O failure
    reading the model stays 500 `BACKEND_ERROR`.

  `details` carries lizyml's code (`backend_code`), the `reason`, a
  `recovery_hint` and an allowlisted `context`; no local path is passed on.
  A Fit or Tune job that fails this way reports the same code on the
  WebSocket error. Its `error` holds the code, the reason and the remedy
  without a traceback; the traceback goes to the job's execution log. Every
  other backend error stays 500 `BACKEND_ERROR` with today's job error.
- **lizyml's memory warning reaches the job** (P-0117 D4, H-0140). lizyml
  0.21 warns before a Fit, and before the first qualifying Tune trial, when
  LightGBM will allocate a lot of memory (`num_leaves` of 16384 or more, or an
  estimate of 1 GiB or more), for example with `max_depth=-1` and Auto Num
  Leaves. In thread mode the warning used to go nowhere. Now, in both worker
  modes:
  - the job's `execution.log` records every warning the job raised
    (`UserWarning`s and `lizyml` log records at WARNING or above), and the
    later qualifying Tune trials' `tune.trial.memory_warning` records;
  - `GET /api/jobs/{job_id}` returns them in a new `warnings` list (each
    distinct text once, at most 50, message text only without a file
    path), stored in `meta.json`. An absolute path inside the text (for
    example a failed Tune trial's reason) is replaced by `<path>` in the
    log, the list and the WebSocket message alike;
  - the job's WebSocket sends a new non-terminal `warning` message for each
    one;
  - the job detail page shows them in a warning banner (a polite announcer
    speaks only when a new warning arrives).

  The field is additive: jobs saved before it show `warnings: []`, and the
  saved format does not change. Nothing is refused; limiting the Fit form or
  the Tune range is tracked in #729.

### Known issues and limitations

- Pausing a Tune does not stop the round that is running: LizyML swallows the
  `PausedError` raised from the progress callback, so the remaining trials of
  the current round still run (#719).
- A Fit with `max_depth=-1` or 17 or more with Auto Num Leaves, or a Tune
  range up to 30, can exhaust server memory. lizyml's warning is shown on the
  job, but nothing limits the form or the range yet (#729).
- The Tune tab's Re-tune settings (`tuning.re_tune`) do not reach a Tune job
  (#734), and `/resume` of a failed Tune does not follow lizyml's resume
  contract (#733).
- `/retune` still accepts a checkpoint that has no `model_meta.json` sidecar
  (H-0068's legacy rule); only Unpause refuses a missing sidecar.
- A model with an empty column name exports but cannot be loaded again
  (nbx-liz/LizyML#406, upstream).
- A job warning raised while another thread's
  `warnings.catch_warnings(record=True)` is active goes to that recorder
  (Python 3.12 keeps the warnings state global).
- A URL with an empty port (`http://host:/docs`) is partly replaced by
  `<path>` in job warnings. This over-sanitizes and cannot leak a path.
- One functional E2E test can miss its poll budget in full-suite runs inside
  the Claude Code sandbox (#717, suspected timing flake).

### Changed

- lizyml is ignored by Dependabot outright and raised by hand (range, lock,
  fixtures and tests together); the update-types ignore let a range-only
  widening through (#746).
- The production fixtures are re-captured under lizyml 0.21.1, and the
  pickle-compat matrix covers lizyml 0.18.0, 0.19.0 and 0.20.0.
- New issues opened from the templates get the `needs-triage` label.

## [0.7.0] - 2026-10-22

The **lizyml 0.20** release (P-0116, #721). LizyStudio moves from lizyml
0.15.0 to 0.20.0 (`lizyml>=0.20.0,<0.21.0`). The 0.6.x range admitted
lizyml versions newer than the 0.15.0 it was tested on; this range admits
only the tested minor. `STUDIO_FORMAT_VERSION` stays
at 2: saved configs and jobs keep their shape, and jobs written under 0.6.x
still list, open, predict and show split importance.

### Changed

- **Cross-validation `random_state` no longer defaults to 42.** A new config
  carries no split `random_state`, so the split inherits `training.seed`
  under lizyml 0.20 (H-0080). Fits and Tunes created with default settings
  use a different split than on 0.6.x, so their scores differ from earlier
  runs. Set Random State explicitly in the CV section to keep a fixed split.
- **The Tune `direction` is sent only when you set it.** Changing the
  optimization metric no longer writes a derived direction; lizyml derives it
  from the metric. A direction contrary to the metric is refused by lizyml
  instead of being dropped.
- **Inner validation split marker.** A split you pick (Fit form Inner
  Validation, Tune tab Fixed `inner_valid` / `validation_ratio`) is marked
  explicit; the automatic CV recommendation and Apply to Fit are not. The
  Tune tab shows which one applies.
- **`embargo` is folded into Purge Gap** for purged time-series CV. The
  Embargo field is gone; a saved config's embargo is added to its purge gap,
  which keeps the same split.
- **Stratification is hidden and refused for regression** (stratified CV,
  `groups.stratify`, inner-split `stratify`): `/fit`, `/tune` and relaunches
  return 422 `VALIDATION_ERROR` with the setting's path instead of a failing
  job.
- **The Tune search space reaches lizyml in its own form** (wire names,
  categories, boolean choices, `space_mode: replace`); values tuned or fixed
  in `model.params` that lizyml reads elsewhere (smart parameters, `seed`,
  early stopping, inner validation) are routed to their Fit-config place.
  Saved configs keep the UI's catalog keys.
- **Log-scale ranges no longer send `step`** (#688), so a Range on
  `learning_rate` or `lambda_l2` is not refused by lizyml's grid rule.
- **`cross_entropy_lambda` is no longer offered as a binary objective**
  (#690).
- **Unpausing a Tune continues the stored study from its rounds**: it
  finishes an open round, runs the planned rounds not yet started, or
  restores the stored result without a trial when every round is done.
- **`GET /api/backends/ui-schema`: `capabilities.cv_defaults` no longer has
  `random_state`** (it lists `n_splits`, `shuffle` and `gap`), following the
  seed change above.

### Results can differ from 0.6.x

lizyml 0.20 changes how some results are computed, so the same config can
give different numbers than on 0.6.x even with an explicit CV Random State:

- **Isotonic calibration** takes the seed of its validation split from
  `training.seed`, like the CV split.
- **Platt calibration** is now fitted as Platt defined it (joint slope and
  intercept by maximum likelihood with smoothed targets, no penalty); it was a
  penalised logistic regression before (lizyml H-0100).
- **Feature weights** (`model.feature_weights`) and parameters passed to a fit
  now take effect; before, they could be silently ignored (lizyml H-0094).
- **SHAP importance** explains each fold's model on rows encoded by that fold's
  own pipeline (lizyml H-0114).

Models saved by this release cannot be read by older lizyml versions.

### Added

- **Error code `REFIT_REQUIRED` (400).** SHAP importance and SHAP plots of a
  job written by lizyml 0.15, and code export of a Tune written by it, now
  say the model must be fitted again, instead of a generic 500.
- **Unpause of a Tune paused under 0.6.x is refused before it starts** with
  400 `PICKLE_INCOMPATIBLE` (`details.kind` `study_not_resumable`, "Start a
  new Tune"); the job stays paused.
- **Errors `TUNING_FAILED` and `SEARCH_SPACE_REFUSED`** on the job WebSocket:
  a Tune whose trials all fail, or whose search space lizyml refuses, reports
  the cause (and the refused dims) under its own code (#691).
- `BackendCore.verify_study_continuable` in the adapter Protocol.

### Known issues

- `/resume` of a failed Tune does not work on lizyml 0.20 in two cases
  (#733).
- The Tune tab's Re-tune settings (`tuning.re_tune`) do not reach jobs
  started from the UI (#734, pre-existing).
- The `lizystudio` CLI overwrites `LIZYSTUDIO_JOBS_DIR` with its
  `--jobs-dir` default (#737).

## [0.6.6] - 2026-06-30

A **maintenance** release: dependency bumps only. No behaviour change to
documented flows, no API change, no `format_version` change —
`STUDIO_FORMAT_VERSION` stays at 2.

### Dependencies

- **Frontend (npm) — react-plotly.js 2.6.0 → 3.0.0 (#609)** [major]. The
  v3 default export binds `plotly.js/dist/plotly` exactly as v2 did, so the
  bundled `plotly.js@3.4.0` keeps rendering charts unchanged. The major bump
  only drops support for plotly.js v1/v2 (peer now `>=3.0.0`, satisfied) and
  React < 18 (peer now `^18 || ^19`, satisfied); the `<Plot>` props the app
  uses are unchanged.
- Frontend (npm): prod-minor-patch (#598 / #604 / #608), dev-minor-patch
  (#599 / #605 / #607), vitest testing group (#601), @types/react (#595).
- GitHub Actions: actions/checkout 6→7 (#600), actions/cache 5→6 (#606),
  actions/github-script 8→9 (#580).

## [0.6.5] - 2026-06-09

A **maintenance** release: dependency bumps plus CI / test-infrastructure
hardening. No behaviour change to documented flows, no API change, no
`format_version` change — `STUDIO_FORMAT_VERSION` stays at 2.

### CI / Test infrastructure

- **#576 Phase 1 / PR #578 — Nightly streak monitor.** Auto-opens (and
  auto-closes) a GitHub Issue when a tracked `continue-on-error` Nightly
  job (`mutation-test`, `E2E visual + a11y`) fails 5 consecutive runs, so
  non-blocking red can no longer hide indefinitely behind a green overall
  workflow conclusion.
- **#561 / PR #573 — mutation-test pnpm setup fix.** Swap
  `pnpm/action-setup@v4` for corepack (`packageManager` field), fixing the
  recurring "No pnpm version is specified" failure on the Nightly
  `mutation-test` job.
- **#575 / PR #577 — MSW strictness.** Close an MSW handler gap and enforce
  strict unhandled-request failures in the frontend test suite.
- **PR #574 — visual goldens.** Regenerate 8 stale visual goldens from the
  Nightly artefact.

### Dependencies

- Frontend (npm): react-ecosystem (#585), prod-minor-patch (#583 / #592),
  dev-minor-patch (#572 / #582 / #590), storybook (#581), @types/react
  (#567).
- Backend: lizyml requirement updated (#584).
- GitHub Actions: dorny/paths-filter 3→4 (#571).

### Docs

- **PR #564 — ROADMAP** reconciled to post-v0.6.4 state.

## [0.6.4] - 2026-05-24

A **bug-fix + test-infrastructure** patch release. Two real bug
fixes (Tune unpause R-1.4 violation, Inference double-click silent
duplicate POST) plus four test-infrastructure improvements that
structurally prevent the same bug *classes* in the future. No
behaviour change to documented flows, no API change, no
`format_version` change — `STUDIO_FORMAT_VERSION` stays at 2.

Bundles:

1. **#554 / PR #555 — Tune unpause re-runs the full tune loop (R-1.4
   INV-4 violation)** [BUG]. Shipped in v0.5.0 (P-0099 v3-20d),
   `POST /jobs/{id}/unpause` re-entered `start_tune_async` → `run_tune`
   from the top WITHOUT propagating `resume=True` to
   `lifecycle_mixin.tune`. lizyml attaches to the persisted Optuna
   study via `load_if_exists=True` and then runs
   `study.optimize(n_trials=N)` — which by Optuna semantics APPENDS
   N more trials. When pause arrived after the tune loop completed
   the study ended at **2 × n_trials** silently. `run_tune` now learns
   `resume_from_existing_study`; the unpause path inspects the
   persisted study, computes `remaining = max(0, target - existing)`,
   and either mutates the n_trials cap downward OR skips the tune
   phase entirely (reconstructing `TuningSummary` from the persisted
   study). Issue #527 (`_assert_inv_t3` warn-only re-enabled) ships
   in the same PR because the original deferral reason was exactly
   this bug.
2. **#559 / PR #560 — Run Inference double-click fires 2 silent
   POSTs** [BUG]. `mutation.isPending` is React state; the DOM
   `disabled` update lagged the second click by one render. A
   double-click within one event-loop tick raced past the
   `SetupPanel` disabled prop and called `mutation.mutate()` twice
   — the second job usually lost the race for the file lock and 500'd
   silently while the user only saw the first 200.
   `InferencePage.runInferenceAction` now tracks a synchronous
   `inFlightRef`; the second `mutate()` call is absorbed before it
   leaves the handler. Surfaced by the spec from #538.
3. **#538 (Phase 2) / PR #558 — PUT_BUDGET helper fan-out to the last
   4 surfaces** [TEST]. The pilot from #553 (request-budget helper +
   4 specs) now covers Folds spinbutton / Fit submit / Tune submit /
   Inference run; 8 of 8 surfaces from the #538 table lock request
   counts at the E2E layer. fast-CI gates against the storm/spam
   regression class (#337 / #339 / #530).
4. **#539 / PR #561 — mutation + property-based testing infra**
   [TEST]. `hypothesis` (Py) + `fast-check` (TS) pilots for the
   JobStore state machine + `useConfigWriteFunnel` pure helpers.
   `mutmut` + `stryker-js` configs running nightly as a
   non-blocking trend metric. fast-check found a real path-prefix
   edge case in the funnel coalesce on the first run; the boundary
   is now codified.
5. **#557 — CI paths-filter Phase 1** [CI]. Three non-required jobs
   (`backend-quarantine`, `format-version-matrix`,
   `tohavebeencalled-guard`) gate on the relevant area; docs-only
   PRs skip them entirely. PR CI wall-clock drops further on the
   no-code-touched paths.
6. **P-0110 + P-0111 Decisions approved (#556)** [DOCS]. Both
   Change Gate Proposals advanced from "Proposal-only kickoff" to
   "Approved, awaiting v0.7 implementation window". P-0110 → M-1
   single-PR cutover with `about:blank` URI + `errors` →
   `validation_errors` rename + all 8 silent-200 call-sites
   simultaneously. P-0111 → Option A (2-path tolerant + criterion
   reword); single `onAllSettled` badge invalidation; parallel
   `coalesceByReason` enqueue with `legacy_config` /
   `tuning_overrides` reason keys.

### Changed

- **CI: shard the E2E suite across 4 runners + deduplicate lint.** The
  `e2e-chromium` Playwright job was the sole critical-path bottleneck
  (~914s of a ~15min run). It is now split into a 4-way `--shard` matrix
  (`e2e-shard`) with an `e2e-chromium` aggregation gate that preserves
  the required-status-check name. Each shard runs on its own runner with
  its own backend process, so the single-worker state-isolation guarantee
  is unchanged. `ruff`/`mypy` now run only on the 3.11 backend matrix leg
  (they are Python-version-independent), and a `concurrency` group cancels
  superseded runs. No test, app, or API change — CI wall-clock drops from
  ~15min to ~5min.

## [0.6.3] - 2026-05-23

A **maintenance and test-quality** patch release. No behaviour change,
no API change, no format-version change — `STUDIO_FORMAT_VERSION`
stays at 2.

Bundles:

1. **#545 — frontend dependency consolidation + security overrides**.
   Four Dependabot PRs (#541 / #542 / #543 / #544) each touched
   `frontend/package.json` + `pnpm-lock.yaml` and all failed CI with
   the same `ERR_PNPM_LOCKFILE_CONFIG_MISMATCH` — the security-audit
   `overrides` block was written to the lockfile but never synced into
   `package.json` `pnpm.overrides`. They are consolidated into one
   change: ten dependency bumps (react-query, tailwind-merge, biome,
   playwright, tailwindcss, @tailwindcss/vite, @types/node,
   coverage-istanbul, msw, vitest) plus an explicit `pnpm.overrides`
   block pinning the CVE-patched transitive versions of axios,
   brace-expansion, follow-redirects, lodash, and ws.

2. **#537 — call-count assertion audit**. The v0.6.2 Target-select bug
   cluster (#529 / #530 / #531) slipped past the unit suite because
   assertions checked *that* a mock was called, not *how many times*.
   All 80 bare `.toHaveBeenCalled()` sites across 27 test files are
   converted to `.toHaveBeenCalledTimes(N)`. A new `tohavebeencalled-guard`
   CI job blocks any regression. Test-only — no production code change.

## [0.6.2] - 2026-05-17

The **Target-select write-traffic reduction** patch release. Closes
the three-issue cluster (#529 / #530 / #531) that produced 9 PUTs
plus a 400 `WORKSPACE_NO_CONFIG` error every time the user picked a
Target column on a fresh workspace. After this release one Target
click produces **2 PUTs** — the irreducible minimum — and the
split-preview 400 disappears.

Bundles:

1. **#529 / PR #532 — partial-body PUTs from `MetricsChips` are
   eliminated**. The Target-select PUT now seeds `evaluation.metrics`
   from the UiSchema, and `MetricsChips` gates its task-change
   `useEffect` on a new `configSeeded` prop so the pre-seed render
   no longer routes a partial body through `handleFieldChange`. Both
   silent `saved=false` rejections (with their 5 blocking validation
   errors) are gone.
2. **#530 / PR #533 — Target-select PUT oscillation is fixed**.
   `coalesceByReason` now merges same-reason `kind: "patch"` ops at
   different paths into a new `kind: "patch-many"` op instead of
   silently dropping the earlier path. Combined with an
   `isFlushing` gate on `ConfigForm`'s auto-reset `useEffect`, the
   GET-refetch-mid-flush race that produced two byte-identical PUTs
   is closed. PUT count history: 9 -> 4 (#529) -> 3 (Phase 1) -> 2
   (Phase 2).
3. **#531 — `GET /split-preview` no longer returns 400 during
   Target selection**. This was a symptom of #529 (rejected partial
   PUTs left `ws.config` empty); auto-resolves with the #529 fix and
   is locked by the e2e regression spec.

### Fixed

- **Partial-body PUTs from `MetricsChips` task-change `useEffect`
  (#529)** — `MetricsChips` no longer emits `onChange` against an
  empty `configRef.current` during the pre-seed render window. The
  emitted body is now always a full config, so the backend's
  `saved=false, blocking=5` silent rejection cannot occur. Adds
  `MetricsChips.configSeeded?: boolean` (default `true` for
  back-compat) and routes `Boolean(config.config_version)` from
  `ConfigForm`.
- **Target-select PUT oscillation in `ConfigForm`'s objective /
  metric auto-reset effect (#530)** — same-reason `kind: "patch"`
  ops at different paths now coalesce into a new
  `kind: "patch-many"` variant in `coalesceByReason`. The effect
  also bails when `funnel.isFlushing()` is true, so the GET-refetch
  triggered by `handleDataChanged`'s `invalidateQueries` can no
  longer re-fire the effect against a mid-flush stale snapshot.
- **`GET /api/workspace/data/split-preview` returning 400
  `WORKSPACE_NO_CONFIG` (#531)** — auto-resolved as the symptom of
  #529. The new e2e regression spec
  (`workspace-target-select-puts.spec.ts`) asserts a zero-count
  budget for this 400 alongside the PUT-budget assertion.

### Added

- **`MetricsChips.configSeeded?: boolean` prop** — gates the
  task-change auto-reset `useEffect` on whether the workspace seed
  config has landed. Default `true` so existing test / Storybook
  call sites stay backward-compatible.
- **`buildMergedConfig({ evaluationMetrics })` parameter** — seeds
  `evaluation.metrics` from the UiSchema's
  `option_sets.eval_metric[task]` registry. Optional, with a
  fallback to `defaults.evaluation.metrics ?? []`.
- **`useConfigWriteFunnel` `kind: "patch-many"` `WriteOp` variant** —
  funnel-internal op produced by `coalesceByReason` when two
  same-reason patches at different paths coalesce. `materializeOp`
  applies each entry in order on top of the cached snapshot. No
  caller emits this directly.
- **`frontend/tests/e2e/workspace-target-select-puts.spec.ts`** —
  Playwright regression spec that intercepts every PUT during
  Target selection and asserts (a) no partial-body PUT, (b) no 400
  on `split-preview`, and (c) PUT count within budget (currently 3,
  measured 2).

### Changed

- **`coalesceByReason` semantics in `useConfigWriteFunnel`** — the
  legacy "latest wins outright" rule is replaced by a tri-cased
  reducer: replace always wins, patch-after-replace is dropped, and
  patch+patch / patch+patch-many merge into a `patch-many` op
  preserving both paths.

### Compatibility

- **No backend changes.** Same `STUDIO_FORMAT_VERSION` (2). Same
  API surface. Server-side validation behaviour is unchanged.
- **No funnel public-API change.** `kind: "patch-many"` is produced
  only by the funnel itself; every existing writer call site
  (`useTargetSelection`, `useConfigSync`, `useModelPanelData`,
  `enqueueAutoReset`) keeps emitting the same `kind: "replace"` /
  `kind: "patch"` ops as before.
- **Backward-compatible prop additions.** Both `MetricsChips`'s
  `configSeeded` and `buildMergedConfig`'s `evaluationMetrics` are
  optional with safe defaults.

## [0.6.1] - 2026-05-16

The **Tune backend SSOT consolidation + StudioError observability** patch
release. Lands the full P-0109 chain (PRs #516..#524) that
re-architects the Tune workflow around an intent/effective split:
backend adapters now own Tune defaults, the workspace persists only
sparse user intent, and the frontend reads via a dedicated
`/config/tuning-snapshot` endpoint. The first-mount Fixed-defaults
display bug ([2026-05-14 confirmed](HISTORY.md)) is structurally
resolved by PR-5 (#521) — three racing `useEffect`s in the Tune tab
are physically deleted, replaced by render-time fallbacks driven by
`tuning_effective`. Bundles a small observability follow-up (#513 /
PR #515) that logs every `StudioError` at WARNING level.

Bundles:

1. **P-0109 Tune SSOT consolidation (Option B, no schema bump)** —
   `BackendCore` gains `get_tuning_defaults` / `compute_effective_tuning`
   (#517); `LizyMLAdapter` implements them with task-aware defaults
   and direction derivation from the effective first metric (#518,
   #523); `GET /config/tuning-snapshot` + `PUT /config/tuning-overrides`
   added (#519); `WorkspaceState.tuning_overrides` becomes a
   first-class field with INV-T6 snapshot freeze at job-start (#520);
   three Tune-tab `useEffect`s deleted + render-time fallbacks (#521);
   `useTuningSnapshot` TanStack hook + `SearchSpaceRow` "Modified"
   badge + `TASK_DEFAULT_METRICS` frontend constant deleted (#524);
   docs / HISTORY Decision flip / BLUEPRINT / architecture-as-implemented
   reconciled (#522).
2. **StudioError observability (#513 / PR #515)** —
   `studio_error_handler` now emits a WARNING-level log line
   (`code` / `status_code` / `method` / `path`) for every
   `StudioError`, with `details` deliberately excluded to avoid
   leaking user-supplied input. Precursor to R-3.1 typed-error work.

### Added

- **`BackendCore.get_tuning_defaults(task)` Protocol method
  (P-0109 / #517)** — backend-owned per-task tuning defaults
  (search space, n_trials, sampler/pruner, evaluation metric list).
  Returned snapshot is read-only and consumed by both the frontend
  (Tune tab seed) and the service layer (effective composition).
- **`BackendCore.compute_effective_tuning(defaults, overrides, task)`
  Protocol method (P-0109 / #517 / #523)** — pure SSOT for
  intent/effective composition. Computes the effective Tune state by
  merging sparse overrides over defaults; `direction` is derived from
  the effective first metric so a metric-list override propagates to
  the optimization direction automatically. Returns
  `user_set_paths` so the UI can mark per-row "Modified" badges.
- **`GET /api/workspace/config/tuning-snapshot` (P-0109 / #519,
  augmented in #524)** — returns
  `{tuning_effective, tuning_defaults, tuning_overrides}`. Primary
  read path for the Tune tab; `tuning_effective.user_set_paths`
  drives the "Modified" badge.
- **`PUT /api/workspace/config/tuning-overrides` (P-0109 / #519)** —
  accepts a sparse `TuningOverrides` body with REPLACE semantics.
  Persists user intent without writing catalog defaults to disk.
- **`SearchSpaceRow` "Modified" badge (P-0109 / #524)** — rendered
  when the row's path appears in `tuning_effective.user_set_paths`,
  giving users a clear visual cue for which entries they have
  explicitly edited vs. catalog defaults.
- **`useTuningSnapshot` TanStack Query hook (P-0109 / #524)** —
  canonical client-side accessor for the snapshot endpoint with
  TanStack cache key alignment (`['workspace', 'tuning-snapshot']`).

### Changed

- **`LizyMLAdapter.compute_effective_tuning` direction derivation
  (P-0109 / #523)** — now computes `direction` from the *effective*
  first metric (after override) rather than the default first metric.
  Ensures that overriding `evaluation_metrics` also flips the
  optimization direction when needed (e.g. accuracy → log_loss).
- **`services/training.py::_prepare_tune_config` (P-0109 / #523)** —
  the hard-coded `maximize_metrics = {"auc","auc_pr","r2","accuracy","f1","auc_mu"}`
  set is removed. Direction resolution now flows exclusively through
  the adapter SSOT, eliminating one of two duplicated direction
  catalogs (INV-T3).
- **Frontend `TASK_DEFAULT_METRICS` constant deleted (P-0109 / #524)** —
  the canonical default metric list is taken from
  `tuning_defaults.evaluation_metrics` via the snapshot endpoint;
  the duplicated frontend catalog is gone.
- **Three Tune-tab `useEffect`s physically deleted (P-0109 / #521)** —
  `TuneTab` search-space initialization, `TuneEvaluationSection`
  direction sync, and metrics-seed effects are replaced by
  render-time fallbacks. The first-mount Fixed-defaults bug
  (which manifested as a flash of catalog defaults before the
  effects synced) cannot recur because there is no longer any
  client-side derivation race.

### Fixed

- **StudioError observability — every 4xx now logged (#513 / #515)** —
  `api/errors.py::studio_error_handler` emits a WARNING-level log
  line per error: `StudioError <CODE> (<status>) at <METHOD> <PATH>`.
  Operators can now correlate user-reported 4xx errors with server
  log entries. `details` deliberately excluded from the WARNING
  channel to avoid logging user-supplied input.

### Compatibility

- **on-disk `STUDIO_FORMAT_VERSION` is unchanged (still 2)** —
  P-0109 deliberately took **Option B** (no schema bump). The
  `WorkspaceConfig.tuning` block on disk retains its v2 shape;
  `absorb_legacy_tuning` / `get_legacy_config_view` bidirectional
  shims absorb legacy nested writes into `WorkspaceState.tuning_overrides`
  at load/save time. INV-T7 (on-disk schema stability) is trivially
  preserved.
- **Legacy `PUT /api/workspace/config` (with embedded `tuning` block)
  continues to work** — Tune-tab edits currently route through this
  legacy endpoint; A-2 follow-up issue tracks routing them through
  the new `PUT /config/tuning-overrides` (sparse) endpoint.
- **No behaviour change to `tune_result.trials` / Optuna re-attach** —
  PR #420 / v3-20 Tune resume semantics are unaffected.

### Internal

- `BackendAdapter` Protocol extended with `TuningDefaults` /
  `TuningOverrides` / `TuningConfig` common types (P-0109 / #517).
- `WorkspaceState.tuning_overrides` is now a first-class field on
  the state dataclass (P-0109 / #520); `materialize_tuning_for_job`
  produces an immutable snapshot at job-start (INV-T6).
- The `_assert_inv_t3(...)` warn-only helper added in PR #523 is
  currently *not invoked* — the assertion adds tens-of-ms read-only
  latency before `backend.tune(...)` and interacts with the
  pause-observation timing in `tune-resume.spec.ts:185`. The helper
  is retained in source; re-enablement is tracked as follow-up
  issue A-1. The INV-T3 guarantee itself is unaffected — it is
  enforced by `LizyMLAdapter.compute_effective_tuning`.
- HISTORY P-0109 row flipped to **Decision: Approved & shipped
  (Option B, 2026-05-15)**; ROADMAP §3 P-0109 line moved to the
  "shipped" tier; BLUEPRINT §Tune Adapter section updated to
  reference the intent/effective split (#522).

## [0.6.0] - 2026-05-13

The **Tune workflow polish + v0.5 Exit Criteria closure** release.
Completes the v0.5 reliability theme by landing the last open phase
(`PLAN.md` v3-26 / R-4.2 Pickle compat nightly CI, `HISTORY.md`
P-0107), overhauls the Tune setup UX end-to-end against the LizyML
v0.15 SSOT (P-0104 Wave 1-3), introduces a run-gate check for
structurally-broken search spaces (P-0108 / Issue #474), and moves
metric-compat watchlist ownership from the Service layer into a new
`BackendCore.get_incompatible_metrics` capability (P-0106) as a
forward step toward a second ML backend.

Bundles:

1. **Tune workflow overhaul (P-0104)** — canonical Range / Choice
   defaults + `Fit seed=1120` alignment; integer guard + inline
   warning on NumberInput; `inner_valid` picker with auto-populated
   Evaluation defaults; Re-tune Settings `enabled` switch; UiSchema
   `objective` / `parameter_bounds` / `metric` all wired through to
   the LizyML v0.15 SSOT (`model_metric` removed).
2. **Residuals plot kind selector (P-0105)** — 3-panel layout
   mirroring the Importance plot pattern (Issue #457).
3. **Pickle compat nightly + structured `PICKLE_INCOMPATIBLE` envelope
   (P-0107 / v3-26 / R-4.2)** — past-N=3-minor lizyml matrix gates
   silent cross-version load in the Nightly workflow; the 400
   envelope now carries `kind` (`schema_mismatch` /
   `lizyml_version_mismatch` / `corrupt_meta`), `recovery_hint`, and
   `suggested_fix` so the frontend can render actionable guidance.
4. **Search-space run-gate validation (P-0108 / Issue #474)** —
   inverted Range and `log + low<=0` search-space entries are now
   rejected at `POST /tune` with a 422 + concrete `suggested_fix`,
   *before* the tune job launches. `PUT /config` stays permissive so
   in-flight edits persist (PR #473 post-mortem).
5. **Backend capability split (P-0106 / Issue #403)** — metric-compat
   watchlist (MAPE / RMSLE / R² preconditions + the sMAPE/WAPE
   alternative suggestion) moves from `Service.validate_config` into
   `BackendCore.get_incompatible_metrics`. Service layer becomes
   metric-agnostic; a future second backend declares its own
   vocabulary.
6. **Backend refactor closing chapter (#451 / #452 / #456)** —
   `services/jobs.py` (1062 → 522 lines) split into 4 focused
   modules + a thin orchestrator façade (`JobMetadataStore`,
   `ActiveJobSlot`, `JobControlFlags`, `JobLineage`); helper splits
   on `workspace_reset`, `_run_job_core`, `run_job_in_subprocess`;
   stray-artefact + orphan-golden CI gates.

### Added

- **`BackendCore.validate_search_space(space)` Protocol method
  (P-0108)** — structural validation of `tuning.optuna.space`
  entries. The lizyml adapter implements it via `parse_space()` and
  filters out empty-choices categoricals (frontend owns that UX).
  Default `return []` keeps minimal backends working unchanged.
- **`BackendCore.get_incompatible_metrics(task, target, names)`
  Protocol method (P-0106)** — backend-owned advisory for
  configured metrics whose target preconditions the loaded dataset
  violates. lizyml implements MAPE / RMSLE / R² preconditions plus
  the sMAPE / WAPE replacement suggestion.
- **`PICKLE_INCOMPATIBLE` envelope `details.kind` +
  `recovery_hint` + `suggested_fix` (P-0107)** — new additive
  fields on the existing 400 response. `kind` is one of
  `"schema_mismatch"` / `"lizyml_version_mismatch"` /
  `"corrupt_meta"` / `"unknown"`. Backwards-compatible: legacy
  clients consuming only `code` + `message` are unaffected.
- **Nightly `pickle-compat` job + `scripts/pickle_compat_matrix.sh`
  (v3-26)** — installs past-N=3-minor lizyml releases into
  ephemeral venvs, saves a sidecar with each, then verifies the
  runtime rejects every one with the structured envelope. Silent
  load is `exit 1`.
- **Residuals plot kind selector (P-0105)** — `available_residuals_kinds`
  drives a 3-panel layout for Predicted vs. Actual / Residuals vs.
  Predicted / Residuals histogram (Issue #457).
- **Tune Evaluation auto-populate** — Evaluation `metrics` are
  pre-filled from the model defaults when the Tune tab opens, with
  an `inner_valid` picker so the user can select which fold drives
  the Optuna objective.
- **Re-tune Settings `enabled` Switch** — Re-tune dialogue exposes an
  explicit enable toggle that sends `null` for unchanged fields,
  removing the UX ambiguity where a blank input could mean either
  "keep the default" or "clear the value".
- **NumberInput integer guard + inline warning** — decimal input on
  fields that the schema declares integer is caught client-side
  with an inline message, before the request reaches the backend
  (P-0104 Wave 2.4 / Issue #460).
- **Stray-artefact pre-commit hook + orphan-visual-golden CI gate
  (#456 L1-L4)** — `.tmp` / build droppings cannot accidentally land
  on develop; an obsolete Playwright golden cannot survive a
  test deletion.

### Changed

- **Tune defaults aligned to v0.15 SSOT (P-0104 Wave 2.2 / Wave 3.1a /
  Wave 3.1b)** — canonical `Range` / `Choice` defaults pulled from
  the LizyML UiSchema, `Fit seed = 1120` for parity with the
  default `search_space_catalog` seed. `objective` /
  `parameter_bounds` / `metric` are now read from the LizyML
  registry instead of duplicated Studio constants;
  `model_metric` field removed.
- **`services/jobs.py` (1062 → 522 lines, #451)** — split into
  `_job_metadata.py` (344L) / `_job_active_slot.py` (201L) /
  `_job_control_flags.py` (214L) / `_job_lineage.py` (200L) +
  thin orchestrator. Public Protocol unchanged; all call sites
  and tests remain unmodified.
- **`services/workspace.py::_workspace_metric_compatibility_errors`
  collapsed to a thin envelope (P-0106)** — type narrowing +
  adapter dispatch only. Backwards-compatible (INV-metric-1: the
  emitted envelope is byte-identical to v0.5.0).
- **`subprocess_runner.run_job_in_subprocess` / `workspace_reset` /
  `_run_job_core` split into helpers (#452)** — pure refactors;
  no behaviour change; each helper carries focused
  responsibilities (~40-60 lines instead of one ~130L function).
- **`lizyml` dependency: `>=0.15.0, <0.16.0`** (bumped from
  `>=0.12.0, <0.13.0`, #464) — required by the P-0104 Wave 3.1a /
  3.1b SSOT migration.

### Fixed

- **Silent load of cross-minor pickle artefacts is now impossible
  (P-0107)** — Re-tune / Resume on a checkpoint saved by an older
  lizyml minor surfaces immediately as `PICKLE_INCOMPATIBLE` with
  the `lizyml_version_mismatch` classification and a one-line
  suggested fix (refit, or pin the saved version), instead of
  failing deep inside the load path.
- **Structurally-broken tuning search spaces fail fast (P-0108)** —
  inverted Range (`low >= high`) and `log + low<=0` no longer
  manifest as "All tuning trials failed" after N Optuna trials;
  `POST /tune` rejects them with a 422 and a concrete
  `suggested_fix` ("Swap Min and Max..." / "Raise Min above
  zero..."). `PUT /config` stays permissive so in-progress edits
  are not lost.
- **INV-5 queue-full eviction + INV-1 multi-paused reconcile
  coverage (#449 / #450)** — regression tests pin the established
  invariants from v0.5.0 against a future refactor that might
  weaken them silently.

### Internal

- **Test coverage additions** — INV-5 queue-full eviction + INV-1
  multi-paused reconcile (#449 / #450), inference Results panel +
  Download CSV + multi-task (#443 / #444 / #448), Jobs page Export
  Format toggle + Pause / Resume + Re-fit UI (#442 / #445 / #446).
- **`BLUEPRINT.md` / `architecture-as-implemented.md` /
  `docs/v0.4-business-readiness-plan.md` / `docs/ROADMAP.md`** all
  reconciled to v0.5.0 + v0.6.0 state.
- **`tests/bench/test_bench_pickle_compat.py`** new
  (`@slow + @pickle_compat`) — synthetic drift coverage for the
  schema + version + corrupt-meta classes.

### Compatibility

- **REST API**: zero endpoint removals; zero schema removals;
  `PICKLE_INCOMPATIBLE` adds optional `details` fields (additive).
- **`BackendAdapter` Protocol**: two new methods
  (`validate_search_space`, `get_incompatible_metrics`) with
  default `return []` bodies. Existing implementations satisfy
  automatically.
- **On-disk format**: `meta.json` `format_version=1` unchanged.
- **Frontend**: no breaking UI changes. Tune tab UX evolves
  significantly (defaults, Re-tune Switch, inner_valid picker,
  Residuals kind selector) but the wire format is
  backwards-compatible.
- **Dependencies**: `lizyml >=0.15.0, <0.16.0` (was `>=0.12.0,
  <0.13.0`). Users with a pinned `lizyml==0.14.x` will need to
  upgrade.

### Migration notes

- Users with checkpoints saved under lizyml `0.14.x` (or older) will
  see `PICKLE_INCOMPATIBLE` on Re-tune / Resume after upgrading.
  The new `suggested_fix` field points at the two recovery paths:
  re-run the tune on the current runtime, or pin
  `lizyml==<saved_version>` in `pyproject.toml` to reload the
  artefact. This was always the implicit policy; v0.6 just makes
  it discoverable.

## [0.5.0] - 2026-05-07

The **v0.5 reliability** release. Closes 4 of 5 v0.5 Exit Criteria
(P-0099 R-1 invariants, browser reload state restoration,
format_version CI gating, slot release coverage). Brings 24h Tune
long-run resumability across server restarts and WebSocket
reconnects to the production runtime, plus tightens dependency
hygiene with a CVE patch round.

Bundles:

1. **R-1 state-machine invariants (P-0099)** — INV-1 through INV-7
   declared up-front and encoded as regression tests across v3-17
   through v3-23 (slot release on 6 paths, cancel observability,
   `meta.json` atomic write, `paused` job state, subprocess crash
   recovery, WS-disconnect-doesn't-release).
2. **R-1.4 Tune long-run resumability** — Optuna study reattach via
   `(storage, study_name)`, in-place pause/resume buttons, server
   startup reconciliation for orphan + paused jobs.
3. **R-2.1 WebSocket reconnect strategy** — 5min ceiling +
   indefinite retry + jitter; missed messages recovered via the
   terminal-replay cache (P-0093).
4. **R-2.2 Browser reload state restoration (P-0102)** — Workspace
   re-attaches to the previously running / completed job after a
   reload without `?job_id=`; dirty-config warning gates an
   accidental tab close mid-PUT.
5. **R-4.1 format_version migration matrix CI gate (P-0103)** —
   captured v0 / v1 / v2 fixtures + dedicated `format-version-matrix`
   CI job ensure a future schema bump cannot ship without proving
   the migration chain end-to-end.

### Added

- **Browser reload state restoration (P-0102, v3-24)** — reloading
  the Workspace tab now re-attaches the UI to the previously
  running / completed job via `workspaceStatus.current_job_id`,
  even when the URL has no `?job_id=` query param. A `beforeunload`
  warning fires when the config write funnel still has an in-flight
  PUT, so a misclick on the reload button no longer silently loses
  unsaved edits. Closes the v0.5 Exit Criterion for browser reload
  state recovery.
- **format_version migration matrix CI gate (P-0103, v3-25)** — new
  `format-version-matrix` CI job runs the full matrix
  (`tests/regression/test_format_version_migration_matrix.py`,
  `test_legacy_workspace_fixtures.py`, `test_storage_versions.py`)
  on every PR. Captured-to-disk fixtures for v0 / v1 / v2 workspaces
  live under `tests/fixtures/legacy_workspaces/`, so a future
  `STUDIO_FORMAT_VERSION` bump cannot ship without proving the
  migration chain end-to-end. Closes the v0.5 Exit Criterion for
  format_version CI gating.
- **Pause / Resume Tune long-runs (P-0099 R-1.4, v3-20)** — new
  `POST /api/jobs/{id}/pause` and `POST /api/jobs/{id}/unpause`
  endpoints + Jobs UI buttons let a 24h tuning job pause at the
  next trial boundary, persist state, and resume in place via the
  same `(storage, study_name)` Optuna handle.
- **Server startup reconciliation (P-0099 R-1.5b, v3-22)** — orphan
  jobs (running on disk but no live process) are auto-failed;
  paused jobs reclaim their active slot at boot so the next request
  observes a coherent JobStore state.
- **WebSocket reconnect strategy (R-2.1, v3-23)** — frontend retries
  WS connects with exponential backoff up to 5 min ceiling + jitter,
  and never gives up; missed messages flow through the terminal-
  replay cache.

### Changed

- **Storage protection (P-0103, v3-25c)** — `write_versioned_json`
  now refuses to overwrite a workspace artefact whose existing
  on-disk `format_version` is older than the runtime's
  `STUDIO_FORMAT_VERSION`. To opt in to upgrading a legacy workspace
  in place, set `LIZYSTUDIO_ALLOW_LEGACY_WRITE=1` before launching
  `lizystudio`. New artefacts and same-version overwrites are
  unaffected. Recovery for users on v0 / v1 workspaces is documented
  in HISTORY P-0103.
- **`format_version` bumped 1 -> 2** — `Job.status` literal extended
  with `"paused"`. Migration is byte-identity (no v1 artefact ever
  contained `"paused"`); the bump exists so a future runtime that
  re-shapes the field can detect a v2 workspace via `format_version`
  and refuse with `IncompatibleFormatVersionError`.

### Fixed

- **SHAP 0.51.0 LightGBM-binary UserWarning noise** — the upstream
  warning about TreeExplainer output shape change is now suppressed
  at server startup. The lizyml SHAP adapter already handles both
  the legacy ndarray and the new list-of-ndarray shapes, so the
  warning was purely informational; the noise (5 folds x 2
  importance kinds per fit) was drowning out actionable log entries.

### Security

- **CVE fixes** — `mako` 1.3.10 -> 1.3.12 (CVE-2026-44307) and
  `python-multipart` 0.0.22 -> 0.0.27 (CVE-2026-40347,
  CVE-2026-42561) on the locked production dependency set. Post-
  upgrade `pip-audit` reports zero vulnerabilities.

## [0.4.2] - 2026-05-06

The **v0.5 prep** maintenance release. **No user-facing behaviour
changes** — the on-disk job format, REST API surface, and frontend UX
are byte-for-byte identical to v0.4.1. This release exists so
downstream consumers can pin against a stable artifact while the v0.5
R-1 reliability sprint lands phase by phase over the coming weeks.

Bundles:

1. Post-v0.4.1 spec reconciliation — locks the severity envelope
   introduced by PR-B4 / PR-C2 / PR-D1 as a documented Decision.
2. Edge-case + integration test coverage for the metric-compat
   watchlist and the validate-debounce → warning banner render path.
3. The v0.5 R-1 Change Gate Proposal (P-0099) declaring the seven
   invariants and the new `paused` job state that v3-17 through v3-26
   will encode as invariant tests before implementation.

### Documentation

- **HISTORY P-0100** — formalises the `severity` envelope (PR-B4)
  post-hoc: `severity: Literal["error","warning","info"]`, default
  `"error"` for backward compatibility with pre-PR-B4 backends, and
  the `_blocking_errors` filter semantics that PR-D1 (#400) wired into
  all four `/fit` and `/tune` raise sites.
- **HISTORY P-0101** — documents the metric-compat watchlist
  (`mape` / `rmsle` / `r2`) and the `task=regression` guard introduced
  by PR-C2 (#399) and PR-D1 (#400).
- **HISTORY P-0099** — declares the seven invariants (INV-1 through
  INV-7) and the new `paused` job state that the v0.5 R-1 sprint will
  encode as invariant tests before implementation. **Proposal-only
  Change Gate; no runtime change in this release.**
- **BLUEPRINT §5.2** — Validate response envelope spec (severity
  Literal, `suggested_fix` nullability, watchlist trigger table,
  `_blocking_errors` semantics, frontend `isBlockingError` mapping).
- **PLAN.md** — adds 10 new phases (`v3-17` through `v3-26`) covering
  R-1.1 through R-4.2 with explicit Entry / Exit criteria and DoD
  pointing at the corresponding INV-N invariant tests.
- `docs/v0.4-business-readiness-plan.md` v0.2 — status PARTIAL; R-3.4.1
  and R-5 marked shipped; R-1 / R-2 / R-4 carried over to v0.5.
- `docs/architecture-as-implemented.md` §5.4 — Validate envelope hop
  diagram + frontend `isBlockingError` mapping.
- `docs/ROADMAP.md` post-v0.4.1 reconciliation (recent shipped, open
  issues, v0.5 R-1 Next Actions, drift flags for PLAN / BLUEPRINT
  follow-ups already addressed by this release).

### Tests

- 6 new backend cases on `tests/contract/test_validate_metric_compatibility.py`
  (9 → 15) covering all-NaN target, ±inf target, int64 vs float64
  consistency, duplicate metric dedup, malformed metric entries, and
  non-dict `evaluation` field defensive handling (#404).
- 4 new frontend cases on `frontend/src/api/types.test.ts` locking the
  `isBlockingError` severity-default rule (#404).
- 2 new frontend integration cases on
  `frontend/src/components/workspace/ConfigEditorBody.integration.test.tsx`
  exercising the validate-debounce → `setErrors` → warning banner render
  path end-to-end with a mocked workspace API (#405).

### Cross-repo

- [`LizyML #105`](https://github.com/nbx-liz/LizyML/issues/105) filed —
  Optuna persistent storage (`JournalStorage`) for resumable tuning.
  Critical path for v0.5 R-1.4 (`#360`); LizyStudio v3-20 cannot start
  until this lands upstream.

### Internal follow-ups (no user impact)

- `#403` (BackendAdapter metric-compat refactor) — deferred to v0.6
  alongside the second `BackendAdapter` implementation. Watchlist
  behaviour stays locked by the contract suite.

## [0.4.1] - 2026-05-05

The **Validate clarity** patch release. Bundles three follow-ups to the
v0.4.0 Wide DataFrame release surfaced during GUI verification (#393,
#394) plus the v0.4.1 quality-gate fix that restored the warning-only
fit path (PR-D1). Adopts upstream lizyml 0.11.0 so the SPA can
recommend zero-tolerant sMAPE / WAPE alternatives when MAPE is
incompatible with the loaded target.

No breaking changes. All new behaviours degrade cleanly on pre-PR-B4
backends (entries without a `severity` field default to `"error"`,
preserving the legacy "any error blocks" semantics).

### Added

- **Validate API auto-disable for incompatible regression metrics
  (#394)** — `POST /api/workspace/config/validate` and
  `PUT /api/workspace/config` now return `severity="warning"` entries
  when the loaded dataset's target column makes a configured metric
  mathematically impossible: `mape` on a target that contains zeros,
  `rmsle` on a target with negative values, and `r2` on a constant
  target. Each entry carries a `suggested_fix` naming the metric to
  remove; for `mape` the suggestion also points at the new `smape`
  and `wape` metrics shipped in lizyml 0.11.0 as zero-tolerant
  replacements. The frontend renders these advisories in a new yellow
  banner above ConfigForm with the suggestion as a second line, while
  the existing red banner keeps surfacing blocking errors.

### Changed

- **Validate response `valid` flag and PUT `saved` flag now honor
  severity (#394)** — only `severity="error"` entries flip
  `valid=false` / `saved=false`. Pre-PR-B4 entries with no severity
  default to `"error"` for backward compatibility, so existing
  consumers (legacy frontends, scripts piping JSON) see no change.
  Warnings advise but neither block persistence nor the Fit button —
  which now gates on `severity=error` count instead of total error
  count.
- **Bump `lizyml` minimum to `0.11.0` (<0.12.0)** — adopts upstream
  sMAPE / WAPE regression metrics (LizyML H-0071 / #101). The new
  metrics surface automatically through `MetricRegistry` lookup, so
  `tuning.optuna.params.direction` chips and learning curve filters
  list `smape` / `wape` for `task=regression` without further wiring.
  Defensive fallback list in `lizystudio.backends.lizyml_metrics`
  extended to include the two new metrics for parity.

### Fixed

- **`POST /fit` and `POST /tune` no longer 422 on warning-only configs
  (PR-D1, Issue #394 follow-up)** — the four `if errors: raise
  ValidationError(errors)` sites in `workspace_fit` / `workspace_tune`
  rejected any non-empty errors list, so a config the SPA legally saved
  (yellow advisory banner only) would 422 when the user clicked Fit.
  Both endpoints now filter through the shared `_blocking_errors`
  helper so only `severity="error"` entries block the run; pre-PR-B4
  entries with no severity continue to default to blocking. Regression
  covered by `tests/contract/test_fit_tune_severity_filter.py`.
- **`_workspace_metric_compatibility_errors` now restricts the
  `mape` / `rmsle` / `r2` watchlist to `task=regression`** — previously
  a binary or multiclass config with a numeric target could surface a
  misleading R² warning when its distribution happened to look
  constant from the validator's point of view. The watchlist is
  regression-specific by construction, so the validator now
  short-circuits on non-regression tasks.
- **Hide redundant `SHAP Summary` tab in Workspace Plot panel (#393)** —
  Workspace previously surfaced SHAP both as a standalone `SHAP Summary`
  tab and as `Importance` with `kind=shap`, which rendered identical
  figures. The Workspace tab strip now filters out `shap-summary` so
  SHAP is reachable only via the `Importance` tab's kind selector.
  Inference's `SHAP Summary` accordion (#373) is unaffected — it does
  not consume `PlotSection` and continues to render the dedicated
  surface. `docs/plot-matrix.md` symmetry rule 1 generalised to allow
  the `{tuning, shap-summary}` Workspace exclusion set.

## [0.4.0] - 2026-05-05

The **Wide DataFrame** release. Phase B (PR-B1 — PR-B5) closes the
v0.4.0 business-readiness Exit Criteria around 10,000-column workspace
support: the API ships value-bounded preview/importance payloads and a
diagnostic export, the SPA renders 10k-column Workspaces without
freezing, the upload path fails fast on oversize CSVs instead of
OOM-crashing the worker, and the validate envelope carries actionable
`severity` + `suggested_fix` fields the SPA can render directly.

No breaking changes. The new query parameters (`max_cols`, `top_n`)
default to the pre-v0.4.0 behaviour when omitted. The error dicts
returned by `POST /api/workspace/config/validate` add two fields
without removing the legacy `path` / `message` keys, so older
frontend builds keep working unchanged.

### Added

- **`max_cols` query on `GET /api/workspace/data/preview` (P-0097)** —
  optional cap on returned column count so the SPA does not have to
  ship 10k+ columns to the browser on every preview call.
  ``total_cols`` in the response always reflects the ground-truth
  column count. Backward compatible — omitting the parameter returns
  every column.
- **`top_n` query on `GET /api/jobs/{id}/importance` (P-0097)** —
  value-desc-sorted projection without an extra round-trip. Server
  also enforces a 5MB payload ceiling: when the unbounded response
  would exceed it, the route falls back to a top-N projection sized
  to fit and surfaces the truncation via `X-Truncated-By: top_n=<N>`
  response header.
- **`GET /api/diagnostic/export?job_id=...` (R-3.4 / P-0097)** —
  sanitised JSON snapshot a user can attach to a support request.
  Returns `{schema_version: 1, timestamp, job, system}` with no heavy
  artefacts inlined and no internal JobStore paths leaked. Heavy data
  (fit_result.json, model.pkl) stays on disk.
- **Wide-DataFrame fixture generator** at
  `tests/fixtures/lizyml/wide/generate.py` (10,000 columns × 1,000
  rows). The CSV itself is gitignored; CI generates it once at job
  start. Used by `tests/regression/test_reg_0361_wide_preview.py`.

### Frontend (PR-B2 — Wide DataFrame UI)

- **Column Settings virtualization** — `@tanstack/react-virtual`
  windows the per-column row list once the visible (non-target,
  filter-matched) count crosses 200. The Workspace can now show the
  configuration UI for 10,000-column workspaces without freezing
  scroll on first paint.
- **Searchable Target combobox** (`SearchableSelect`) — replaces the
  shadcn Select used for Target column with a cmdk-backed combobox.
  Substring filter, full keyboard navigation, scales to thousands of
  options. The Task radios and the rest of the Data Panel are
  unchanged.
- **Importance top-N toggle** — Plots panel now exposes a
  Show 30 / 100 / all toggle for the Importance table. Default is the
  server-side top-30 projection (uses the new `top_n` query) so the
  table fits well under the 5MB payload cap; users can opt back into
  the unbounded list per job.
- **Bulk Exclude / Include / Set type** — when the Column Settings
  filter matches one or more columns, a toolbar above the row list
  lets the user apply Exclude / Include / Set Numeric / Set
  Categorical to every filtered column in a single state update,
  collapsing N PUT-coalesce events into one.
- **Feature Weights 1k-column guard** — the Feature Weights toggle is
  disabled (with an inline explanatory message) when the workspace
  has more than 1,000 non-excluded columns. The per-feature weight
  picker is not the right interaction model at that scale; the guard
  surfaces the limit instead of silently breaking the UI.

### Backend (PR-B4 — Plot symmetric audit + Validate API enhancement)

- **Validate API now carries `severity` + `suggested_fix` (R-3.4)** —
  `POST /api/workspace/config/validate` and the inline validation in
  `PUT /api/workspace/config` now return error dicts with two new
  fields: `severity` (`"error" | "warning" | "info"`) and
  `suggested_fix` (string or `null`). Backend Pydantic errors default
  to `severity="error"` and `suggested_fix=null`; the workspace-aware
  `n_splits > n_rows` validator surfaces a concrete fix string
  (e.g. `"Set Folds (split.n_splits) to 100 or fewer."`). The legacy
  `path` and `message` fields are unchanged so older frontend builds
  continue to work.
- **Plot symmetric audit (R-3.3)** — added `docs/plot-matrix.md`, the
  single source of truth for the plot inventory across the LizyML
  adapter, the API, and the frontend. The audit caught `shap-summary`
  missing from `PLOT_LABELS` (rendered as raw kebab-case in the tab
  strip); fixed in this PR with the symmetry rule pinned in the doc.

### Backend (PR-B3 — Large CSV scaling + #383 stress tests)

- **Chunked CSV load with fail-fast memory guard (P-0098)** —
  `load_dataframe(path)` now routes CSVs above
  `CHUNKED_LOAD_THRESHOLD_BYTES = 50 MiB` through
  `pd.read_csv(chunksize=100_000)`. Between chunks it sums the deep
  memory usage and raises `FileInvalidError` as soon as the running
  total exceeds `LIZYSTUDIO_MAX_DF_MEMORY` — without waiting for
  pandas to materialise the rest of the file. Smaller files and all
  parquet files keep the existing single-shot read path. Public
  signature unchanged; only the failure timing is tightened so
  oversized uploads return a 4xx instead of OOM-crashing the worker.

### Test Infrastructure

- 14 new contract / regression tests under
  `tests/contract/test_preview_max_cols.py`,
  `tests/contract/test_importance_top_n.py`,
  `tests/contract/test_diagnostic_export.py`, and
  `tests/regression/test_reg_0361_wide_preview.py`.
- Frontend Vitest coverage for the wide-DataFrame UI: 28 cases on
  `ColumnSettingsSection` (virtualization branch + bulk toolbar),
  9 on `SearchableSelect`, 6 on the importance top-N toggle, 4 on
  the FeatureWeightsEditor 1k-column guard, and 4 bulk-handler cases
  on `useColumnOverrides`.
- 8 new cases on `tests/test_load_dataframe_chunked.py` pinning the
  fail-fast threshold + double-load prevention + parquet-passthrough
  invariants.
- 4 new cases on `tests/regression/test_reg_0027h_upload_concurrency.py`
  covering #383 (h): tempfile distinctness, no-loss tracking under
  contention, internally-consistent winner state, no 5xx surfaces.
- 6 new cases on `tests/bench/test_bench_large_dataset_memory.py`:
  3 latency benches (preview / describe / load_csv on the 100k-row
  fixture, opt-in via `--benchmark-only`) plus 3 invariants that
  enforce the memory guard contract regardless of bench mode.

## [0.3.1] - 2026-05-04

The **Stability & Refactor** release. Six weeks of post-v0.3.0 bug
fixes, internal refactors, and test infrastructure work absorbed into a
single patch release. Highlights: Workspace ConfigForm cross-hook write
race fully resolved (P-0092 single write funnel), inference plot type
hardening (Issue #355 / #373), Tailwind CSS v4 migration (#125), real
lizyml artefact fixtures with a fit→load round-trip CI gate (P-0095),
performance baseline harness (P-0094), on-disk `format_version`
migration chain (H-0081), atomic versioned JSON writes (H-0082), and
the openapi-fetch frontend client migration (H-0080).

No breaking changes for end users. Workspace state from v0.3.0
continues to load via the new migration chain. Note: model `pickle`
artefacts saved by lizyml 0.9.x are intentionally rejected on load
under the new lizyml 0.10.0 major.minor — re-fit existing jobs to
regenerate a 0.10.0 artefact.

### Added

- **Workspace write funnel (P-0092)** — `useConfigSync` is now the
  single PUT serialiser for `/config`. All four upstream writers
  (`ConfigForm` auto-reset, `useTargetSelection`, `useModelPanelData`,
  `handleApplyToFit`) route through the funnel hook with explicit
  state machine transitions. Closes the cross-hook competing-write
  race that had been patched four times since P-0086.
- **On-disk `format_version` (H-0081)** — every persisted JSON
  artefact now carries a `format_version` and is loaded through a
  migration chain. Sets up forward-compat for v0.4+ schema changes.
- **Atomic versioned JSON writer (H-0082)** — `write_versioned_json`
  uses `os.replace` for tear-resistant writes; partial-write states
  no longer corrupt persisted state across SIGKILL or power loss.
- **fit→load round-trip CI gate (P-0095, Issue #346)** — fit→artefact
  → reload integration test promoted to a required CI check, locking
  the metric-extraction shape evolution that produced #344 / #345.
  Backed by hand-captured real lizyml artefacts under
  `tests/fixtures/lizyml/<scenario>/` (4 scenarios).
- **Performance baseline harness (P-0094, Issue #27 (a))** —
  `pytest-benchmark` integrated into the test suite (`tests/bench/`),
  skipped by default (`--benchmark-skip` in addopts), surfaced via
  Nightly opt-in workflow with JSON artefact upload for future
  regression detection.
- **WebSocket terminal-message replay (P-0093, Issue #327)** — late
  subscribers now receive the cached terminal message so reconnecting
  clients converge to the correct final state without polling.
- **Workspace running-lock (Issue #279)** — `PUT/PATCH /config`
  returns 409 while a Fit/Tune job is active, preventing config
  drift mid-run. Carve-out for terminal slot holders preserves
  user undo/retune flow.
- **`/api/workspace/fit` and `/api/workspace/tune` accept optional
  `config` body (P-0086, Issue #251)** — frontend can now send the
  latest merged config in the same request, eliminating the
  PUT-then-FIT race window. Backward compatible: omitting the body
  uses the server-side persisted config as before.
- **Architecture overview docs (`docs/architecture-overview.md`)** —
  Mermaid diagrams (System Context, Container View, Module Layering,
  Job Lifecycle State Machine, 4 sequence diagrams) for new-reader
  onboarding ahead of BLUEPRINT.md.
- **Visual regression goldens for theme** (H-0078) — committed
  `__screenshots__` produced on the Nightly runner; raw Tailwind
  color guard script (B-9 Part 2 / H-0079) blocks regressions.
- **Issue #346 fixture strategy (Phases A-E)** — 4 scenarios of real
  fit_result.json / metadata.json captured, fixture-driven coverage
  added at metric / hook / component layers, contributing-guide
  section on fixtures published.

### Changed

- **`lizyml` bumped to `>=0.10.0,<0.11.0`** — picks up the
  TargetEncoder feature (lizyml H-0070 / Issue [#98](https://github.com/nbx-liz/LizyML/issues/98))
  so non-numeric classification targets (e.g. `species: str` in the
  penguins dataset) now fit successfully. `Model.predict()` returns
  predictions in the **original label dtype** (str → str), so
  `LizyMLAdapter.predict` is updated to split the multiclass 2-D
  `proba` matrix into per-class `proba_<class>` columns and propagates
  the original-label `pred` straight through to the inference
  DataFrame. Existing numeric-target jobs are unchanged.
- **Tailwind CSS v3 → v4 migration (Issue #125, PR #378)** —
  `tailwindcss@^4.2.4` with `@tailwindcss/vite` plugin; `@theme`
  block migrated; build remains on Vite. PostCSS pipeline simplified.
  Initial install requires `pnpm install --force` once for native
  binding.
- **Frontend API client migration to openapi-fetch (H-0080, C-6
  Phases 1-5)** — `apiFetch` retired across `files.ts`, `inference.ts`,
  `workspace.ts`, `jobs.ts`. `client.ts` now exports a typed
  `apiClient`; CI lint rule (`no-apifetch-guard`) blocks regressions.
- **CORS env allowlist + WS origin cache (H-0083, Issue #233/#234)** —
  CORS allowlist read from `LIZYSTUDIO_ALLOWED_ORIGINS`; WebSocket
  origin validation now caches resolved hosts.
- **Per-app `MetricsRegistry` and `ModelCache` (A-9 / H-0075,
  H-0084)** — both moved off module-globals onto
  `app.state` / `JobStore`; eliminates cross-app pollution in tests
  and embedded deployments.
- **Job persistence layout centralised in `JobStore.path_for`
  (A-10, H-0073)** — services no longer hand-construct on-disk paths.
- **`useDataPanel` split (B-5, H-0077)** — `useTargetSelection`
  extracted to remove the cross-hook write contention surface that
  P-0092 then formalised into the funnel.
- **`ModelPanel` split into hook + 3 sub-components (B-3)** — pure
  presentational components; data flow through dedicated hooks.
- **JobSummary / JobDetail / UiSchema typed at API boundary
  (C-4 / C-5a / H-0071 / H-0072)** — single source of truth from
  the FastAPI Pydantic models all the way to React props.
- **CV strategy fields auto-derived from UiSchema (C-5b)** — retires
  `CV_STRATEGY_FIELDS` / `METRICS_BY_TASK` hardcoded fallbacks.
- **WebSocket message Pydantic discriminated union (C-3, H-0069)** —
  WS payloads validated against typed schemas at both ends.
- **Sdist size 5 MB → 1.8 MB** — `[tool.hatch.build.targets.sdist]`
  added with explicit `include`/`exclude`; `frontend/`, `tests/`,
  `.github/`, BLUEPRINT.md / HISTORY.md / PLAN.md no longer
  shipped to PyPI.

### Fixed

- **Inference `shap-summary` 500 → wired through LizyMLAdapter
  dispatch (Issue #373, PR #377)** — uses `lizyml`'s built-in
  `importance_plot(kind="shap")`; previously surfaced as 500 because
  the adapter raised on the unknown plot type.
- **Inference upload-mode tempfile path (Issue #374, PR #375)** —
  `/api/inference/run` now accepts the tempfile path produced by
  the upload flow rather than rejecting it as out-of-tree.
- **Inference unknown plot type → 404 not 500 (Issue #355, PR #356)** —
  unknown plot types now return a normal 404 so the frontend can
  gate gracefully.
- **Probability histogram + distribution panel gating (Issue #370)** —
  no longer triggers a 500 when the distribution data is unavailable.
- **Load Preset replaced by menu-driven popover (Issue #369)** —
  removes the `<Select>` form-binding race that mis-applied presets.
- **DataPanel hydrates from server-persisted state on reload
  (Issue #363)** — refreshing the workspace tab no longer wipes
  the loaded data file.
- **CV strategy latched against stale cache reverts (Issue #358)** —
  user-picked `cv_strategy` is no longer overwritten by mid-flight
  cache invalidation.
- **Inference dropdown derives `#N` from `allJobs` not
  `completedJobs` (Issue #359)** — running jobs now appear in the
  dropdown with the correct ordinal.
- **`oos_std` derivation falls back to `oof_per_fold` (Issue #364)** —
  variance shows for older artefacts that lack `oof_std`.
- **Polling-storm after Tune terminal halted (Issue #339, PR #341)** —
  `useBackgroundNotification` no longer returns a fresh callback
  each render; post-terminal GETs reduced from 30 to 1.
- **Tune objective `Choice` empty + WS progress send-after-close
  (Issues #337, #338)** — empty Choice no longer crashes the Tune
  flow; WS progress writes guarded against post-close races.
- **Metrics: unwrap `raw` subtree when calibrated metrics also
  present (PR #344)** — single-source ROC curve when both raw and
  calibrated metrics exist.
- **`InferenceStore.list` skips corrupt records + pred-column guard
  (Issue #241)** — one bad record no longer breaks the listing API.
- **Workspace silent-late validation failures surfaced
  (Issues #268, #269, #270)** — the user now sees the validation
  error instead of a stuck UI.
- **`BlockedGroupKFold` payload nests `blocks/groups` (Issue #278)** —
  matches the server-side Pydantic model shape.
- **`SearchSpaceRow` button-in-button a11y violation (Issue #274)** —
  `<button>` wrapper replaced with `<div role="button">`.
- **Single-PUT task switch via `buildSyncedConfig` (Issue #272)** —
  task switching no longer fires PUT bursts that race with each other.
- **`FeatureWeightsEditor` excludes target + excluded features
  (P-0091, Issue #277)** — picker no longer shows the target column
  or already-excluded features.
- **UI schema ↔ Pydantic invariant locked (P-0087, Issues #258/#259)** —
  contract tests under `tests/contract/` lock the drift; closes the
  UI Fit 422 class.
- **Subprocess child stdout redirected to `execution.log`
  (Issue #328)** — child process logs now reach disk; previously
  swallowed by the parent.
- **WS late-subscriber replay (P-0093, Issue #327)** — see Added.
- **a11y: `aria-label` on `FeatureWeightsEditor` Switch** —
  screen-reader announces the toggle purpose.

### Deprecated

- **`apiFetch` removal (H-0080 Phase 5)** — no longer exported from
  `frontend/src/api/client.ts`. New code must use `apiClient`.
- **`CV_STRATEGY_FIELDS` / `METRICS_BY_TASK` hardcoded fallbacks** —
  retired in favour of UiSchema-driven SSOT (C-5b).

### Security

- **CORS env allowlist (H-0083)** — origins no longer hardcoded to
  development defaults; production deployments must set
  `LIZYSTUDIO_ALLOWED_ORIGINS`.
- **WebSocket origin validation cache (H-0083)** — guards against
  origin-spoof reconnect storms.
- **Atomic JSON writes (H-0082)** — partial-write states from
  SIGKILL or power loss can no longer corrupt persisted job /
  workspace state.

### Test Infrastructure

- **Real-artefact fixtures (Issue #346 Phase A)** — `tests/fixtures/
  lizyml/{binary_no_cal,binary_cal,multiclass,regression}/` ship
  hand-captured `fit_result.json` / `metadata.json` from a clean
  `lizyml` run. Fixture loaders under `tests/fixtures/_loader.py`.
- **fit→load round-trip CI gate (P-0095, Issue #346 Phase C)** — runs
  on every PR; blocks merge on metric-extraction drift.
- **`pytest-benchmark` baseline harness (P-0094, Issue #27 (a))** —
  Nightly-only by default; JSON artefact upload for trend tracking.
- **Branch protection on develop / main** — 8 required checks
  (backend 3.10 / 3.11, frontend lint / test / build, e2e
  functional, type-drift, no-apifetch-guard) enforced as of
  Issue #346 Phase C kickoff (2026-05-02).

## [0.3.0] - 2026-04-19

The **Operations & Hardening** release. Builds out the production-
readiness surface (health / metrics endpoints, CSP nonce, rate limiting
on the subprocess runner, cancellation & slot-release correctness) and
absorbs the long tail of post-v0.2.0 stabilization work: 13 security /
hardening fixes, 4 a11y passes, and an across-the-board test coverage
lift that ended with flaky-test management infrastructure in CI.

### Added

- **`/api/health` + `/api/health/ready` probes (Issue #30)** — k8s-style
  liveness / readiness endpoints. Liveness always returns 200 as long
  as the process is alive; readiness returns 503 when the JobStore
  directory is not writable.
- **`/api/metrics` Prometheus endpoint (Issue #30)** — exposes
  `jobs_total{type,status}`, `jobs_active`, process CPU / RSS, and
  `jobs_duration_seconds` histogram (buckets tuned for 0.5s – 10 min
  training jobs). Guarded by `LIZYSTUDIO_METRICS_ENABLED=false` to
  opt-out.
- **Workspace `ConfigDiffBadge` (#108)** — persistent visual indicator
  that the current config differs from the completed-job config that
  produced the visible Results, so users stop silently re-running Fit
  against stale assumptions.
- **Jobs page — Re-tune / Resume / Lineage UI (H-0067, #159)** —
  mirrors the Workspace-side Phase B affordances on the Jobs list so
  both pages can drive the full retune workflow. Shared components
  land in `components/retune/`.
- **Mobile Workspace layout (#178)** — sticky bottom-tab navigation
  (Data / Model / Results) below `md` breakpoint; desktop and tablet
  keep the 3-panel `ResizablePanelGroup` unchanged. New
  `useMediaQuery` hook backing the switch.
- **Flaky-test management (#29)** — `pytest-rerunfailures` + `flaky`
  / `quarantine` markers + non-blocking `backend-quarantine` CI job;
  Playwright `retries: 2` on CI only with `trace` / `video` retained
  on failure. Local runs stay retry-free so flakiness remains visible
  during development. Operations guide in BLUEPRINT.md §8.3.
- **Issue templates with tiering** (tech-task template, tier-aware
  fields) for triage consistency across bug / feature / refactor.
- **E2E coverage — file upload + session-restore flows (#91)** —
  `workspace-upload.spec.ts`, `session-restore.spec.ts` pinning the
  reload-mid-flow and `?job_id=` hydration contracts.
- **Nightly CI — Plotly CDN SRI check (#105)** — independent job that
  downloads the pinned Plotly bundle and verifies its SHA-384 SRI hash
  matches `services/export.py`, catching silent CDN content drift.

### Fixed

- **Subprocess cancellation race chain (#150 / #151 / #152 / #153)** —
  four interlocking subprocess-runner correctness fixes:
  - `#150`: drain child stderr concurrently to prevent a pipe-full
    deadlock where the parent's `proc.wait()` blocks forever after
    the child has already exited.
  - `#151`: bound the WebSocket progress queue and preserve terminal
    messages so a slow consumer cannot block the producer, and a
    `finished` / `failed` event is always delivered even under
    backpressure.
  - `#152` / `#153`: propagate cancel to the child subprocess
    (SIGTERM then SIGKILL after a grace window) and ensure the
    parent's `try / finally` still runs on SIGTERM so the active
    slot is always released.
- **Slot-release correctness (`7644057`, `c5f0f84`, `948251e`,
  `2e4e2ef`)** — `release active slot from subprocess paths`,
  `reconcile subprocess job state on cancel and abnormal exit`,
  `atomic create-and-claim to avoid orphan failed jobs`, and
  `emit failed-metric on workspace slot-claim failures` (#154).
  Invariant: the active slot is released on completion OR cancel OR
  abnormal exit OR crash, and `jobs_total{status=failed}` records
  every terminal-failure path.
- **Workspace reset during an active job (H-0063)** — `POST
  /workspace/reset` now synchronously cancels the active job and
  releases its slot, so a reset between E2E tests leaves the
  JobStore in a clean state without the earlier afterEach
  baseline-diff workaround.
- **Cancel/delete race (`23061e2`)** — harden the cancel path against
  transient `FileNotFoundError` during concurrent delete.
- **AUC direction bug (v0.2.0 follow-up: no new occurrences)** — the
  v0.2.0 defense-in-depth layers held; no regressions detected in
  this cycle's test additions.
- **Target-selection validation thrash (#107)** — eliminate transient
  "partial config PUT" race when the user changes the target column;
  consolidate syncKey construction into a shared helper so UI and
  backend see the same snapshot.
- **Empty `?job_id=` query-param (`c65a0c4`)** — normalize to `null`
  so ResultsPanel does not try to render an empty-string job id.
- **Job URL hydration (#101)** — Workspace now hydrates `currentJobId`
  from `?job_id=<id>` on mount and re-hydrates when the URL param
  changes (Jobs-page → Workspace deep link).
- **Inference R² on constant target (#156)** — returns NaN with a
  clear note instead of a divide-by-zero exception.
- **Security — path validation case-insensitivity (#155)** — switch to
  `Path.is_relative_to` so `/TMP/X` no longer escapes a `/tmp/`
  allow-list on case-insensitive filesystems.
- **Security — files API info disclosure (#157)** — stop echoing the
  server-resolved path on rejected file requests.
- **Security — deserialization + report output hardening
  (`56e3349`)** — narrow pickle-loader surface, reject absolute paths
  in report export targets, strip session tokens from rendered
  artifact filenames.
- **CSP nonce in HTML reports (#104)** — replace `'unsafe-inline'`
  with per-report CSP nonces so Plotly-generated reports no longer
  widen the app's content-security policy.
- **Plotly CDN SRI pinning (#92)** — exported reports ship with a
  pinned `sha384-...` SRI hash (verified nightly by the new workflow
  above).
- **A11y — color contrast + scrollable-region focusable (#90, #167,
  #168, #170)** — four separate passes: `bg-green-600 → 700`
  (3.29:1 → 4.5:1), `text-destructive → text-red-700/400` on outline
  buttons (3.76:1 → 4.5:1+), `--lzs-accent` / `--sidebar-primary`
  lightness drops to 50% / 42% for AA on white, keyboard-accessible
  scroll wrappers on each Workspace panel (axe
  `scrollable-region-focusable`), button-name / aria-valid-attr-value
  cleanup.
- **Vitest jsdom → happy-dom migration (#111)** — ~3× faster test
  runs and closer alignment with the actual browser surface used by
  Vite.
- **PR #141 regressions (`879c05e`)** — seven follow-up fixes in the
  target-selection / tier-4 refactor batch surfaced by CR.

### Changed

- **File splits (no behavior change):**
  - `backends/lizyml/adapter.py` → Mixin modules (#117) —
    `adapter_fit.py`, `adapter_tune.py`, `adapter_retune.py`,
    `adapter_inference.py` composed via a slim `LizyMLAdapter` class.
  - `frontend/src/hooks/useDataPanel.ts` → focused hooks (#88) —
    split into `useDataLoad`, `useColumnOverrides`, `useDataPanel`
    that reference the new hooks.
  - `services/retune_subprocess.py` consolidation (#118) — shared
    orchestrator replaces the two nearly-duplicated call paths in
    `training.py` and `training_retune.py`.
- **`tsconfig.json` redesign (#165)** — Vite standard dual-tsconfig
  (root `references`-only / `tsconfig.app.json` / `tsconfig.node.json`
  with `composite: true`), drop deprecated `baseUrl`, extend `include`
  to cover `tests/e2e/**` and config files so CI `tsc` now type-checks
  the full frontend surface. `vite.config.ts` switches to
  `vite-tsconfig-paths` plugin; `vitest.config.ts` keeps the explicit
  alias to avoid a Vitest 4 worker-teardown timeout on Node 18.
- **`ux: promote Re-Tune / Resume / Export Code buttons` (#121)** —
  upgrade from `variant="outline"` to `default` so the primary next
  action on a completed job is visually primary, matching the rest
  of the Jobs page footer.
- **BLUEPRINT.md sync (#158)** — Protocol / Jobs API / Directory /
  CSP / testing sections re-aligned with v0.2.0+ implementation;
  no spec drift outstanding at release time.
- **Config internal key stripping (#115)** — `tuning.optuna` and
  `tune_result` sections scrub internal-only fields on save so API
  consumers and exported YAML never leak implementation details.
- **`fast-deep-equal` replaces `JSON.stringify` deep-equal (#129)** —
  measurable reduction in render thrash on the Model panel.
- **Frontend `engines.node >= 20` (#122)** — aligns with CI and Vite 6
  requirements; adds `frontend/README.md` declaring the contract.
- **Storybook 8 → 10 migration** — plus test-runner and
  `vitest-istanbul` coverage integration.
- **Dependabot groups + auto-merge workflow** — active on main branch
  (Issue #26 / activated post-merge of #82).

### Internal

- **Test infrastructure overhaul** — 13 under-tested frontend modules
  raised above 80% coverage (#130); `*_coverage.py` sidecar test
  files merged into primary test files (#89); WS backpressure / API
  5xx branches now covered (#162 / #163); NullableNumberField +
  useConfigSync coverage added (#160 / #161); cross-parent retune
  race guarded and asserted (#116).
- **`as-implemented` architecture + coupling analysis** (`1288d96`)
  documents every module's dependency surface, producing the
  coupling-refactor roadmap tracked in `docs/coupling-analysis.md`.
- **`chore(gitignore): untrack analysis/`** — removes a directory of
  generated analysis artifacts from the repo.
- **Subprocess runner — tail-read progress file** (`3588819`) instead
  of re-parsing the whole file per tick; bounded memory regardless
  of run length.

### Known issues

- **`session-restore.spec.ts:32`** has a sub-second race between
  job-completion and the backend's post-hook write to
  `ws.current_job_id`. Surfaces intermittently on CI; auto-retried
  under the new flaky-test management (#29) and the UI fallback via
  `?job_id=` URL param is unaffected. Root-cause fix deferred.
- **`visual/theme-regression.spec.ts:51 "dark mode jobs page"`**
  visual golden is sensitive to accumulated Jobs state under
  `/tmp/e2e_jobs/`. Confirmed pre-existing on `develop`; not a
  regression introduced by this release.

### Acceptance gates

- Backend: 1074 pytest passed, mypy clean, ruff clean, coverage ≥ 80%
- Frontend: 1480 vitest passed, build success, biome 0 errors
- E2E: 96 chromium / 91 chromium-tablet / 90 chromium-mobile passing
  (intentional mobile skips for 3-panel-only tests + 1 pre-existing
  session-restore flaky + Jobs-state-dependent visual flakies) —
  retries are now handled by the flaky-test infra.

## [0.2.0] - 2026-04-14

The Re-tune Dashboard release. Adds a full Phase A + Phase B re-tune
workflow on top of the existing Workspace, plus a CRITICAL fix for AUC
direction handling that affected every default tune run.

### Added
- **Re-tune Dashboard Phase A (H-0061)** — multi-round re-tune within a
  single tune job: Round History table, Convergence Signal panel,
  Boundary Detail, Search Space Evolution panel, Apply to Fit shortcut.
- **Re-tune Dashboard Phase B (H-0062)** — incremental checkpoint
  persistence + Job lineage + Re-tune (+N trials) and Resume actions:
  - `LizyMLAdapter.save_checkpoint` / `load_checkpoint` via cloudpickle
    with atomic temp+rename and a `model_meta.json` sidecar capturing
    lizyml / lightgbm / optuna versions and a pickle schema version.
  - Synchronous pickle pre-flight check (`PICKLE_PREFLIGHT_FAILED`) and
    version compatibility check (`PICKLE_INCOMPATIBLE`) before any
    background work runs.
  - `Job.parent_job_id`, `child_job_ids`, lineage tree and cascade delete
    semantics.
  - Per-parent exclusive Re-tune lock with `PARENT_LOCKED` (409) so two
    concurrent re-tunes on the same parent cannot race the checkpoint.
  - New endpoints: `POST /api/jobs/{id}/retune`, `POST /api/jobs/{id}/resume`,
    `GET /api/jobs/{id}/lineage`, `DELETE /api/jobs/{id}?cascade=bool`.
  - Frontend `RetuneActionButton`, `ResumeActionButton`, `JobLineageTree`,
    Lineage panel wired into `ResultsCompletedView`.
  - Multi-generation chains allowed (A → B → C → ...) — grandchild
    re-tune is supported by design (Decision flip 2026-04-14).

### Fixed
- **CRITICAL: AUC was being optimized as low-is-better.** The default
  workspace inject path hardcoded `direction: minimize` and the
  `_prepare_tune_config` auto-resolver was guarded by `"direction" not
  in params`, so any fresh tune with the default AUC metric ran with
  the wrong direction and produced meaningless `best_params`. The fix
  is defense-in-depth across five layers: drop the hardcoded direction,
  switch the resolver to "always reconcile with metric", add a
  defensive frontend useEffect, add backend + E2E regression tests, and
  document the bug + cleanup steps in HISTORY.md. Existing binary+auc
  tune jobs persisted with `direction: minimize` should be deleted
  manually (their `best_params` are inverted).
- **Resume from checkpoint failed with "Cannot resume tuning: no
  previous tune() call".** lizyml only assigns `self._study` at the end
  of `Model.tune()`'s body, so per-trial bridge saves persisted models
  with `_study=None`. Added an explicit final `save_checkpoint` after
  the tune loop completes.
- **Re-tune was 8x slower than fresh tune.** `start_retune_async` did
  not honor `openmp_detect.should_use_subprocess()`, so the daemon
  thread bound OpenMP's pool to itself. Now dispatches through the
  subprocess runner like `start_fit_async` / `start_tune_async`.
- **Re-tune Running view appeared to start from 0.** The bridge's
  `accumulated_trials` was reset on every call. It is now seeded from
  the parent's `_tuning_result.trials` so the chart and table show the
  full history continuously.
- **Stale `objective` / `metric` after switching task.** ConfigForm
  resets `objective` and `metric` on task change when the current value
  is incompatible. Backend mirrors via `_task_params_compat_errors` so
  API-direct callers and old config files are also rejected.
- **Concurrency hardening (deep-review C1/H1/H2/M1/M2):** atomic
  `JobStore.rebind_parent_lock` replaces the release+acquire race;
  subprocess cancel escape via `proc.terminate` + bounded `proc.wait`;
  shared `_mark_retune_child_failed` helper avoids orphan-pending
  children; isinstance guards in `_task_params_compat_errors` /
  `_strip_internal_keys`; partial metric mismatch policy flipped from
  "all invalid" to "any invalid"; narrowed broad `except Exception` on
  the final save; corrupted `model_meta.json` returns 400
  `PICKLE_INCOMPATIBLE` instead of 500.
- **Learning curve metric filter** sourced from real `eval_history`
  instead of `config.model.params.metric`, so calibration / feval-only
  metrics show up correctly. Filter is reset on job switch and
  surfaces fetch errors instead of silently masking them.

### Changed
- **File splits (H-0062 cleanup, no behavior change):**
  - `backends/lizyml.py` (1033 lines) → `backends/lizyml/` package
    (`pickle_compat.py` + `serialization.py` + `config_compat.py` +
    `adapter.py` + `__init__.py`).
  - `services/training.py` (826 lines) → `training.py` (548) +
    `training_retune.py` (345).
  - `api/jobs.py` (766 lines) → `jobs.py` (467) + `api/retune.py` (328).
  - All splits keep the public import surface unchanged via re-exports.
- **`_prepare_tune_config` always reconciles `direction`** with the
  optimization metric instead of only filling in when missing. The
  previous "preserve user override" contract is dropped — metric is
  the single source of truth.
- E2E test fixtures no longer hardcode `direction: minimize`; auto
  resolution is exercised end-to-end and asserted.

### Acceptance gates
- Backend: 949 pytest passed, mypy clean, ruff clean, coverage 97%
- Frontend: 1270 vitest passed, build success, biome 0 errors
- E2E: 33 cases recognised in `retune-flow.spec.ts` (including 5 new
  scenarios for cancel, parent lock, pickle incompatibility, and
  lineage UI)

## [0.1.2] - 2026-04-10

### Fixed
- Align parameter defaults between backend and frontend
- Fix Jobs page plot rendering issues
- Add `inner_valid` filtering for cross-validation results

### Changed
- Harden CI version safety with multi-layer protection

## [0.1.1] - 2026-04-08

### Added
- Literal types to Pydantic response models for stricter API contracts
- pytest unit/integration markers for selective test execution
- Page-level ErrorBoundary for graceful frontend error handling
- Vitest coverage thresholds raised to 80/70/75/80

### Fixed
- Inference target detection and export browse button
- ModelPanel coverage gaps

### Changed
- Split 7 large frontend components into smaller modules
- Split `lizyml_ui_schema` into dedicated `constants` and `metrics` modules
- Align BLUEPRINT and HISTORY with implementation (H-0055–H-0060)

## [0.1.0] - 2026-04-07

### Added
- **Workspace** — single-page iterative workflow: data setup → model config → fit → results
- **Jobs** — lifecycle management, result browsing, model export for fit/tune runs
- **Inference** — apply trained models to new data with optional SHAP explanations
- JSON-Schema-driven config forms (Pydantic → JSON Schema → dynamic UI)
- BackendAdapter architecture for pluggable ML backends
- LizyML adapter (LightGBM + scikit-learn via LizyML)
- Real-time training progress via WebSocket
- Job persistence to disk (survives server restarts)
- CV fold preview, column statistics, value distribution bars
- BlockedGroupKFold 2-axis editor
- Tune tab with search space configuration and default range population
- Feature importance with kind selection (split, gain, SHAP)
- Learning curve plots with fold filtering
- KPI cards on Jobs detail page
- Config edit lock during training
- Export model artifacts and standalone Python code
- CSP security headers
- OpenMP daemon thread degradation detection
- DataFrame memory limit checks
- CI pipeline (GitHub Actions): Ruff, mypy, pytest, Biome, Vitest
- PyPI publishing via `gh-action-pypi-publish`

[Unreleased]: https://github.com/nbx-liz/LizyStudio/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/nbx-liz/LizyStudio/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/nbx-liz/LizyStudio/compare/v0.1.2...v0.2.0
[0.1.2]: https://github.com/nbx-liz/LizyStudio/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/nbx-liz/LizyStudio/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/nbx-liz/LizyStudio/releases/tag/v0.1.0
