/**
 * P-0129: a small in-memory server for tests of the whole Workspace page.
 *
 * It refuses writes and launches while `active` is set, as the backend does,
 * and records each of them in `sent`, so "nothing is sent" is counted at the
 * API client. `hold(call)` keeps the answers of one call back, so a test
 * decides what happens in between.
 */
import type { JobDetail, ValidationEntry } from "@/api/types";
import type { WorkspaceStatus } from "@/api/workspace";
import { makeJob } from "./helpers";
import {
  validationProblem,
  workspaceLockedProblem,
  workspaceReplacedProblem,
} from "./problemDetails";

type Config = Record<string, unknown>;
type Holder = { job_id: string; status: string } | null;

export const copy = <T>(value: T): T => JSON.parse(JSON.stringify(value)) as T;

export const CONFIG = {
  config_version: 1,
  task: "binary",
  data: { path: "/data.csv", target: "y" },
  features: { exclude: ["c"], categorical: ["b"] },
  split: { method: "kfold", n_splits: 5, shuffle: true },
  model: { name: "lgbm", params: { objective: "binary", metric: ["auc"] } },
  evaluation: { metrics: ["auc"] },
  training: { early_stopping: { inner_valid: { method: "holdout" } } },
};

export const RUNNING = { job_id: "job_other", status: "running" };
export const PAUSED = { job_id: "job_other", status: "paused" };

const tuneResult = {
  best_params: { learning_rate: 0.05 },
  best_score: 0.8765,
  metric_name: "auc",
  trials: [],
  rounds: null,
  boundary_report: null,
};

/** The jobs the page can show; `job_other` holds the workspace. */
const jobs = (): Record<string, JobDetail> => ({
  job_tuned: makeJob({
    job_id: "job_tuned",
    job_type: "tune",
    config: copy(CONFIG),
    tune_result: tuneResult as unknown as JobDetail["tune_result"],
  }),
  job_failed: makeJob({
    job_id: "job_failed",
    job_type: "tune",
    status: "failed",
    error: "boom",
    config: copy(CONFIG),
  }),
  job_other: makeJob({
    job_id: "job_other",
    status: "running",
    completed_at: null,
    config: copy(CONFIG),
  }),
});

let contentsSerial = 0;
const newContentsId = () => `contents-${++contentsSerial}`;

const initial = () => ({
  contentsId: newContentsId(),
  refitRunning: false,
  statusReads: 0,
  currentJobId: null as string | null,
  launchJobId: "job_mine",
  config: copy(CONFIG) as Config,
  active: null as Holder,
  hasData: true,
  /** The loaded data. */
  file: "data.csv",
  dataPath: "/data.csv",
  firstCell: 1,
  columns: ["a", "b", "c", "period", "y"],
  columnsFail: false,
  /** The config of the next import, when it is another one. */
  imported: null as Config | null,
  importWarnings: [] as ValidationEntry[],
  /** Values of every column, as the server lists them: strings, cut off. */
  values: ["p1", "p2", "p3"],
  status: "ok" as "ok" | "fails" | "never",
  /** Every write and launch, in order. */
  sent: [] as Array<{ call: string; body?: unknown }>,
  named: [] as Array<{ call: string; shown: string | null }>,
  loadErrorAfterSave: false,
  resumeError: null as string | null,
  configReads: 0,
  configReadsToFail: 0,
  refusal: null as ValidationEntry[] | null,
  afterRefusal: null as Config | null,
  /** Another tab starts a job right before the next write arrives. */
  rival: false,
  cancelFails: false,
  cancels: 0,
  jobs: jobs(),
});

export const server = initial();

export function replaceContents(
  options: {
    path?: string | null;
    config?: Config;
    columns?: string[];
    firstCell?: number;
  } = {},
) {
  server.contentsId = newContentsId();
  if (options.path !== undefined) {
    server.hasData = options.path !== null;
    server.dataPath = options.path ?? "";
    server.file = server.dataPath.split("/").at(-1) ?? "";
  }
  if (options.config) server.config = copy(options.config);
  if (options.columns) server.columns = [...options.columns];
  if (options.firstCell !== undefined) server.firstCell = options.firstCell;
  return server.contentsId;
}

