/**
 * P-0131: the Workspace page as the tests of an operation that replaces the
 * whole config use it: open it, start one of the five operations, and read
 * what the open panels show.
 *
 * The page runs with its real Data and Model panels and its real write funnel
 * against the in-memory server, which records every write, upload and launch.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  type RenderResult,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, vi } from "vitest";
import { queryKeys } from "@/api/queryKeys";
import { TooltipProvider } from "@/components/ui/tooltip";
import { CV_STRATEGY_LABELS } from "@/components/workspace/constants";
import { WorkspacePage } from "@/pages/WorkspacePage";
import { waitForWorkspace } from "./helpers";
import { type Config, OBJECTIVES, page, resetPage } from "./replacementMocks";
import { CONFIG, copy, resetServer, server } from "./workspaceServer";

export const KFOLD3 = { method: "kfold", n_splits: 3, shuffle: true };
/** `inner_valid` as the Tune tab wants it, so opening that tab writes nothing. */
export const BASE = {
  ...copy(CONFIG),
  model: {
    name: "lgbm",
    params: { objective: "binary", metric: ["auc"], inner_valid: "holdout" },
  },
};
/** Tune settings with a value for each of their controls. */
export const TUNING = {
  optuna: {
    params: { n_trials: 10 },
    space: {
      learning_rate: { type: "float", low: 0.01, high: 0.1, log: true },
    },
  },
  evaluation: { metrics: ["auc", "logloss"] },
};
export const REGRESSION = {
  ...copy(BASE),
  task: "regression",
  model: {
    name: "lgbm",
    params: { objective: "huber", metric: ["mape"], inner_valid: "holdout" },
  },
  evaluation: { metrics: ["mae"] },
};
/** Another task and another split. */
export const BOTH = { ...copy(REGRESSION), split: KFOLD3 };

export const OPERATIONS = [
  "Load Preset",
  "Undo",
  "Redo",
  "Import",
  "Apply to Fit",
] as const;
export type Operation = (typeof OPERATIONS)[number];

const env = { client: new QueryClient(), mobile: false };
export const queryClient = () => env.client;
export const useMobile = () => {
  env.mobile = true;
};

/** Start every test of the file from a fresh page and server. */
export function freshPageForEachTest() {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    resetServer();
    resetPage();
    env.mobile = false;
    env.client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      value: () => ({
        matches: env.mobile,
        addEventListener: () => {},
        removeEventListener: () => {},
      }),
    });
  });
  afterEach(() => {
    cleanup();
    env.client.clear();
  });
}

export const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 60));
  });
export const sent = (call: string) =>
  server.sent.filter((s) => s.call === call);
export const puts = () => sent("PUT /config").map((s) => s.body as Config);
export const button = (name: string | RegExp) =>
  screen.getByRole("button", { name });
/** What holds the answer of an operation back. */
export const callOf = (operation: Operation) =>
  operation === "Import" ? "import" : "PUT /config";

export function mountPage(): RenderResult {
  return render(
    <QueryClientProvider client={env.client}>
      <TooltipProvider>
        <MemoryRouter initialEntries={["/"]}>
          <WorkspacePage />
        </MemoryRouter>
      </TooltipProvider>
    </QueryClientProvider>,
  );
}

/** A real Workspace on the same cache across route and URL changes. */
export function mountWorkspaceRoutes(url = "/"): RenderResult {
  return render(
    <QueryClientProvider client={env.client}>
      <TooltipProvider>
        <MemoryRouter initialEntries={[url]}>
          <Link to="/">Workspace</Link>
          <Link to="/jobs">Jobs</Link>
          <Link to="/?job_id=job_tuned">Earlier Tune</Link>
          <Link to="/?job_id=job_failed">Failed Tune</Link>
          <Routes>
            <Route path="/" element={<WorkspacePage />} />
            <Route path="/jobs" element={<h1>Jobs page</h1>} />
          </Routes>
        </MemoryRouter>
      </TooltipProvider>
    </QueryClientProvider>,
  );
}

/** Open the page on `base`, every one of the five able to lead to `next`. */
export async function openPage(
  next: Config,
  base: Config = BASE,
): Promise<RenderResult> {
  server.config = copy(base);
  const { data: _data, features: _features, ...preset } = copy(next);
  localStorage.setItem(
    "lizystudio-config-presets",
    JSON.stringify([{ name: "p", config: preset, createdAt: "2026-01-01" }]),
  );
  page.past = copy(next);
  page.future = copy(next);
  page.file = copy(next);
  page.applied = copy(next);
  const view = mountPage();
  await waitForWorkspace();
  // On mobile only the Data tab is mounted, so the results cannot tell.
  await waitFor(() =>
    env.mobile
      ? expect(
          screen.getByRole("combobox", { name: "Target column" }),
        ).toBeEnabled()
      : expect(page.locked).toBe(false),
  );
  await settle();
  server.sent = [];
  return view;
}

export async function openTab(name: "Fit" | "Tune") {
  await userEvent.click(screen.getByRole("tab", { name }));
  await settle();
}

