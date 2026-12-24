/**
 * P-0131: after an operation that replaces the whole config, both panels, the
 * stored config and the next launch mean the same settings.
 *
 * The page runs with its real Data and Model panels and its real write funnel
 * against the in-memory server, which records every write, upload and launch.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRef } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { queryKeys } from "@/api/queryKeys";
import type { JobDetail, TuneResult } from "@/api/types";
import { TooltipProvider } from "@/components/ui/tooltip";
import { TuneTrialsSection } from "@/components/workspace/TuneTrialsSection";
import { useWorkspaceLockState } from "@/hooks/workspaceLockContext";
import { makeJob } from "@/test/helpers";
import {
  validationProblem,
  workspaceLockedProblem,
} from "@/test/problemDetails";
import {
  CONFIG,
  copy,
  hold,
  resetServer,
  server,
} from "@/test/workspaceServer";
import { WorkspacePage } from "./WorkspacePage";

type Config = Record<string, unknown>;
type Outcome = "saved" | "refused" | "locked" | "offline";

const { page } = vi.hoisted(() => ({
  page: {
    results: {} as Record<string, unknown>,
    locked: true,
    /** The job whose best params are applied. */
    applied: null as Record<string, unknown> | null,
    past: null as Record<string, unknown> | null,
    future: null as Record<string, unknown> | null,
    outcome: "saved" as string,
    /** Turns a written config into the stored view the server answers with. */
    stored: (config: Record<string, unknown>) => config,
    /** While set, a config read answers with the config as it was asked. */
    slowRead: null as Promise<void> | null,
    uploads: [] as string[],
  },
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));

vi.mock("@/api/workspace", async () => {
  const { workspaceApi: api, server: state } = await import(
    "@/test/workspaceServer"
  );
  const failure = () => {
    if (page.outcome === "refused") return validationProblem();
    if (page.outcome === "locked") return workspaceLockedProblem();
    return new Error("offline");
  };
  const answer = async (send: () => Promise<{ config: unknown }>) => {
    const before = state.config;
    const saved = await send();
    if (page.outcome !== "saved") {
      state.config = before;
      throw failure();
    }
    state.config = page.stored(saved.config as Record<string, unknown>);
    return { config: structuredClone(state.config), validation_errors: [] };
  };
  return {
    ...api,
    fetchConfig: async () => {
      const slow = page.slowRead;
      if (slow === null) return api.fetchConfig();
      const asked = structuredClone(state.config);
      state.configReads += 1;
      await slow;
      return asked;
    },
    updateConfig: (body: Record<string, unknown>) =>
      answer(() => api.updateConfig(body)),
    uploadConfig: (file: File) => {
      page.uploads.push(file.name);
      return answer(api.uploadConfig);
    },
    fetchColumns: async (target?: string) => {
      const all = await api.fetchColumns();
      return {
        ...all,
        columns: all.columns.filter((column) => column.name !== target),
      };
    },
    fetchConfigSchema: async () => ({
      type: "object",
      properties: {
        model: { type: "object", properties: {} },
        evaluation: { type: "object" },
      },
    }),
    fetchUiSchema: async () => {
      const schema = await api.fetchUiSchema();
      const metrics = (native: string[]) => ({ native, feval: [] });
      return {
        ...schema,
        option_sets: {
          objective: {
            binary: ["binary", "cross_entropy"],
            multiclass: ["softmax", "ova"],
            regression: ["regression", "huber"],
          },
          metric: {
            binary: metrics(["auc", "binary_error"]),
            multiclass: metrics(["multi_logloss"]),
            regression: metrics(["rmse", "mape"]),
          },
          eval_metric: {
            binary: ["auc", "logloss", "precision_at_k"],
            multiclass: ["auc", "logloss", "f1"],
            regression: ["rmse", "mae", "r2"],
          },
        },
        parameter_hints: [
          { key: "objective", kind: "objective", label: "Objective" },
          { key: "metric", kind: "metric", label: "Metric" },
          { key: "num_leaves", kind: "integer", label: "Leaves" },
        ],
        inner_valid_options: ["holdout", "group_holdout"],
        capabilities: {
          ...schema.capabilities,
          cv_strategies: ["kfold", "stratified_kfold", "blocked_group_kfold"],
          cv_strategy_fields: {
            kfold: ["n_splits", "random_state", "shuffle"],
            stratified_kfold: ["n_splits", "random_state"],
          },
        },
      };
    },
  };
});
vi.mock("@/api/files", async () => {
  return (await import("@/test/workspaceServer")).filesApi;
});

