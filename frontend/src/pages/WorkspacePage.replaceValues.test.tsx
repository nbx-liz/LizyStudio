/**
 * P-0131: after an operation that replaces the whole config, both panels, the
 * stored config and the next write or launch mean the same settings.
 */
import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { type Config, page } from "@/test/replacementMocks";
import {
  button,
  callOf,
  expectedBody,
  freshPageForEachTest,
  means,
  meansTune,
  OPERATIONS,
  openPage,
  openTab,
  perform,
  puts,
  sent,
  setFolds,
  settle,
  shown,
  shownTune,
  slowRead,
  TUNING,
} from "@/test/replacementPage";
import { CONFIG, copy, hold, server } from "@/test/workspaceServer";

vi.mock("sonner", async () =>
  (await import("@/test/replacementMocks")).toastMock(),
);
vi.mock("@/api/workspace", async () =>
  (await import("@/test/replacementMocks")).workspaceMock(),
);
vi.mock("@/api/files", async () => {
  return (await import("@/test/workspaceServer")).filesApi;
});
vi.mock("@/components/ui/resizable", async () =>
  (await import("@/test/replacementMocks")).resizableMock(),
);
vi.mock("@/hooks/useConfigHistory", async (original) =>
  (await import("@/test/replacementMocks")).historyMock(await original()),
);
vi.mock("@/components/workspace/PlotlyChart", () => ({
  PlotlyChart: () => null,
}));
vi.mock("@/components/workspace/ResultsPanel", async () =>
  (await import("@/test/replacementMocks")).resultsPanelMock(),
);

freshPageForEachTest();

/** A value for every row of the source table of P-0131. */
const FROM = {
  ...copy(CONFIG),
  data: { path: "/data.csv", target: "y", group_col: "b", time_col: "period" },
  features: { exclude: ["a"], categorical: ["b"] },
  split: { method: "group_kfold", n_splits: 5 },
  model: {
    name: "lgbm",
    params: { objective: "binary", metric: ["auc"], inner_valid: "holdout" },
  },
  evaluation: { metrics: ["auc"] },
  calibration: { method: "platt", n_splits: 5 },
  training: {
    early_stopping: {
      enabled: true,
      inner_valid: { method: "holdout", ratio: 0.2 },
      inner_valid_explicit: false,
    },
  },
  tuning: TUNING,
};

/** Every other value differs from `FROM` too, and none needs a correction. */
const other = {
  config_version: 1,
  data: {
    path: "/moved/data.csv",
    target: "a",
    group_col: "c",
    time_col: "b",
  },
  features: { exclude: ["period"], categorical: ["y"] },
  training: {
    early_stopping: {
      enabled: true,
      inner_valid: { method: "group_holdout", ratio: 0.3 },
      inner_valid_explicit: true,
    },
  },
};
const regression = {
  ...other,
  task: "regression",
  model: {
    name: "lgbm",
    params: {
      objective: "huber",
      metric: ["mape"],
      inner_valid: "group_holdout",
    },
  },
  evaluation: { metrics: ["mae", "r2"] },
  tuning: {
    optuna: {
      params: { n_trials: 200 },
      space: {
        learning_rate: { type: "float", low: 0.2, high: 0.5, log: false },
      },
    },
    evaluation: { metrics: ["rmse", "r2"] },
  },
};
const TARGETS: Record<string, Config & { split: Config }> = {
  "task only": { ...regression, split: FROM.split },
  // Without Tune settings, which a preset and a history entry then clear.
  "split only": {
    ...other,
    task: "binary",
    split: { method: "group_time_series", n_splits: 3, gap: 2 },
    model: {
      name: "lgbm",
      params: {
        objective: "cross_entropy",
        metric: ["binary_error"],
        inner_valid: "group_holdout",
      },
    },
    evaluation: { metrics: ["logloss", { precision_at_k: { k: 7 } }] },
    calibration: { method: "isotonic", n_splits: 7 },
  },
  both: {
    ...regression,
    split: {
      method: "blocked_group_kfold",
      blocks: {
        col: "b",
        cutoffs: ["p1", "p3"],
        mode: "sliding",
        train_window: 2,
      },
      groups: { col: "c", n_splits: 3, stratify: "auto" },
    },
  },
};
const cases = Object.entries(TARGETS);

