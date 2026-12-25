/**
 * P-0131: after an operation that replaces the whole config, both panels, the
 * stored config and the next write or launch mean the same settings.
 */
import { act, fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { type Config, page } from "@/test/replacementMocks";
import {
  button,
  callOf,
  expectedBody,
  freshPageForEachTest,
  KFOLD3,
  means,
  meansTune,
  OPERATIONS,
  openPage,
  openTab,
  perform,
  puts,
  REGRESSION,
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
const { tuning: _tuning, ...untunedRegression } = regression;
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
  // Without Tune settings as well.
  "the task, to KFold with 3 folds": {
    ...untunedRegression,
    data: { path: "/moved/data.csv", target: "a" },
    split: KFOLD3,
    model: {
      name: "lgbm",
      params: { objective: "huber", metric: ["mape"], inner_valid: "holdout" },
    },
    training: {
      early_stopping: {
        enabled: true,
        inner_valid: { method: "holdout", ratio: 0.3 },
        inner_valid_explicit: true,
      },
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
      const optuna = { params: {}, space: { min_child_weight: gain } };
      await openPage({ ...next, tuning: { optuna } }, from);
      await openTab("Tune");
      expect(screen.queryByText("min_child_weight")).toBeNull();
      await perform(operation);
      expect(screen.getByText("min_child_weight")).toBeInTheDocument();
      expect(screen.getByText("0.3 ~ 0.6")).toBeInTheDocument();
      expect(server.sent).toHaveLength(1);
    },
  );

  describe("the metrics it suggests", () => {
    /** Those of the bundled backend for a binary task. */
    const DEFAULTS = ["auc", "auc_pr", "brier", "logloss"];
    const untuned = (config: Config) => ({
      ...copy(config),
      tuning: { optuna: { params: {}, space: {} } },
    });
    const splitOnly = untuned({
      ...FROM,
      split: { ...FROM.split, n_splits: 3 },
    });
    const openFit = (to: Config, base: Config) => {
      page.evalMetrics = {
        ...page.evalMetrics,
        binary: [...DEFAULTS, "precision_at_k"],
        multiclass: ["auc", "auc_pr", "brier", "logloss", "f1"],
      };
      page.tuneDefaults = { binary: DEFAULTS, regression: [] };
      return openPage(to, base);
    };
    const openTune = async (to: Config) => {
      await openFit(to, untuned(FROM));
      await openTab("Tune");
      expect(shownTune()).toEqual(meansTune(server.config));
    };
    const holdSnapshot = (end: "answers" | "fails" = "fails") => {
      let answerRead = () => {};
      page.slowSnapshot = new Promise((resolve) => {
        answerRead = resolve;
      });
      page.snapshotFails = end === "fails";
      return () => act(async () => answerRead());
    };
    /** Neither control sends anything while the defaults are not known. */
    const expectWaiting = async () => {
      const before = server.sent.length;
      const optimize = screen.getByRole("radio", { name: "logloss" });
      for (const control of [optimize, button("auc_pr")]) {
        expect(control).toBeDisabled();
        await userEvent.click(control);
      }
      await settle();
      expect(server.sent).toHaveLength(before);
    };
    /** The defaults are shown, and stay when a metric is added to them. */
    const expectAdded = async () => {
      expect(shownTune()).toMatchObject({
        optimized: ["auc"],
        additional: ["auc_pr", "brier", "logloss"],
      });
      await userEvent.click(button("precision_at_k"));
      await settle();
      expect(puts().at(-1)).toMatchObject({
        tuning: {
          evaluation: {
            metrics: [...DEFAULTS, { precision_at_k: { k: 10 } }],
          },
        },
      });
      expect(shownTune()).toMatchObject({
        optimized: ["auc"],
        additional: ["auc_pr", "brier", "logloss", "precision_at_k"],
      });
    };

    describe.each(["held", "failed"])("with the new read %s", (state) => {
      it.each(OPERATIONS)(
        "stay chosen when the task stays, also in the next edit; %s",
        async (operation) => {
          await openTune(splitOnly);
          const answerRead = holdSnapshot();
          await perform(operation);
          if (operation === "Apply to Fit") await openTab("Tune");
          if (state === "failed") {
            await answerRead();
            await settle();
          }
          expect(shownTune()).toMatchObject({
            optimized: ["auc"],
            additional: ["auc_pr", "brier", "logloss"],
          });
          await userEvent.click(button("precision_at_k"));
          await settle();
          expect(puts().at(-1)).toMatchObject({
            split: { n_splits: 3 },
            tuning: {
              evaluation: {
                metrics: [...DEFAULTS, { precision_at_k: { k: 10 } }],
              },
            },
          });
          await answerRead();
        },
      );
    });

    describe("after a target save that was slow", () => {
      const target = async (name: string) => {
        fireEvent.click(
          screen.getByRole("combobox", { name: "Target column" }),
        );
        fireEvent.click(await screen.findByRole("option", { name }));
        await settle();
      };
      /** The server has saved it, but the answer is on its way. */
      const slowTarget = async (name: string, task: string) => {
        let release = () => {};
        page.slowAnswer = new Promise((resolve) => {
          release = resolve;
        });
        await target(name);
        expect(server.config).toMatchObject({ task });
        const reads = page.snapshotReads;
        await openTab("Tune");
        await settle();
        expect(page.snapshotReads).toBe(reads + 1);
        return async () => {
          page.slowAnswer = null;
          await act(async () => release());
          await settle();
        };
      };
      const suggested = {
        optimized: ["auc"],
        additional: ["auc_pr", "brier", "logloss"],
      };
      /** A regression page whose binary target save has not answered, though
       * the Tune tab has read the snapshot already; the recovery read of a
       * refused preset, which comes first with the new task, is held too. */
      const recoveryFirst = async () => {
        await openFit(splitOnly, {
          ...REGRESSION,
          data: { ...REGRESSION.data, target: "a" },
        });
        page.suggested = { y: "binary" };
        page.outcome = "refused";
        const answerRecovery = hold("GET /config");
        await perform("Load Preset");
        page.outcome = "saved";
        const answerSave = await slowTarget("y", "binary");
        return { answerRecovery, answerSave };
      };
      const expectKept = async () => {
        expect(server.config).toMatchObject({ task: "binary" });
        expect(shownTune()).toMatchObject(suggested);
        const answerRead = holdSnapshot();
        await perform("Load Preset");
        expect(shownTune()).toMatchObject(suggested);
        await userEvent.click(button("precision_at_k"));
        await settle();
        expect(puts().at(-1)).toMatchObject({
          tuning: {
            evaluation: {
              metrics: [...DEFAULTS, { precision_at_k: { k: 10 } }],
            },
          },
        });
        await answerRead();
      };

      it("are those of the task the page came back to", async () => {
        await openTune(splitOnly);
        page.suggested = { a: "regression", y: "binary" };
        await openTab("Fit");
        const answerSave = await slowTarget("a", "regression");
        await answerSave();
        await target("y");
        await expectKept();
      }, 15_000);

      it.each(["open", "closed"])(
        "are those of the task a recovery read tells first; Tune tab %s then",
        async (tab) => {
          const { answerRecovery, answerSave } = await recoveryFirst();
          if (tab === "closed") await openTab("Fit");
          await act(async () => answerRecovery());
          await settle();
          await answerSave();
          if (tab === "closed") await openTab("Tune");
          await expectKept();
        },
      );

      it("are waited for, also through a preset, before they can be edited", async () => {
        const { answerRecovery, answerSave } = await recoveryFirst();
        const answerRead = holdSnapshot("answers");
        await act(async () => answerRecovery());
        await settle();
        await answerSave();
        await perform("Load Preset");
        expect(server.config).toMatchObject({ split: { n_splits: 3 } });
        await expectWaiting();
        await answerRead();
        await settle();
        await expectAdded();
      }, 15_000);
    });

    it("are waited for when the Tune tab is first opened", async () => {
      await openFit(splitOnly, untuned(FROM));
      const answerRead = holdSnapshot("answers");
      await openTab("Tune");
      await expectWaiting();
      await answerRead();
      await settle();
      await expectAdded();
    });

    it("are not waited for once their read has failed", async () => {
      await openFit(splitOnly, untuned(FROM));
      const answerRead = holdSnapshot();
      await openTab("Tune");
      await expectWaiting();
      await answerRead();
      await settle();
      await userEvent.click(button("logloss"));
      await settle();
      expect(puts()).toHaveLength(1);
      expect(puts()[0]).toMatchObject({
        tuning: { evaluation: { metrics: ["auc", "logloss"] } },
      });
    });

    it("are not waited for when the config has its own", async () => {
      const own = {
        ...untuned(FROM),
        tuning: { ...untuned(FROM).tuning, evaluation: { metrics: ["brier"] } },
      };
      await openFit(splitOnly, own);
      const answerRead = holdSnapshot("answers");
      await openTab("Tune");
      await userEvent.click(button("logloss"));
      await settle();
      expect(puts().at(-1)).toMatchObject({
        tuning: { evaluation: { metrics: ["brier", "logloss"] } },
      });
      await answerRead();
    });

    it.each(OPERATIONS)("go when the task changes; %s", async (operation) => {
      const model = { name: "lgbm", params: { objective: "ova" } };
      await openTune({
        ...splitOnly,
        task: "multiclass",
        model: {
          ...model,
          params: {
            ...model.params,
            metric: ["multi_logloss"],
            inner_valid: "holdout",
          },
        },
        calibration: null,
      });
      const answerRead = holdSnapshot();
      await perform(operation);
      if (operation === "Apply to Fit") await openTab("Tune");
      expect(shownTune()).toMatchObject({ optimized: ["auc"], additional: [] });
      await expectWaiting();
      await answerRead();
    });
  });

  it.each(OPERATIONS)(
    "the parameter of a metric is that of the config; %s",
    async (operation) => {
      const tuned = (config: Config, k: number) => ({
        ...copy(config),
        tuning: {
          optuna: TUNING.optuna,
          evaluation: { metrics: ["auc", { precision_at_k: { k } }] },
        },
      });
      await openPage(tuned(TARGETS["split only"], 7), tuned(FROM, 3));
      await openTab("Tune");
      expect(shownTune()).toMatchObject({ precisionK: "3" });
      await perform(operation);
      const kept = operation === "Apply to Fit";
      if (kept) await openTab("Tune");
      expect(shownTune()).toEqual(meansTune(server.config));
      expect(shownTune()).toMatchObject({ precisionK: kept ? "3" : "7" });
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

describe("what the panels kept beside the config before", () => {
  const tuned = (optuna: Config, more: Config = {}) => ({
    ...copy(FROM),
    tuning: { optuna: { params: {}, space: {}, ...optuna }, ...more },
  });
  const gain = { type: "float", low: 0.3, high: 0.6, log: false };
  const row = () =>
    screen.queryByText("min_child_weight", { selector: "span" });
  const addable = async () => {
    const menu = screen.queryByRole("combobox", {
      name: "Add parameter to search space",
    });
    if (menu === null) return [];
    fireEvent.click(menu);
    const names = (await screen.findAllByRole("option")).map(
      (option) => option.textContent,
    );
    fireEvent.keyDown(document.activeElement as Element, { key: "Escape" });
    return names;
  };
  const ADDABLE = ["min_child_weight"];

  it.each(["Load Preset", "Undo", "Redo", "Import"] as const)(
    "a row of the search space goes with the config that had it; %s",
    async (operation) => {
      const without = tuned({});
      await openPage(without, without);
      page.file = tuned({ space: { min_child_weight: gain } });
      await openTab("Tune");
      expect(row()).toBeNull();
      expect(await addable()).toEqual(ADDABLE);
      await perform("Import");
      expect(row()).toBeInTheDocument();
      expect(await addable()).toEqual([]);

      page.file = without;
      server.sent = [];
      await perform(operation);
      expect(server.sent).toHaveLength(1);
      expect(row()).toBeNull();
      expect(await addable()).toEqual(ADDABLE);
    },
  );

  it.each(["Load Preset", "Undo", "Redo", "Import"] as const)(
    "a row of the search space comes with a UI schema that is late; %s",
    async (operation) => {
      let answerSchema = () => {};
      page.slowSchema = new Promise((resolve) => {
        answerSchema = resolve;
      });
      const without = tuned({});
      await openPage(tuned({ space: { min_child_weight: gain } }), without);
      await openTab("Tune");
      await perform(operation);
      expect(row()).toBeNull();
      await act(async () => answerSchema());
      await settle();
      expect(row()).toBeInTheDocument();
      expect(screen.getByText("0.3 ~ 0.6")).toBeInTheDocument();
      expect(await addable()).toEqual([]);

      page.file = without;
      await perform("Import");
      expect(row()).toBeNull();
      expect(await addable()).toEqual(ADDABLE);
    },
  );

  it("a row added by hand stays until then, also when it is fixed again", async () => {
    await openPage(tuned({ params: { n_trials: 10 } }), tuned({}));
    await openTab("Tune");
    await addable();
    const user = userEvent.setup();
    await user.click(
      screen.getByRole("combobox", { name: "Add parameter to search space" }),
    );
    await user.click(
      await screen.findByRole("option", {
        name: "min_child_weight",
      }),
    );
    const mode = async (name: string) => {
      const line = row()?.closest('[role="button"]') as HTMLElement;
      await user.click(within(line).getByRole("radio", { name }));
      await settle();
    };
    await mode("Range");
    expect(server.config).toMatchObject({
      tuning: { optuna: { space: { min_child_weight: { type: "float" } } } },
    });
    await mode("Fixed");
    expect(row()).toBeInTheDocument();
    expect(await addable()).toEqual([]);
    await perform("Import");
    expect(row()).toBeNull();
    expect(await addable()).toEqual(ADDABLE);
  });

  it.each(["Load Preset", "Undo", "Redo", "Import"] as const)(
    "Re-tune values and a custom number of trials go; %s",
    async (operation) => {
      const re_tune = {
        n_rounds: 9,
        expand_boundary: false,
        boundary_threshold: 0.3,
      };
      await openPage(
        tuned({ params: { n_trials: 10 } }),
        tuned({ params: { n_trials: 37 } }, { re_tune }),
      );
      await openTab("Tune");
      const trials = screen.getByText("Number of trials")
        .parentElement as HTMLElement;
      const user = userEvent.setup();
      await user.click(within(trials).getByRole("button", { name: "Custom" }));
      await settle();
      await perform(operation);
      expect(shownTune()).toMatchObject({ trials: ["10"] });
      await user.click(screen.getByRole("switch", { name: /enable re-tune/i }));
      await settle();
      expect(server.config).toMatchObject({
        tuning: { re_tune: { n_rounds: 3, expand_boundary: true } },
      });
    },
  );

  it.each(OPERATIONS)(
    "a number the server refused goes with its error, and Fit starts; %s",
    async (operation) => {
      await openPage({ ...FROM, split: { ...FROM.split, n_splits: 3 } }, FROM);
      page.outcome = "refused";
      const ratio = () => screen.getByLabelText("Inner Valid Ratio");
      fireEvent.change(ratio(), { target: { value: "0.4" } });
      fireEvent.blur(ratio());
      await settle();
      expect(ratio()).toHaveValue("0.4");
      expect(button("Fit")).toBeDisabled();
      page.outcome = "saved";

      await perform(operation);
      expect(ratio()).toHaveValue("0.2");
      expect(screen.queryByTestId("config-error-banner")).toBeNull();
      await userEvent.click(button("Fit"));
      await settle();
      expect(sent("fit")).toHaveLength(1);
    },
  );

  // An edit leaves nothing to redo.
  it.each(OPERATIONS.filter((name) => name !== "Redo"))(
    "a warning about an edit does not come after %s",
    async (operation) => {
      page.stored = (config) => config;
      page.warnings = (config) =>
        (config.model as { params: Config }).params.num_leaves === 78
          ? [{ path: "model", message: "old", severity: "warning" }]
          : [];
      await openPage(TARGETS["task only"], FROM);
      const leaves = screen.getByLabelText("Leaves");
      fireEvent.change(leaves, { target: { value: "78" } });
      await settle();
      await perform(operation);
      await act(() => new Promise((resolve) => setTimeout(resolve, 600)));
      expect(screen.queryByTestId("config-warning-banner")).toBeNull();
    },
  );

  it.each(OPERATIONS)(
    "the fold preview is that of the new config; %s",
    async (operation) => {
      const blocked = (cutoffs: string[]) => ({
        ...copy(TARGETS.both),
        split: {
          ...TARGETS.both.split,
          blocks: { ...(TARGETS.both.split.blocks as Config), cutoffs },
        },
      });
      const cutoffs = () =>
        (server.config as { split: { blocks: { cutoffs: string[] } } }).split
          .blocks.cutoffs;
      page.foldPreview = async () => ({
        strategy: cutoffs().join("+"),
        n_splits: 1,
        folds: [{ fold: 0, train_size: 1, valid_size: 1 }],
      });
      await openPage(blocked(["p1", "p3"]), blocked(["p2", "p3"]));
      const summary = () => screen.queryByTestId("fold-summary")?.textContent;
      const debounce = () =>
        act(() => new Promise((resolve) => setTimeout(resolve, 600)));
      await debounce();
      expect(summary()).toContain("p2+p3");
      await perform(operation);
      expect(summary() ?? "").not.toContain("p2+p3");
      await debounce();
      expect(summary()).toContain("p1+p3");
    },
  );
});