vi.mock("@/components/ui/resizable", () => ({
  ResizablePanelGroup: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  ResizablePanel: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  ResizableHandle: () => null,
}));

/** The history of a page that has saved three configs and undone one. */
vi.mock("@/hooks/useConfigHistory", async (original) => {
  const { useConfigHistory } =
    await original<typeof import("@/hooks/useConfigHistory")>();
  return {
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
  };
});

vi.mock("@/components/workspace/PlotlyChart", () => ({
  PlotlyChart: () => null,
}));

const round = {
  best_score_before: 0.8,
  best_score_after: 0.8,
  expanded_dims: [],
};

/** The real section with both of its Apply to Fit buttons. */
vi.mock("@/components/workspace/ResultsPanel", () => ({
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
}));

const KFOLD3 = { method: "kfold", n_splits: 3, shuffle: true };
/** `inner_valid` as the Tune tab wants it, so opening that tab writes nothing. */
const BASE = {
  ...copy(CONFIG),
  model: {
    name: "lgbm",
    params: { objective: "binary", metric: ["auc"], inner_valid: "holdout" },
  },
};
const REGRESSION = {
  ...copy(BASE),
  task: "regression",
  model: {
    name: "lgbm",
    params: { objective: "huber", metric: ["mape"], inner_valid: "holdout" },
  },
  evaluation: { metrics: ["mae"] },
};
const TARGETS = {
  "task only": REGRESSION,
  "split only": { ...copy(BASE), split: KFOLD3 },
  both: { ...copy(REGRESSION), split: KFOLD3 },
};

const OPERATIONS = [
  "Load Preset",
  "Undo",
  "Redo",
  "Import",
  "Apply to Fit",
] as const;
type Operation = (typeof OPERATIONS)[number];

let queryClient: QueryClient;
let mobile = false;

const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 60));
  });
const sent = (call: string) => server.sent.filter((s) => s.call === call);
const puts = () => sent("PUT /config").map((s) => s.body as Config);
const button = (name: string | RegExp) => screen.getByRole("button", { name });

function mountPage() {
  return render(
    <QueryClientProvider client={queryClient}>
      <TooltipProvider>
        <MemoryRouter initialEntries={["/"]}>
          <WorkspacePage />
        </MemoryRouter>
      </TooltipProvider>
    </QueryClientProvider>,
  );
}

/** Open the page on `base`, every one of the five able to lead to `next`. */
async function openPage(next: Config, base: Config = BASE) {
  server.config = copy(base);
  const { data: _data, features: _features, ...preset } = copy(next);
  localStorage.setItem(
    "lizystudio-config-presets",
    JSON.stringify([{ name: "p", config: preset, createdAt: "2026-01-01" }]),
  );
  page.past = copy(next);
  page.future = copy(next);
  server.imported = copy(next);
  page.applied = copy(next);
  const view = mountPage();
  // On mobile only the Data tab is mounted, so the results cannot tell.
  await waitFor(() =>
    mobile
      ? expect(
          screen.getByRole("combobox", { name: "Target column" }),
        ).toBeEnabled()
      : expect(page.locked).toBe(false),
  );
  await settle();
  server.sent = [];
  return view;
}

const importFile = () =>
  document.querySelector('input[type="file"][accept*="yaml"]') as Element;

/** Start an operation the way a user does. */
async function perform(operation: Operation) {
  if (operation === "Import") {
    fireEvent.change(importFile(), {
      target: { files: [new File(["a: 1"], "chosen.yaml")] },
    });
  } else if (operation === "Load Preset") {
    fireEvent.click(button("Load preset"));
    const item = screen.queryByRole("menuitem", { name: "p" });
    if (item) fireEvent.click(item);
  } else {
    fireEvent.click(button(operation));
  }
  await settle();
}