/** The job that holds the Workspace ends, and the page hears of it. */
export async function endLock() {
  server.active = null;
  await act(async () => (page.results.onJobDone as () => void)());
  await waitFor(() => expect(page.locked).toBe(false));
  await settle();
}

const importFile = () =>
  document.querySelector('input[type="file"][accept*="yaml"]') as Element;

/** Start an operation the way a user does. */
export async function perform(operation: Operation) {
  if (operation === "Import") {
    const chosen = new File([JSON.stringify(page.file)], "chosen.yaml");
    fireEvent.change(importFile(), { target: { files: [chosen] } });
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
export function expectedBody(
  operation: Operation,
  next: Config,
  current: Config,
) {
  const { tuning = null, ...rest } = next;
  if (operation === "Load Preset") {
    const { data, features } = current;
    return { ...rest, data, features, tuning };
  }
  if (operation === "Apply to Fit") {
    const model = next.model as { params: Config };
    const { early_stopping } = next.training as { early_stopping: Config };
    return {
      ...rest,
      model: { ...model, params: { ...model.params, learning_rate: 0.05 } },
      training: {
        early_stopping: { ...early_stopping, inner_valid_explicit: false },
      },
    };
  }
  return { ...rest, tuning };
}

const checked = (options: HTMLElement[], attribute: string) =>
  options
    .filter((option) => option.getAttribute(attribute) === "true")
    .map((option) => option.textContent);
/** The radios of the group that offers `option`. */
const radiosAmong = (option: string | RegExp) => {
  const group = screen
    .getAllByRole("radiogroup")
    .find((g) => within(g).queryAllByRole("radio", { name: option }).length);
  return group ? within(group).getAllByRole("radio") : [];
};
/** The choice in the radio group that offers `option`. */
export const choiceAmong = (option: string | RegExp) =>
  checked(radiosAmong(option), "aria-checked");
/** Everything that group offers. */
export const optionsAmong = (option: string | RegExp) =>
  radiosAmong(option).map((radio) => radio.textContent);
/** One objective of each task whose name no other choice has. */
export const OBJECTIVE = /^(cross_entropy|ova|huber)$/;
const chips = (index: number) => {
  const groups = document.querySelectorAll<HTMLElement>(
    '[data-testid="config-form-area"] .lzs-chip-group',
  );
  return checked(within(groups[index]).getAllByRole("button"), "aria-pressed");
};
/** The box below or beside a label that is not tied to it. */
const boxIn = (row?: HTMLElement | null) =>
  row ? within(row).queryByRole("textbox") : null;
const boxOf = (label: string) =>
  boxIn(screen.queryByText(label)?.parentElement);
const typedIn = (box: HTMLElement | null) =>
  (box as HTMLInputElement | null)?.value ?? null;
const textOf = (role: string, name: string) =>
  screen.queryByRole(role, { name })?.textContent ?? null;

/** The number of splits; a blocked split has its own box. */
export const folds = () =>
  screen.queryByRole("textbox", { name: "Folds" }) ??
  (boxOf("Splits") as HTMLElement);
const columnRows = () => screen.getAllByTestId(/^column-row-/);
const nameOfRow = (row: HTMLElement) => row.getAttribute("aria-label");
export const excluded = () =>
  columnRows()
    .filter((row) => {
      const box = within(row).getByRole("checkbox");
      return box.getAttribute("aria-checked") === "true";
    })
    .map(nameOfRow);
export const columnNames = () => columnRows().map(nameOfRow);
const categorical = () =>
  columnRows()
    .map((row) => within(row).getByRole("button", { name: "Cat" }))
    .filter((cat) => !cat.hasAttribute("disabled"))
    .filter((cat) => cat.getAttribute("data-variant") === "default")
    .map((cat) => nameOfRow(cat.closest("[aria-label]") as HTMLElement));

/** What the Data Panel and the Fit form show. */
export const shown = () => ({
  target: textOf("combobox", "Target column"),
  task: choiceAmong("multiclass"),
  method: choiceAmong("KFold"),
  folds: typedIn(folds()),
  gap: typedIn(boxOf("Gap")),
  group: textOf("combobox", "Group column"),
  time: textOf("combobox", "Time column") ?? textOf("combobox", "Block column"),
  cutoffs: checked(screen.queryAllByTestId(/^cutoff-p/), "aria-pressed").map(
    (chip) => chip?.slice(0, 2),
  ),
  blockMode: choiceAmong("Sliding"),
  trainWindow: typedIn(boxOf("Train Window")),
  excluded: excluded(),
  categorical: categorical(),
  objective: choiceAmong(OBJECTIVE),
  objectives: optionsAmong(OBJECTIVE),
  metric: chips(0),
  evaluation: chips(1),
  precisionK: typedIn(
    document.querySelector<HTMLElement>("#cond-param-precision_at_k"),
  ),
  leaves: typedIn(screen.getByLabelText("Leaves")),
  innerValid: textOf("combobox", "Inner validation method"),
  innerRatio: typedIn(screen.queryByLabelText("Inner Valid Ratio")),
  calibration: textOf("combobox", "Calibration method"),
  // The label shares its element with a note.
  calibrationFolds: typedIn(
    boxIn(screen.queryByText("n_splits")?.parentElement?.parentElement),
  ),
});

const nameOf = (entry: unknown) =>
  typeof entry === "string" ? entry : Object.keys(entry as object)[0];
const text = (value: unknown) =>
  value === undefined || value === null ? null : String(value);

// biome-ignore lint/suspicious/noExplicitAny: entries with or without parameters
const precisionK = (metrics: any[]) =>
  text(metrics.find((m) => m.precision_at_k)?.precision_at_k.k);

/** The same, as `config` says it. */
// biome-ignore lint/suspicious/noExplicitAny: any stored config
export const means = (config: any) => {
  const { split, data, features, model, evaluation, training } = config;
  const { blocks, groups } = split;
  const early = training.early_stopping;
  const grouped = split.method.startsWith("group_");
  return {
    target: data.target,
    task: [config.task],
    method: [CV_STRATEGY_LABELS[split.method]],
    folds: text(split.n_splits ?? groups?.n_splits),
    gap: text(split.gap),
    group: groups?.col ?? (grouped ? data.group_col : null),
    time:
      blocks?.col ??
      (split.method === "group_time_series" ? data.time_col : null),
    cutoffs: blocks?.cutoffs ?? [],
    blockMode: blocks
      ? [blocks.mode === "sliding" ? "Sliding" : "Expanding"]
      : [],
    trainWindow: text(blocks?.train_window),
    excluded: features.exclude,
    categorical: features.categorical,
    objective: [model.params.objective],
    objectives: OBJECTIVES[config.task],
    metric: model.params.metric,
    evaluation: evaluation.metrics.map(nameOf),
    precisionK: precisionK(evaluation.metrics),
    leaves: text(model.params.num_leaves),
    innerValid: early.enabled ? early.inner_valid.method : null,
    innerRatio: early.enabled ? text(early.inner_valid.ratio) : null,
    calibration: config.calibration?.method ?? null,
    calibrationFolds: text(config.calibration?.n_splits),
  };
};

const badge = (key: string) =>
  screen.queryByTestId(`search-space-row-modified-${key}`) !== null;
const active = (label: string, selector: string) =>
  Array.from(
    screen
      .getByText(label)
      .parentElement?.querySelectorAll(`${selector}[data-variant="default"]`) ??
      [],
  ).map((element) => element.textContent);

/** What the Tune tab shows. */
export const shownTune = () => ({
  precisionK: typedIn(document.querySelector<HTMLElement>("#tune-precision-k")),
  trials: active("Number of trials", "button"),
  optimized: choiceAmong("rmse").concat(choiceAmong("logloss")),
  additional: active("Additional Metrics", '[data-slot="badge"]'),
  learningRate: screen.getByText(/ ~ /).textContent,
  modified: badge("learning_rate"),
  innerValid: choiceAmong("holdout"),
  cue: screen.getByText(/^(Your choice|Automatic)\./).textContent?.slice(0, 4),
});

/** The same, as `config` says it; a missing value is the server's default. */
// biome-ignore lint/suspicious/noExplicitAny: any stored config
export const meansTune = (config: any) => {
  const { task, tuning, model, training } = config;
  const metrics = tuning?.evaluation?.metrics ?? page.tuneDefaults[task];
  const usable = (names: string[]) =>
    names.filter((name) => page.evalMetrics[task].includes(name));
  const range = tuning?.optuna?.space?.learning_rate;
  const { low, high, log } = range ?? { low: 0.001, high: 0.9, log: true };
  return {
    trials: [String(tuning?.optuna?.params?.n_trials ?? 50)],
    precisionK: precisionK(metrics),
    optimized: usable(metrics.slice(0, 1).map(nameOf)),
    additional: usable(metrics.slice(1).map(nameOf)),
    learningRate: `${low} ~ ${high}${log ? " (log)" : ""}`,
    modified: range !== undefined,
    innerValid: [model.params.inner_valid],
    cue: training.early_stopping.inner_valid_explicit ? "Your" : "Auto",
  };
};

export async function setFolds(value: string) {
  fireEvent.change(folds(), { target: { value } });
  fireEvent.blur(folds());
  await settle();
}

/** Read `key` again; the answer is what the server holds now, but comes when
 * the returned function is called. */
export async function slowRead(what: "config" | "snapshot") {
  let release = () => {};
  const slow = new Promise<void>((resolve) => {
    release = resolve;
  });
  const [flag, queryKey] =
    what === "config"
      ? (["slowRead", queryKeys.config()] as const)
      : (["slowSnapshot", queryKeys.tuningSnapshot()] as const);
  page[flag] = slow;
  await act(async () => {
    void env.client.invalidateQueries({ queryKey });
  });
  page[flag] = null;
  return release;
}
