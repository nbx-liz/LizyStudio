/**
 * P-0131: the module mocks behind the tests of an operation that replaces the
 * whole config. `vi.mock` stays in the test files; each factory calls one of
 * the functions here. This file must not import the page or anything else that
 * loads a mocked module.
 */
import { useRef } from "react";
import { vi } from "vitest";
import type { JobDetail, TuneResult, ValidationEntry } from "@/api/types";
import { useWorkspaceLockState } from "@/hooks/workspaceLockContext";
import { makeJob } from "./helpers";
import { validationProblem } from "./problemDetails";
import { workspaceApi as api, copy, server } from "./workspaceServer";

export type Config = Record<string, unknown>;
export type Outcome = "saved" | "refused" | "locked" | "offline";

/** The objectives a task offers. */
export const OBJECTIVES: Record<string, string[]> = {
  binary: ["binary", "cross_entropy"],
  multiclass: ["softmax", "ova"],
  regression: ["regression", "huber"],
};

const initial = () => ({
  results: {} as Record<string, unknown>,
  locked: true,
  /** The job whose best params are applied. */
  applied: null as Config | null,
  past: null as Config | null,
  future: null as Config | null,
  /** The content of the file the user chooses for an import. */
  file: null as Config | null,
  /** `locked`: another tab starts a job, which goes on after the refusal. */
  outcome: "saved" as Outcome,
  /** Turns a written config into the stored view the server answers with. */
  stored: (config: Config): Config => ({
    ...config,
    model: {
      ...(config.model as Config),
      params: {
        ...(config.model as { params: Config }).params,
        num_leaves: 77,
      },
    },
  }),
  /** While set, a config read answers with the config as it was asked. */
  slowRead: null as Promise<void> | null,
  /** The same for a read of the Tune tab's snapshot. */
  slowSnapshot: null as Promise<void> | null,
  /** While set, such a read fails once it is answered. */
  snapshotFails: false,
  /** While set, the UI schema has not arrived. */
  slowSchema: null as Promise<void> | null,
  /** While set, the answer of a saved write is on its way. */
  slowAnswer: null as Promise<void> | null,
  /** The task the server suggests for a target. */
  suggested: {} as Record<string, string>,
  snapshotReads: 0,
  /** The evaluation metrics of a task, and those the server suggests for a
   * Tune. */
  evalMetrics: {
    binary: ["auc", "logloss", "precision_at_k"],
    multiclass: ["auc", "logloss", "f1"],
    regression: ["rmse", "mae", "r2"],
  } as Record<string, string[]>,
  tuneDefaults: { binary: ["logloss"], regression: ["r2"] } as Record<
    string,
    string[]
  >,
  /** Answers a read of the fold preview; there is none by default. */
  foldPreview: null as (() => Promise<unknown>) | null,
  /** What the validation that follows a saved edit says about a config. */
  warnings: (_config: Config): unknown[] => [],
  uploads: [] as string[],
});

export const page = initial();

export function resetPage() {
  Object.assign(page, initial());
}

/** As the server: `null` switches Tune off, no key keeps what there is. */
function withTuning(sent: Config, before: Config): Config {
  const { tuning, ...rest } = sent;
  const kept = "tuning" in sent ? tuning : before.tuning;
  return kept === null || kept === undefined ? rest : { ...rest, tuning: kept };
}

async function answer(
  write: () => Promise<{
    config: unknown;
    validation_errors: ValidationEntry[];
  }>,
) {
  const before = server.config;
  if (page.outcome === "locked") server.rival = true;
  const id = server.contentsId;
  const saved = await write();
  if (server.contentsId !== id) return saved;
  if (page.outcome !== "saved") {
    server.config = before;
    throw page.outcome === "refused"
      ? validationProblem()
      : new Error("offline");
  }
  server.config = page.stored(withTuning(saved.config as Config, before));
  const config = copy(server.config);
  await page.slowAnswer;
  return { config, validation_errors: saved.validation_errors };
}

const textOf = (file: File) =>
  new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = () => reject(reader.error);
    reader.readAsText(file);
  });