/** What an operation that leads to `next` sends from `current`. */
function expectedBody(operation: Operation, next: Config, current: Config) {
  if (operation === "Load Preset") {
    const { data, features } = current;
    return { ...next, data, features, tuning: null };
  }
  if (operation === "Apply to Fit") {
    const model = next.model as { params: Config };
    return {
      ...next,
      model: { ...model, params: { ...model.params, learning_rate: 0.05 } },
      training: {
        early_stopping: {
          inner_valid: { method: "holdout" },
          inner_valid_explicit: false,
        },
      },
    };
  }
  return { ...next, tuning: null };
}

const checked = (options: HTMLElement[], attribute: string) =>
  options
    .filter((option) => option.getAttribute(attribute) === "true")
    .map((option) => option.textContent);
const choiceAmong = (option: string) => {
  const group = screen
    .getAllByRole("radiogroup")
    .find((g) => within(g).queryByRole("radio", { name: option }));
  return group
    ? checked(within(group).getAllByRole("radio"), "aria-checked")
    : [];
};
const chips = (index: number) => {
  const groups = document.querySelectorAll<HTMLElement>(
    '[data-testid="config-form-area"] .lzs-chip-group',
  );
  return checked(within(groups[index]).getAllByRole("button"), "aria-pressed");
};
const folds = () => screen.getByRole("textbox", { name: "Folds" });
const excluded = () =>
  screen
    .getAllByTestId(/^column-row-/)
    .filter((row) => {
      const box = within(row).getByRole("checkbox");
      return box.getAttribute("aria-checked") === "true";
    })
    .map((row) => row.getAttribute("aria-label"));
const columnNames = () =>
  screen
    .getAllByTestId(/^column-row-/)
    .map((row) => row.getAttribute("aria-label"));

/** What the open panels show. */
const shown = () => ({
  target: screen.getByRole("combobox", { name: "Target column" }).textContent,
  task: choiceAmong("multiclass"),
  folds: (folds() as HTMLInputElement).value,
  excluded: excluded(),
  objective: [...choiceAmong("huber"), ...choiceAmong("cross_entropy")],
  metric: chips(0),
  evaluation: chips(1),
  leaves: (screen.getByLabelText("Leaves") as HTMLInputElement).value,
});

const nameOf = (entry: unknown) =>
  typeof entry === "string" ? entry : Object.keys(entry as object)[0];
/** The same, as `config` says it. */
// biome-ignore lint/suspicious/noExplicitAny: any stored config
const means = (config: any) => ({
  target: config.data.target,
  task: [config.task],
  folds: String(config.split.n_splits),
  excluded: config.features.exclude,
  objective: [config.model.params.objective],
  metric: config.model.params.metric,
  evaluation: config.evaluation.metrics.map(nameOf),
  leaves: String(config.model.params.num_leaves),
});

/** The parts of a config the Data Panel can overwrite, and those of the form. */
const meaning = (config: unknown) => {
  const { task, data, features, split, model, evaluation } = config as Config;
  return { task, data, features, split, model, evaluation };
};

async function setFolds(value: string) {
  fireEvent.change(folds(), { target: { value } });
  fireEvent.blur(folds());
  await settle();
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  resetServer();
  mobile = false;
  Object.assign(page, {
    locked: true,
    applied: null,
    past: null,
    future: null,
    outcome: "saved",
    stored: (config: Config) => ({
      ...config,
      model: {
        ...(config.model as Config),
        params: {
          ...(config.model as { params: Config }).params,
          num_leaves: 77,
        },
      },
    }),
    slowRead: null,
    uploads: [],
  });
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    value: () => ({
      matches: mobile,
      addEventListener: () => {},
      removeEventListener: () => {},
    }),
  });
});

afterEach(() => {
  cleanup();
  queryClient.clear();
});