const gates = new Map<string, Promise<void>>();

export function resetServer() {
  Object.assign(server, initial());
  gates.clear();
}

/** Keep back every answer of `call` until the returned function is called. */
export function hold(call: string): () => void {
  let open: () => void = () => {};
  const gate = new Promise<void>((resolve) => {
    open = resolve;
  });
  gates.set(call, gate);
  return () => {
    if (gates.get(call) === gate) gates.delete(call);
    open();
  };
}

const send = async (call: string, body?: unknown, shown?: string) => {
  server.sent.push({ call, body: body && copy(body) });
  server.named.push({ call, shown: shown ?? null });
  await gates.get(call);
  if (server.rival) {
    server.rival = false;
    server.active = RUNNING;
  }
  if (server.active) throw workspaceLockedProblem();
  if (shown !== undefined && shown !== server.contentsId) {
    throw workspaceReplacedProblem();
  }
};

const start = (job_id: string, job_type: "fit" | "tune") => {
  server.active = { job_id, status: "running" };
  server.currentJobId = job_id;
  server.jobs[job_id] = makeJob({
    job_id,
    job_type,
    status: "running",
    completed_at: null,
  });
  return { job_id };
};

const launch =
  (call: "fit" | "tune") =>
  async (body?: Record<string, unknown>, shown?: string) => {
    await send(call, body, shown);
    if (body) server.config = copy(body);
    if (server.refusal !== null) {
      if (server.afterRefusal !== null) {
        server.config = copy(server.afterRefusal);
      }
      throw validationProblem(server.refusal);
    }
    const answer = start(server.launchJobId, call);
    await gates.get(`${call} answer`);
    return answer;
  };

const continueTune = (call: string) => async (jobId: string, body: unknown) => {
  await send(call, body);
  if (call === "resume" && server.resumeError)
    throw new Error(server.resumeError);
  return { ...start("job_child", "tune"), parent_job_id: jobId };
};

const column = (name: string) => ({
  name,
  dtype: "float64",
  unique_count: 10,
  suggested_type: "numeric",
  suggested_excluded: false,
  exclude_reason: null,
});

const loaded = async (path: string) => {
  const contents_id = replaceContents({ path });
  const answer = {
    contents_id,
    data_ref: { filename: server.file, path, shape: [50, 5] },
  };
  await gates.get("load answer");
  if (server.loadErrorAfterSave) throw new Error("Connection lost");
  return answer;
};