export const workspaceMock = () => ({
  ...api,
  fetchConfig: async () => {
    const slow = page.slowRead;
    if (slow === null) return api.fetchConfig();
    const asked = copy(server.config);
    server.configReads += 1;
    await slow;
    return asked;
  },
  updateConfig: (body: Config, options?: { shown?: string }) =>
    answer(() => api.updateConfig(body, options)),
  uploadConfig: (file: File, shown?: string) => {
    page.uploads.push(file.name);
    return answer(async () => {
      server.imported = JSON.parse(await textOf(file)) as Config;
      return api.uploadConfig(file, shown);
    });
  },
  fetchTuningSnapshot: async () => {
    page.snapshotReads += 1;
    const { task, tuning } = copy(server.config) as {
      task: string;
      tuning?: { optuna?: { space?: Config } };
    };
    await page.slowSnapshot;
    if (page.snapshotFails) throw new Error("offline");
    return {
      tuning_effective: {
        user_set_paths: Object.keys(tuning?.optuna?.space ?? {}).map(
          (name) => `space.${name}`,
        ),
      },
      tuning_defaults: { evaluation_metrics: page.tuneDefaults[task] ?? [] },
      tuning_overrides: {},
    };
  },
  fetchSplitPreview: () =>
    page.foldPreview ? page.foldPreview() : api.fetchSplitPreview(),
  validateConfig: async (config: Config) => ({
    errors: page.warnings(config),
  }),
  fetchColumns: async (target?: string) => {
    const all = await api.fetchColumns();
    return {
      ...all,
      suggested_task: page.suggested[target ?? ""] ?? all.suggested_task,
      columns: all.columns.filter((column) => column.name !== target),
    };
  },
  fetchConfigSchema: async () => ({
    type: "object",
    properties: {
      model: { type: "object", properties: {} },
      training: { type: "object", properties: {} },
      evaluation: { type: "object" },
    },
  }),
  fetchUiSchema: async () => {
    const schema = await api.fetchUiSchema();
    await page.slowSchema;
    const metrics = (native: string[]) => ({ native, feval: [] });
    return {
      ...schema,
      option_sets: {
        objective: OBJECTIVES,
        metric: {
          binary: metrics(["auc", "binary_error"]),
          multiclass: metrics(["multi_logloss"]),
          regression: metrics(["rmse", "mape"]),
        },
        eval_metric: page.evalMetrics,
      },
      parameter_hints: [
        { key: "objective", kind: "objective", label: "Objective" },
        { key: "metric", kind: "metric", label: "Metric" },
        { key: "num_leaves", kind: "integer", label: "Leaves" },
      ],
      search_space_catalog: [
        {
          key: "learning_rate",
          title: "Learning rate",
          paramType: "number",
          modes: ["fixed", "range"],
          default_mode: "range",
          default_range: { low: 0.001, high: 0.9, log: true },
        },
        {
          key: "inner_valid",
          title: "Inner validation",
          paramType: "string",
          modes: ["fixed", "choice"],
          default_mode: "fixed",
        },
      ],
      additional_params: ["min_child_weight"],
      special_search_space_fields: { inner_valid: "inner_valid_picker" },
      inner_valid_options: ["holdout", "group_holdout"],
      capabilities: {
        ...schema.capabilities,
        cv_strategies: [
          "kfold",
          "stratified_kfold",
          "group_kfold",
          "group_time_series",
          "blocked_group_kfold",
        ],
        cv_strategy_fields: {
          kfold: ["n_splits", "random_state", "shuffle"],
          stratified_kfold: ["n_splits", "random_state"],
          group_kfold: ["n_splits", "group_col"],
          group_time_series: ["n_splits", "time_col", "group_col", "gap"],
        },
      },
    };
  },
});

export const toastMock = (): Record<string, unknown> => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
});

export const resizableMock = () => {
  const Panel = ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  );
  return {
    ResizablePanelGroup: Panel,
    ResizablePanel: Panel,
    ResizableHandle: () => null,
  };
};

/** The history of a page that has saved three configs and undone one. */
export const historyMock = ({
  useConfigHistory,
}: typeof import("@/hooks/useConfigHistory")) => ({
  useConfigHistory: () => {
    const history = useConfigHistory();
    const seeded = useRef(false);
    if (!seeded.current && page.past && page.future) {
      seeded.current = true;
      history.push(page.past);
      history.push({ config_version: 1, name: "the current one" });
      history.push(page.future);
      history.undo();
    }
    return history;
  },
});

const round = {
  best_score_before: 0.8,
  best_score_after: 0.8,
  expanded_dims: [],
};

/** The real section with both of its Apply to Fit buttons. */
export const resultsPanelMock = async () => {
  const { TuneTrialsSection } = await import(
    "@/components/workspace/TuneTrialsSection"
  );
  return {
    ResultsPanel: (props: Record<string, unknown>) => {
      page.results = props;
      page.locked = useWorkspaceLockState().configLocked;
      if (page.applied === null) return null;
      return (
        <TuneTrialsSection
          tuneResult={
            {
              best_params: { learning_rate: 0.05 },
              best_score: 0.8,
              trials: [],
              rounds: [
                { ...round, round: 1 },
                { ...round, round: 2 },
              ],
            } as unknown as TuneResult
          }
          tuningPlot={undefined}
          job={makeJob({ job_type: "tune", config: page.applied }) as JobDetail}
          onApplyToFit={props.onApplyToFit as (c: Config) => void}
        />
      );
    },
  };
};