describe.each(OPERATIONS)("%s", (operation) => {
  it.each(Object.entries(TARGETS))(
    "that changes %s: sends one request, and the page shows the answer",
    async (_what, next) => {
      await openPage(next);
      const reads = server.configReads;

      await perform(operation);

      expect(server.sent).toHaveLength(1);
      if (operation === "Import") {
        expect(sent("import")).toHaveLength(1);
        expect(page.uploads).toEqual(["chosen.yaml"]);
      } else {
        expect(puts()).toEqual([expectedBody(operation, next, BASE)]);
      }
      expect(server.configReads).toBe(reads);
      expect(shown()).toEqual(means(server.config));
      expect(shown()).toMatchObject({ leaves: "77" });
    },
  );

  it.each(["Fit", "Tune"] as const)(
    "is what the next %s is launched with",
    async (launch) => {
      await openPage(TARGETS.both);
      await perform(operation);
      const stored = copy(server.config);
      if (launch === "Tune") {
        await userEvent.click(screen.getByRole("tab", { name: "Tune" }));
        await settle();
      }
      await userEvent.click(button(launch));
      await settle();
      const launches = sent(launch.toLowerCase());
      expect(launches).toHaveLength(1);
      expect(meaning(launches[0].body)).toEqual(meaning(stored));
      expect(server.sent).toHaveLength(2);
    },
  );

  it("is what the next edit is saved on", async () => {
    await openPage(TARGETS.both);
    await perform(operation);
    const stored = copy(server.config);
    expect(stored).toMatchObject({ task: "regression", split: KFOLD3 });
    server.sent = [];
    await setFolds("8");
    expect(server.sent).toHaveLength(1);
    expect(meaning(puts()[0])).toEqual({
      ...meaning(stored),
      split: { ...KFOLD3, n_splits: 8 },
    });
  });

  it.each(["Fit", "Tune"] as const)(
    "a %s pressed during its write starts afterwards, with the answer",
    async (launch) => {
      await openPage(TARGETS.both);
      if (launch === "Tune") {
        await userEvent.click(screen.getByRole("tab", { name: "Tune" }));
        await settle();
      }
      const release = hold(operation === "Import" ? "import" : "PUT /config");
      await perform(operation);
      await userEvent.click(button(launch));
      await settle();
      expect(server.sent).toHaveLength(1);
      release();
      await settle();
      const launches = sent(launch.toLowerCase());
      expect(launches).toHaveLength(1);
      expect(meaning(launches[0].body)).toEqual(meaning(server.config));
      expect(server.config).toMatchObject({ task: "regression" });
      expect(server.sent).toHaveLength(2);
    },
  );

  it("a Tune tab opened during its write corrects the new config only", async () => {
    // The Tune tab fills in a missing `inner_valid`.
    const next = copy(TARGETS.both);
    const { inner_valid: _removed, ...params } = next.model.params;
    await openPage({ ...next, model: { ...next.model, params } }, CONFIG);
    const release = hold(operation === "Import" ? "import" : "PUT /config");
    await perform(operation);
    await userEvent.click(screen.getByRole("tab", { name: "Tune" }));
    await settle();
    expect(server.sent).toHaveLength(1);
    release();
    await settle();
    // Apply to Fit goes to the Fit tab, where nothing is missing.
    const corrections = puts().slice(operation === "Import" ? 0 : 1);
    expect(corrections).toHaveLength(operation === "Apply to Fit" ? 0 : 1);
    for (const correction of corrections) {
      expect(correction).toMatchObject({
        task: "regression",
        split: KFOLD3,
        model: { params: { objective: "huber", inner_valid: "holdout" } },
      });
    }
  });

  it("keeps a path that was typed but not loaded", async () => {
    await openPage(TARGETS.both);
    fireEvent.click(screen.getByText("Path"));
    const field = screen.getByPlaceholderText("/path/to/data.csv");
    fireEvent.change(field, { target: { value: "/typed.csv" } });
    await perform(operation);
    expect(shown()).toEqual(means(server.config));
    expect(shown()).toMatchObject({ task: ["regression"], folds: "3" });
    expect(field).toHaveValue("/typed.csv");
  });

  it.each(["before it started", "during its write"])(
    "an old config read %s does not come back",
    async (when) => {
      await openPage(TARGETS.both);
      let answerRead = () => {};
      const read = async () => {
        page.slowRead = new Promise((resolve) => {
          answerRead = resolve;
        });
        await act(async () => {
          void queryClient.invalidateQueries({ queryKey: queryKeys.config() });
        });
        page.slowRead = null;
      };
      if (when === "before it started") await read();
      const release = hold(operation === "Import" ? "import" : "PUT /config");
      await perform(operation);
      if (when === "during its write") await read();
      release();
      await settle();
      const stored = copy(server.config);
      await act(async () => answerRead());
      await settle();
      expect(shown()).toEqual(means(stored));
      expect(server.config).toEqual(stored);
      expect(server.sent).toHaveLength(1);
    },
  );

  it.each<Outcome>(["saved", "refused", "locked", "offline"])(
    "overlaps no other operation and no input; its write is %s",
    async (outcome) => {
      await openPage(TARGETS.both);
      page.outcome = outcome;
      const release = hold(operation === "Import" ? "import" : "PUT /config");
      await perform(operation);
      expect(server.sent).toHaveLength(1);

      const apply = [button("Apply to Fit"), button(/apply best params/i)];
      const controls = () => [
        button("Load preset"),
        button("Import YAML"),
        ...apply,
        folds(),
        screen.getByRole("combobox", { name: "Target column" }),
        screen.getByRole("radio", { name: "multiclass" }),
        within(screen.getByTestId("column-row-a")).getByRole("checkbox"),
        screen.getByPlaceholderText("/path/to/data.csv"),
        screen.getByLabelText("Leaves"),
      ];
      for (const control of controls()) expect(control).toBeDisabled();
      expect(button("Undo")).toBeDisabled();
      expect(button("Redo")).toBeDisabled();
      for (const other of OPERATIONS) await perform(other);
      for (const again of apply) fireEvent.click(again);
      await act(async () =>
        (page.results.onApplyToFit as (c: Config) => Promise<void>)(BASE),
      );
      fireEvent.click(screen.getByRole("radio", { name: "multiclass" }));
      const leaves = screen.getByLabelText("Leaves");
      fireEvent.change(leaves, { target: { value: "99" } });
      fireEvent.blur(leaves);
      // A file chosen in a dialog that was opened before the write.
      fireEvent.click(screen.getByText("Upload"));
      fireEvent.change(
        document.querySelector('input[accept=".csv,.parquet"]') as Element,
        { target: { files: [new File(["a"], "new.csv")] } },
      );
      fireEvent.click(screen.getByText("Path"));
      await settle();
      expect(server.sent).toHaveLength(1);

      release();
      await waitFor(() => expect(button("Import YAML")).toBeEnabled());
      await settle();
      expect(server.sent).toHaveLength(1);
      for (const control of controls()) expect(control).toBeEnabled();
      const expected = outcome === "saved" ? TARGETS.both : BASE;
      expect(server.config).toMatchObject({ task: expected.task });
      expect(queryClient.getQueryData(queryKeys.config())).toEqual(
        server.config,
      );
      expect(shown()).toMatchObject({
        task: [expected.task],
        folds: String(expected.split.n_splits),
      });
    },
  );

  it.each([
    {
      change: "a Data Panel change",
      gate: "GET /config",
      make: () => setFolds("8"),
      body: { task: "binary", split: { n_splits: 8 } },
    },
    {
      change: "a target choice",
      gate: "columns",
      make: async () => {
        fireEvent.click(
          screen.getByRole("combobox", { name: "Target column" }),
        );
        fireEvent.click(await screen.findByRole("option", { name: "a" }));
        await settle();
      },
      body: { task: "binary", data: { target: "a" } },
    },
  ])("is refused while $change is about to be written", async (pending) => {
    await openPage(TARGETS.both);
    const release = hold(pending.gate);
    await pending.make();
    expect(server.sent).toEqual([]);
    await perform(operation);
    if (operation === "Apply to Fit") {
      fireEvent.click(button(/apply best params/i));
    }
    expect(server.sent).toEqual([]);
    release();
    await settle();
    expect(server.sent).toHaveLength(1);
    expect(puts()[0]).toMatchObject(pending.body);
  });
});