/** What a write or a launch from the page makes of the stored config. */
const assembled = (stored: Config) => ({
  ...stored,
  data: { ...(stored.data as Config), path: "/data.csv" }, // the loaded data
  calibration: stored.calibration ?? null,
});

describe.each(OPERATIONS)("%s", (operation) => {
  it.each(cases)(
    "that changes %s: sends one request, and the page shows the answer",
    async (_what, next) => {
      await openPage(next, FROM);
      await userEvent.click(button("Calibration")); // closed at first
      expect(shown()).toEqual({ ...means(FROM), leaves: "" });
      const reads = server.configReads;

      await perform(operation);

      expect(server.sent).toHaveLength(1);
      if (operation === "Import") {
        expect(sent("import")).toHaveLength(1);
        expect(page.uploads).toEqual(["chosen.yaml"]);
        expect(server.config).toMatchObject({
          ...next,
          model: expect.objectContaining({
            params: expect.objectContaining((next.model as Config).params),
          }),
        });
      } else {
        expect(puts()).toEqual([expectedBody(operation, next, FROM)]);
      }
      expect(shown()).toEqual(means(server.config));
      expect(shown()).toMatchObject({ leaves: "77" });

      await openTab("Tune");
      expect(shownTune()).toEqual(meansTune(server.config));
      expect(server.configReads).toBe(reads);
      expect(server.sent).toHaveLength(1);
    },
  );

  describe.each(cases)("that changes %s", (_what, next) => {
    it.each(["Fit", "Tune"] as const)(
      "is what the next %s is launched with",
      async (launch) => {
        await openPage(next, FROM);
        await perform(operation);
        const stored = copy(server.config);
        if (launch === "Tune") await openTab("Tune");
        await userEvent.click(button(launch));
        await settle();
        const launches = sent(launch.toLowerCase());
        expect(launches.map((s) => s.body)).toEqual([assembled(stored)]);
        expect(server.sent).toHaveLength(2);
      },
    );

    it("is what the next edit is saved on", async () => {
      await openPage(next, FROM);
      await perform(operation);
      const stored = copy(server.config);
      expect(stored).toMatchObject({ task: next.task, split: next.split });
      server.sent = [];
      await setFolds("8");
      expect(server.sent).toHaveLength(1);
      const { groups } = next.split;
      const split = groups
        ? { ...next.split, groups: { ...(groups as Config), n_splits: 8 } }
        : { ...next.split, n_splits: 8 };
      expect(puts()).toEqual([{ ...assembled(stored), split }]);
    });

    it.each(["Fit", "Tune"] as const)(
      "a %s pressed during its write starts afterwards, with the answer",
      async (launch) => {
        await openPage(next, FROM);
        if (launch === "Tune") await openTab("Tune");
        const release = hold(callOf(operation));
        let answered: Config = {};
        page.stored = (config) => {
          answered = { ...config, name: "the answer" };
          return answered;
        };
        await perform(operation);
        await userEvent.click(button(launch));
        await settle();
        expect(server.sent).toHaveLength(1);
        release();
        await settle();
        const launches = sent(launch.toLowerCase());
        expect(launches.map((s) => s.body)).toEqual([assembled(answered)]);
        expect(answered).toMatchObject({ task: next.task, split: next.split });
        expect(server.sent).toHaveLength(2);
      },
    );
  });
});