export const workspaceApi = {
  fetchWorkspaceStatus: async (): Promise<WorkspaceStatus> => {
    server.statusReads += 1;
    if (server.status === "never") return new Promise(() => {});
    if (server.status === "fails") throw new Error("offline");
    await gates.get("status");
    const answer: WorkspaceStatus = copy({
      has_data: server.hasData,
      has_config: true,
      has_result: false,
      contents_id: server.contentsId,
      refit_running: server.refitRunning,
      data_ref: server.hasData
        ? { filename: server.file, path: server.dataPath, shape: [50, 5] }
        : null,
      current_job_id: server.currentJobId,
      active_job: server.active as WorkspaceStatus["active_job"],
      files_root: "/",
    });
    await gates.get("status answer");
    return answer;
  },
  fetchConfig: async () => {
    server.configReads += 1;
    if (server.configReadsToFail > 0) {
      server.configReadsToFail -= 1;
      throw new Error("offline");
    }
    await gates.get("GET /config");
    const answer = copy(server.config);
    await gates.get("config answer");
    return answer;
  },
  fetchConfigDefaults: async () => copy(CONFIG),
  updateConfig: async (body: Config, options?: { shown?: string }) => {
    await send("PUT /config", body, options?.shown);
    server.config = copy(body);
    await gates.get("write answer");
    return { config: copy(body), validation_errors: [] };
  },
  uploadConfig: async (_file: File, shown?: string) => {
    await send("import", undefined, shown);
    if (server.imported) server.config = copy(server.imported);
    const config = copy(server.config);
    const validation_errors = copy(server.importWarnings);
    await gates.get("import answer");
    return { config, validation_errors };
  },
  loadDataFromPath: async (path: string) => {
    server.sent.push({ call: "load", body: path });
    if (server.active?.status === "running") throw workspaceLockedProblem();
    await gates.get("load");
    return loaded(path);
  },
  uploadData: async () => {
    server.sent.push({ call: "upload" });
    if (server.active?.status === "running") throw workspaceLockedProblem();
    await gates.get("upload");
    return loaded("/new.csv");
  },
  runFit: launch("fit"),
  runTune: launch("tune"),
  fetchPreview: async () => {
    const answer = { columns: ["a"], data: [{ a: server.firstCell }] };
    const gate = gates.get("preview");
    if (gate) await gate;
    return answer;
  },
  fetchColumns: async () => {
    const columns = server.columns; // as asked, however late the answer
    await gates.get("columns");
    if (server.columnsFail) throw new Error("no columns");
    return {
      target: null,
      suggested_task: null,
      columns: columns.map(column),
    };
  },
  fetchColumnStats: async (name: string) => ({
    name,
    dtype: "object",
    unique_count: 3,
    total_count: 50,
    null_count: 0,
    value_counts: server.values.map((value) => ({ value, count: 10 })),
  }),
  fetchSplitPreview: async () => {
    throw new Error("no preview");
  },
  fetchConfigSchema: async () => ({
    type: "object",
    properties: { evaluation: { type: "object" } },
  }),
  fetchBackends: async () => [{ name: "lizyml", version: "0" }],
  fetchUiSchema: async () => ({
    sections: [],
    option_sets: {
      objective: { binary: ["binary"] },
      metric: { binary: { native: ["auc"], feval: [] } },
      eval_metric: { binary: ["auc", "logloss"] },
    },
    parameter_hints: [],
    search_space_catalog: [],
    step_map: {},
    conditional_visibility: {},
    inner_valid_options: ["holdout"],
    capabilities: {
      cv_strategies: ["kfold", "blocked_group_kfold"],
      cv_strategy_fields: { kfold: ["n_splits", "random_state", "shuffle"] },
      tune: { allow_empty_space: true },
    },
  }),
  fetchTuningSnapshot: async () => ({
    tuning_effective: { user_set_paths: [] },
    tuning_defaults: { evaluation_metrics: [] },
    tuning_overrides: {},
  }),
  validateConfig: async () => ({ errors: [] }),
  getConfigDownloadUrl: () => "/api/workspace/config/download",
};

export const jobsApi = {
  fetchJob: async (id: string) => copy(server.jobs[id]),
  fetchJobs: async () => copy(Object.values(server.jobs)),
  fetchJobLineage: async (id: string) => {
    const node = (job_id: string, children: unknown[] = []) => ({
      job_id,
      job_type: "tune",
      status: server.jobs[job_id].status,
      created_at: "2026-01-01T00:00:00Z",
      children,
    });
    return { tree: node(id, id === "job_tuned" ? [node("job_failed")] : []) };
  },
  fetchJobPlots: async () => [],
  fetchJobPlot: async () => null,
  fetchJobImportance: async () => null,
  fetchJobImportanceKinds: async () => [],
  fetchJobLearningCurveMetrics: async () => [],
  fetchJobSplitSummary: async () => [],
  fetchJobLog: async () => ({ log: "" }),
  retuneJob: continueTune("re-tune"),
  resumeJob: continueTune("resume"),
  cancelJob: async () => {
    server.cancels += 1;
    if (server.cancelFails) throw new Error("no connection");
    server.active = null;
    return { status: "cancelled" };
  },
};

export const filesApi = {
  fetchDirectory: async () => ({
    path: "/files",
    parent: null,
    entries: [{ name: "other.csv", type: "file", size: 1 }],
  }),
};