describe("a form tab opened during the write", () => {
  const openTab = async (name: string) => {
    await userEvent.click(screen.getByRole("tab", { name }));
    await settle();
  };

  it("the Fit form does not correct the config that is being replaced", async () => {
    await openPage(TARGETS.both);
    await openTab("Tune");
    // The Fit form would correct this objective at once.
    const broken = copy(BASE);
    broken.model.params.objective = "huber";
    server.config = broken;
    await act(async () => {
      queryClient.setQueryData(queryKeys.config(), copy(broken));
    });
    const release = hold("import");
    await perform("Import");
    await openTab("Fit");
    expect(server.sent).toHaveLength(1);
    release();
    await settle();
    expect(server.sent).toHaveLength(1);
    expect(shown()).toEqual(means(server.config));
  });

  it("the Tune form corrects the kept config after a refusal", async () => {
    await openPage(TARGETS.both, CONFIG);
    page.outcome = "refused";
    const release = hold("PUT /config");
    await perform("Load Preset");
    await openTab("Tune");
    expect(puts()).toHaveLength(1);
    release();
    await settle();
    expect(puts()).toHaveLength(2);
    expect(puts()[1]).toMatchObject({
      task: "binary",
      model: { params: { objective: "binary", inner_valid: "holdout" } },
    });
  });
});