describe("what the server tells the Tune tab about its settings", () => {
  /** Another task, and Tune settings that leave everything to the server. */
  const next = {
    ...copy(TARGETS["task only"]),
    tuning: { optuna: { params: {}, space: {} } },
  };
  const from = { ...copy(FROM), tuning: { optuna: TUNING.optuna } };

  it.each(OPERATIONS)("is read again after %s", async (operation) => {
    await openPage(next, from);
    await openTab("Tune");
    expect(shownTune()).toMatchObject({ modified: true });
    expect(shownTune()).toEqual(meansTune(server.config));
    const reads = { config: server.configReads, tune: page.snapshotReads };
    await perform(operation);
    expect(page.snapshotReads).toBe(reads.tune + 1);
    // Apply to Fit goes to the Fit tab and keeps the Tune settings.
    if (operation === "Apply to Fit") await openTab("Tune");
    expect(shownTune()).toEqual(meansTune(server.config));
    expect(shownTune()).toMatchObject({
      modified: operation === "Apply to Fit",
      optimized: ["r2"],
    });
    expect(server.configReads).toBe(reads.config);
    expect(server.sent).toHaveLength(1);
  });

  describe.each(["Load Preset", "Import"] as const)("%s", (operation) => {
    it.each([
      { asked: "before it started", first: false },
      { asked: "before it started", first: true },
      { asked: "during its write", first: false },
      { asked: "during its write", first: true },
    ])(
      "an answer asked for $asked does not come back; the tab's first one: $first",
      async ({ asked, first }) => {
        await openPage(next, from);
        let answerRead = () => {};
        const ask = async () => {
          if (first) {
            page.slowSnapshot = new Promise((resolve) => {
              answerRead = resolve;
            });
            await openTab("Tune");
            page.slowSnapshot = null;
          } else {
            answerRead = await slowRead("snapshot");
          }
        };
        if (!first) await openTab("Tune");
        if (asked === "before it started") await ask();
        const release = hold(callOf(operation));
        await perform(operation);
        if (asked === "during its write") await ask();
        release();
        await settle();
        await act(async () => answerRead());
        await settle();
        expect(shownTune()).toEqual(meansTune(server.config));
        expect(shownTune()).toMatchObject({
          modified: false,
          optimized: ["r2"],
        });
        expect(server.sent).toHaveLength(1);
      },
    );
  });

  const ranged = { ...next, tuning: { optuna: regression.tuning.optuna } };
  const unranged = { ...from, tuning: { optuna: { params: {}, space: {} } } };
  describe.each([
    { what: "without a search space", to: next, base: from },
    { what: "with a search space", to: ranged, base: unranged },
  ])("the marks of a config $what", ({ to, base }) => {
    it.each(OPERATIONS)(
      "fit it while the new read is held and after it failed; %s",
      async (operation) => {
        await openPage(to, base);
        await openTab("Tune");
        expect(shownTune()).toEqual(meansTune(server.config));
        const old = shownTune().modified;
        let answerRead = () => {};
        page.slowSnapshot = new Promise((resolve) => {
          answerRead = resolve;
        });
        page.snapshotFails = true;
        const reads = page.snapshotReads;
        await perform(operation);
        // Apply to Fit goes to the Fit tab and keeps the Tune settings.
        const kept = operation === "Apply to Fit";
        if (kept) await openTab("Tune");
        const { learningRate, modified } = meansTune(server.config);
        expect(modified).toBe(kept ? old : !old);
        expect(shownTune()).toMatchObject({ learningRate, modified });
        await act(async () => answerRead());
        await settle();
        expect(page.snapshotReads).toBeGreaterThan(reads);
        expect(shownTune()).toMatchObject({ learningRate, modified });
        expect(server.sent).toHaveLength(1);
      },
    );
  });

  it.each(["Load Preset", "Undo", "Redo", "Import"] as const)(
    "a tuned parameter outside the catalog gets its row; %s",
    async (operation) => {
      const gain = { type: "float", low: 0.3, high: 0.6, log: false };
      const optuna = { params: {}, space: { min_split_gain: gain } };
      await openPage({ ...next, tuning: { optuna } }, from);
      await openTab("Tune");
      expect(screen.queryByText("min_split_gain")).toBeNull();
      await perform(operation);
      expect(screen.getByText("min_split_gain")).toBeInTheDocument();
      expect(screen.getByText("0.3 ~ 0.6")).toBeInTheDocument();
      expect(server.sent).toHaveLength(1);
    },
  );

  it("is not read again when the preset equals the stored config", async () => {
    page.stored = (config) => config;
    await openPage(from, from);
    await openTab("Tune");
    const reads = page.snapshotReads;
    await perform("Load Preset");
    expect(server.sent).toEqual([]);
    expect(page.snapshotReads).toBe(reads);
    expect(shownTune()).toMatchObject({ modified: true });
  });
});