describe("what a preset leaves alone", () => {
  it("the column settings stay, also over a reload", async () => {
    const { unmount } = await openPage(BASE);
    const row = (name: string) =>
      within(screen.getByTestId(`column-row-${name}`));
    fireEvent.click(row("a").getByRole("checkbox"));
    fireEvent.click(row("period").getByRole("button", { name: "Cat" }));
    await settle();
    const { features } = server.config;
    expect(features).toEqual({
      exclude: ["a", "c"],
      categorical: ["b", "period"],
    });
    server.sent = [];

    await perform("Load Preset");
    expect(puts()).toHaveLength(1);
    expect(server.config.features).toEqual(features);

    unmount();
    queryClient.clear();
    mountPage();
    await waitFor(() => expect(page.locked).toBe(false));
    await settle();
    expect(excluded()).toEqual(["a", "c"]);
    expect(row("period").getByRole("button", { name: "Cat" })).toHaveAttribute(
      "data-variant",
      "default",
    );
    expect(server.config.features).toEqual(features);
  });
});

describe("another target", () => {
  it.each(["Undo", "Redo", "Import", "Apply to Fit"] as const)(
    "%s to a config with another target lists every other column",
    async (operation) => {
      const next = copy(BASE);
      next.data.target = "a";
      next.features.exclude = ["c"];
      await openPage(next);
      await perform(operation);
      expect(server.sent).toHaveLength(1);
      expect(shown()).toEqual(means(server.config));
      expect(columnNames()).toEqual(["b", "c", "period", "y"]);
    },
  );

  it("an undo brings back the target, and lists the other one as a column", async () => {
    await openPage(BASE);
    fireEvent.click(screen.getByRole("combobox", { name: "Target column" }));
    fireEvent.click(await screen.findByRole("option", { name: "a" }));
    await settle();
    expect(columnNames()).toEqual(["b", "c", "period", "y"]);
    server.sent = [];

    await perform("Undo");
    expect(server.sent).toHaveLength(1);
    expect(shown()).toEqual(means(server.config));
    expect(columnNames()).toEqual(["a", "b", "c", "period"]);
  });
});

describe("the evaluation metrics of a loaded config", () => {
  const ALL = ["auc", "logloss", "precision_at_k"];
  it.each([
    {
      name: "a usable subset with parameters is kept",
      from: REGRESSION,
      metrics: ["auc", { precision_at_k: { k: 7 } }],
      saved: ["auc", { precision_at_k: { k: 7 } }],
      writes: 1,
    },
    {
      name: "an unusable one is replaced once",
      from: REGRESSION,
      metrics: ["auc", "mae"],
      saved: ALL,
      writes: 2,
    },
    {
      name: "an empty list is filled once",
      from: REGRESSION,
      metrics: [],
      saved: ALL,
      writes: 2,
    },
    {
      name: "with the same task nothing is chosen again",
      from: BASE,
      metrics: ["auc", "mae"],
      saved: ["auc", "mae"],
      writes: 1,
    },
  ])("$name", async ({ from, metrics, saved, writes }) => {
    await openPage({ ...BASE, evaluation: { metrics } }, from);
    await perform("Load Preset");
    await settle();
    expect(puts()).toHaveLength(writes);
    expect(server.config).toMatchObject({
      task: "binary",
      evaluation: { metrics: saved },
      model: { params: { objective: "binary" } },
    });
  });
});

describe("a blocked split on the same column", () => {
  const blocked = (cutoffs: string[], mode: string, stratify: boolean) => ({
    ...copy(BASE),
    split: {
      method: "blocked_group_kfold",
      blocks: {
        col: "period",
        cutoffs,
        mode,
        train_window: mode === "sliding" ? 2 : null,
      },
      groups: { col: "a", n_splits: 4, stratify },
    },
  });

  it("takes over cutoffs, mode and stratify", async () => {
    await openPage(
      blocked(["p1", "p3"], "sliding", true),
      blocked(["p3"], "expanding", false),
    );
    await perform("Load Preset");
    expect(server.sent).toHaveLength(1);
    expect(screen.getByTestId("cutoff-p1")).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("radio", { name: "Sliding" })).toBeChecked();
    const stored = copy(server.config);
    await userEvent.click(button("Fit"));
    await settle();
    expect(sent("fit")).toHaveLength(1);
    expect(meaning(sent("fit")[0].body)).toEqual(meaning(stored));
  });
});

describe("after a change the server refused", () => {
  it("a preset with another method and task is shown", async () => {
    await openPage(TARGETS.both);
    page.outcome = "refused";
    fireEvent.click(screen.getByRole("radio", { name: /^stratified/i }));
    await settle();
    expect(puts()).toHaveLength(1);
    page.outcome = "saved";
    // Within the two seconds in which the refused choice is protected.
    await perform("Load Preset");
    expect(puts()).toHaveLength(2);
    expect(shown()).toEqual(means(server.config));
    expect(shown()).toMatchObject({ task: ["regression"], folds: "3" });
    expect(screen.getByRole("radio", { name: /^k-?fold$/i })).toBeChecked();
  });

  it("a preset equal to the stored config brings its task back", async () => {
    // Stored with Tune off, as after an earlier preset.
    const stored = { ...copy(BASE), tuning: null };
    await openPage(stored, stored);
    page.outcome = "refused";
    fireEvent.click(screen.getByRole("radio", { name: "regression" }));
    await settle();
    expect(choiceAmong("multiclass")).toEqual(["regression"]);
    page.outcome = "saved";
    server.sent = [];

    await perform("Load Preset");
    expect(server.sent).toEqual([]);
    expect(choiceAmong("multiclass")).toEqual(["binary"]);
    await userEvent.click(button("Fit"));
    await settle();
    expect(server.sent).toEqual([
      { call: "fit", body: expect.objectContaining({ task: "binary" }) },
    ]);
  });
});

describe("where the Data Panel cannot follow at once", () => {
  it("on mobile the page takes over the task, and Fit uses the stored config", async () => {
    mobile = true;
    await openPage(REGRESSION);
    await userEvent.click(screen.getByRole("tab", { name: "Model" }));
    await settle();
    await perform("Load Preset");
    expect(puts()).toHaveLength(1);
    expect(choiceAmong("huber")).toEqual(["huber"]);
    const fit = screen.getAllByRole("button", { name: "Fit" });
    await userEvent.click(fit[0]);
    await settle();
    expect(server.sent.slice(1)).toEqual([{ call: "fit", body: undefined }]);
    expect(server.config).toMatchObject({ task: "regression" });
  });

  it("data that is still being shown gets the replaced config", async () => {
    // Another tab loads the data; this page hears of it on its next status.
    server.hasData = false;
    await openPage(TARGETS.both);
    server.hasData = true;
    const release = hold("columns");
    await act(async () => {
      void queryClient.refetchQueries({
        queryKey: queryKeys.workspaceStatus(),
      });
    });
    await settle();
    await perform("Import");
    release();
    await settle();
    expect(shown()).toEqual(means(server.config));
    expect(shown()).toMatchObject({ task: ["regression"], folds: "3" });
    expect(server.sent).toEqual([{ call: "import", body: undefined }]);
  });
});
