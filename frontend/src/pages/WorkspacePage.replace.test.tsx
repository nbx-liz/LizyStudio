/**
 * P-0131: an operation that replaces the whole config overlaps nothing, and
 * what the page keeps, corrects or cannot follow. What the panels, the stored
 * config and the next launch mean afterwards is in
 * `WorkspacePage.replaceValues.test.tsx`.
 */
import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { queryKeys } from "@/api/queryKeys";
import { waitForWorkspace } from "@/test/helpers";
import {
  type Config,
  OBJECTIVES,
  type Outcome,
  page,
} from "@/test/replacementMocks";
import {
  BASE,
  BOTH,
  button,
  callOf,
  choiceAmong,
  columnNames,
  endLock,
  excluded,
  folds,
  freshPageForEachTest,
  KFOLD3,
  means,
  mountPage,
  OBJECTIVE,
  OPERATIONS,
  openPage,
  openTab,
  optionsAmong,
  perform,
  puts,
  queryClient,
  REGRESSION,
  sent,
  setFolds,
  settle,
  shown,
  slowRead,
  TUNING,
  useMobile,
} from "@/test/replacementPage";
import {
  CONFIG,
  copy,
  hold,
  replaceContents,
  server,
} from "@/test/workspaceServer";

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

/** What the user can still operate in the two panels. */
const usable = () =>
  ["Data region", "Model region"]
    .flatMap((name) =>
      Array.from(
        screen
          .getByRole("region", { name })
          .querySelectorAll(
            "input, button, select, textarea, [role=button], [role=combobox], [role=switch], [role=radio], [role=checkbox], [role=slider], [role=tab]",
          ),
      ),
    )
    .filter((control) => !control.closest(":disabled"))
    .map(
      (control) =>
        control.getAttribute("aria-label") ??
        control.getAttribute("placeholder") ??
        (control.textContent ||
          [control.getAttribute("type"), control.getAttribute("accept")].join(
            " ",
          )),
    )
    .sort();

/** The controls that a held replacement leaves on: they fold, open or switch a
 * view, or read. A launch waits for the replacement (acceptance 3). */
const STAY_USABLE = [
  "Data Source",
  "Target / Task",
  "Column Settings3 features",
  "Cross Validation",
  "a", // opens the statistics of the column
  "Fit", // the tab
  "Tune", // the tab
  "Export YAML",
  "Save Preset",
  "Raw Config",
];

describe.each(OPERATIONS)("%s", (operation) => {
  it("a Tune tab opened during its write corrects the new config only", async () => {
    // The Tune tab fills in a missing `inner_valid`.
    const next = copy(BOTH);
    const { inner_valid: _removed, ...params } = next.model.params;
    await openPage({ ...next, model: { ...next.model, params } }, CONFIG);
    const release = hold(callOf(operation));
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
    await openPage(BOTH);
    fireEvent.click(screen.getByText("Path"));
    const field = screen.getByPlaceholderText("/path/to/data.csv");
    fireEvent.change(field, { target: { value: "/typed.csv" } });
    await perform(operation);
    expect(shown()).toEqual(means(server.config));
    expect(shown()).toMatchObject({ task: ["regression"], folds: "3" });
    expect(field).toHaveValue("/typed.csv");
  });

  it("keeps it when a Fit that waited for the operation ends", async () => {
    await openPage(BOTH);
    fireEvent.click(screen.getByText("Path"));
    const field = screen.getByPlaceholderText("/path/to/data.csv");
    fireEvent.change(field, { target: { value: "/typed.csv" } });
    const release = hold(callOf(operation));
    await perform(operation);
    await userEvent.click(button("Fit"));
    release();
    await settle();
    expect(sent("fit")).toHaveLength(1);
    expect(sent("fit")[0].body).toMatchObject({ data: { path: "/data.csv" } });
    await endLock();
    expect(field).toHaveValue("/typed.csv");
    await userEvent.click(button("Fit")); // and over the next lock
    await settle();
    await endLock();
    expect(field).toHaveValue("/typed.csv");
    expect(sent("fit")[1].body).toMatchObject({ data: { path: "/data.csv" } });

    // Typed again, it is a text like any other (P-0129).
    fireEvent.change(field, { target: { value: "/other.csv" } });
    fireEvent.change(field, { target: { value: "/typed.csv" } });
    await userEvent.click(button("Fit"));
    await settle();
    await endLock();
    expect(field).toHaveValue("/data.csv");
  });

  it.each([
    { source: "Path", tab: "Fit" },
    { source: "Upload", tab: "Tune" },
  ] as const)(
    "turns every input of both panels off; source $source, tab $tab",
    async ({ source, tab }) => {
      const from = {
        ...copy(BASE),
        calibration: { method: "platt", n_splits: 5 },
        tuning: {
          ...TUNING,
          re_tune: {
            n_rounds: 3,
            expand_boundary: true,
            boundary_threshold: 0.05,
          },
        },
      };
      await openPage({ ...from, split: KFOLD3 }, from);
      fireEvent.click(screen.getByText(source));
      await openTab(tab);
      fireEvent.change(screen.getByPlaceholderText("Search columns..."), {
        target: { value: "a" }, // brings the buttons for the filtered columns
      });
      const closed =
        tab === "Tune"
          ? screen.getAllByText("learning_rate")[0]
          : button("Calibration");
      fireEvent.click(closed);
      await settle();
      const before = usable();
      const release = hold(callOf(operation));
      await perform(operation);
      expect(server.sent).toHaveLength(1);
      // The button that starts the tab's job is named like the tab.
      expect(usable()).toEqual([...STAY_USABLE, tab].sort());
      release();
      await settle();
      if (operation === "Apply to Fit") await openTab(tab);
      const back = [
        source === "Path" ? "/path/to/data.csv" : "file .csv,.parquet",
        source === "Path" ? "Upload" : "Path",
        "Search columns...",
        "Exclude filtered",
        "Folds",
        "Target column",
        "Import YAML",
        tab === "Fit" ? "Calibration" : "Enable Re-tune (multi-round)",
      ];
      expect(before).toEqual(expect.arrayContaining(back));
      expect(usable()).toEqual(expect.arrayContaining(back));
    },
  );

  it.each(["before it started", "during its write"])(
    "an old config read %s does not come back",
    async (when) => {
      await openPage(BOTH);
      let answerRead = () => {};
      if (when === "before it started") answerRead = await slowRead("config");
      const release = hold(callOf(operation));
      await perform(operation);
      if (when === "during its write") answerRead = await slowRead("config");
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
      await openPage(BOTH);
      fireEvent.click(screen.getByText("Upload"));
      page.outcome = outcome;
      const release = hold(callOf(operation));
      await perform(operation);
      expect(server.sent).toHaveLength(1);
      const cached = () => queryClient().getQueryData(queryKeys.config());
      /** Nothing of the refused config, before anything is read again. */
      const expectPriorConfig = () => {
        expect(cached()).toEqual(BASE);
        expect(shown()).toEqual({
          ...means(BASE),
          leaves: "",
          // The helper leaves disabled buttons out.
          ...(outcome === "locked" && { categorical: [] }),
        });
      };

      const dataFile = () =>
        document.querySelector<HTMLElement>(
          'input[accept=".csv,.parquet"]',
        ) as HTMLElement;
      const apply = [button("Apply to Fit"), button(/apply best params/i)];
      const controls = () => [
        button("Load preset"),
        button("Import YAML"),
        ...apply,
        folds(),
        screen.getByRole("combobox", { name: "Target column" }),
        screen.getByRole("radio", { name: "multiclass" }),
        within(screen.getByTestId("column-row-a")).getByRole("checkbox"),
        dataFile(),
        screen.getByLabelText("Leaves"),
      ];
      /** On under the lock of a job (P-0129). */
      const views = () => [
        screen.getByRole("radio", { name: "Path" }),
        screen.getByPlaceholderText("Search columns..."),
      ];
      const tryEverything = async () => {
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
        fireEvent.change(dataFile(), {
          target: { files: [new File(["a"], "new.csv")] },
        });
        await settle();
      };
      for (const view of views()) expect(view).toBeDisabled();
      await tryEverything();
      expect(server.sent).toHaveLength(1);

      const answerReads = outcome === "saved" ? () => {} : hold("GET /config");
      release();
      await settle();
      if (outcome !== "saved") expectPriorConfig();
      if (outcome === "locked") {
        // The job behind the refusal goes on, and so does its lock.
        await tryEverything();
        expectPriorConfig();
        expect(server.sent).toHaveLength(1);
        // After the job the lock lasts until the config is read again.
        const reads = server.configReads;
        server.active = null;
        await act(async () => (page.results.onJobDone as () => void)());
        await settle();
        expect(server.configReads).toBeGreaterThan(reads);
        expect(page.locked).toBe(true);
        expectPriorConfig();
      }
      await act(async () => answerReads());
      await waitFor(() => expect(button("Import YAML")).toBeEnabled());
      await settle();
      expect(server.sent).toHaveLength(1);
      for (const control of [...controls(), ...views()]) {
        expect(control).toBeEnabled();
      }
      const expected = outcome === "saved" ? BOTH : BASE;
      expect(server.config).toMatchObject({ task: expected.task });
      expect(cached()).toEqual(server.config);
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
      body: {
        ...copy(BASE),
        split: { ...BASE.split, n_splits: 8 },
        calibration: null, // written out by every save of the panel
      },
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
      // As today, another target starts from the defaults for it: the
      // suggested column settings and every metric of the task.
      body: {
        ...copy(CONFIG),
        data: { path: "/data.csv", target: "a" },
        features: { exclude: [], categorical: [] },
        split: { method: "kfold", n_splits: 5 },
        evaluation: { metrics: ["auc", "logloss", "precision_at_k"] },
      },
    },
  ])("is refused while $change is about to be written", async (pending) => {
    await openPage(BOTH);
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
    expect(puts()[0]).toEqual(pending.body);
  });
});

describe("a form tab opened during the write", () => {
  it("the Fit form does not correct the config that is being replaced", async () => {
    await openPage(BOTH);
    await openTab("Tune");
    // The Fit form would correct this objective at once.
    const broken = copy(BASE);
    broken.model.params.objective = "huber";
    server.config = broken;
    await act(async () => {
      queryClient().setQueryData(queryKeys.config(), copy(broken));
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
    await openPage(BOTH, CONFIG);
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
    queryClient().clear();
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

describe("a closed Evaluation section", () => {
  it.each(OPERATIONS)(
    "still has an unusable metric replaced once, and shows nothing; %s",
    async (operation) => {
      const metrics = ["auc", "mae"];
      await openPage({ ...copy(BASE), evaluation: { metrics } }, REGRESSION);
      const chip = (name: string) => screen.queryByRole("button", { name });
      expect(chip("mae")).toBeVisible();
      await userEvent.click(button("Evaluation"));
      expect(chip("mae")).toBeNull();

      await perform(operation);
      await settle();
      const calls = server.sent.map((s) => s.call);
      expect(calls).toEqual([callOf(operation), "PUT /config"]);
      const saved = ["auc", "logloss", "precision_at_k"];
      expect(puts().at(-1)).toMatchObject({
        task: "binary",
        evaluation: { metrics: saved },
      });
      expect(button("Evaluation")).toHaveAttribute("aria-expanded", "false");
      expect(chip("logloss")).toBeNull();

      await userEvent.click(button("Evaluation"));
      expect(chip("logloss")).toBeVisible();
      expect(shown()).toMatchObject({ evaluation: saved });
      expect(server.sent).toHaveLength(2);
    },
  );
});

describe("a Fit that waits for a config with an unusable metric", () => {
  it.each(OPERATIONS)(
    "starts once, and the metrics are chosen once the lock ends; %s",
    async (operation) => {
      const metrics = ["auc", "mae"];
      await openPage({ ...copy(BASE), evaluation: { metrics } }, REGRESSION);
      const release = hold(callOf(operation));
      await perform(operation);
      await userEvent.click(button("Fit"));
      await settle();
      expect(server.sent).toHaveLength(1);
      release();
      await settle();
      const started = [callOf(operation), "fit"];
      expect(server.sent.map((s) => s.call)).toEqual(started);
      expect(sent("fit")[0].body).toMatchObject({
        task: "binary",
        evaluation: { metrics },
      });

      await endLock();
      const calls = server.sent.map((s) => s.call);
      expect(calls).toEqual([...started, "PUT /config"]);
      expect(server.config).toMatchObject({
        task: "binary",
        evaluation: { metrics: ["auc", "logloss", "precision_at_k"] },
      });
    },
  );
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
    expect(shown()).toEqual(means(server.config));
    expect(shown()).toMatchObject({
      cutoffs: ["p1", "p3"],
      blockMode: ["Sliding"],
      trainWindow: "2",
    });
    expect(choiceAmong("Auto")).toEqual(["On"]); // Stratify
    const stored = copy(server.config);
    await userEvent.click(button("Fit"));
    await settle();
    expect(server.sent.map((s) => s.call)).toEqual(["PUT /config", "fit"]);
    expect(sent("fit")[0].body).toEqual({ ...stored, calibration: null });
    expect(sent("fit")[0].body).toMatchObject({
      split: {
        method: "blocked_group_kfold",
        blocks: {
          col: "period",
          cutoffs: ["p1", "p3"],
          mode: "sliding",
          train_window: 2,
        },
        groups: { col: "a", n_splits: 4, stratify: true },
      },
    });
  });
});

describe("after a change the server refused", () => {
  it("a preset with another method and task is shown", async () => {
    await openPage(BOTH);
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

  it.each([
    { tune: "off, as the server says it: without a key", tuning: {} },
    { tune: "off, stored as null", tuning: { tuning: null } },
    { tune: "on", tuning: { tuning: TUNING } },
  ])(
    "a preset equal to the stored config brings its task back; Tune is $tune",
    async ({ tuning }) => {
      const stored = { ...copy(BASE), ...tuning };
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
    },
  );
});

describe("after a form edit the server refused", () => {
  it("a preset equal to the stored config clears the errors, and Fit starts", async () => {
    await openPage(BASE);
    page.outcome = "refused";
    const leaves = screen.getByLabelText("Leaves");
    fireEvent.change(leaves, { target: { value: "99" } });
    fireEvent.blur(leaves);
    await settle();
    expect(puts()).toHaveLength(1);
    expect(button("Fit")).toBeDisabled();
    page.outcome = "saved";
    server.sent = [];

    await perform("Load Preset");
    expect(server.sent).toEqual([]);
    expect(button("Fit")).toBeEnabled();
    await userEvent.click(button("Fit"));
    await settle();
    expect(server.sent.map((s) => s.call)).toEqual(["fit"]);
  });
});

describe("a preset without Tune settings", () => {
  it.each([
    { now: "settings", tuning: TUNING },
    { now: "empty settings", tuning: {} },
  ])(
    "clears $now once, and has nothing to do when loaded again",
    async ({ tuning }) => {
      page.stored = (config) => config;
      await openPage(BASE, { ...copy(BASE), tuning });
      await perform("Load Preset");
      expect(server.sent).toHaveLength(1);
      expect(puts()[0]).toHaveProperty("tuning", null);
      expect(server.config).not.toHaveProperty("tuning");

      server.sent = [];
      await perform("Load Preset");
      expect(server.sent).toEqual([]);
    },
  );
});

describe("where the Data Panel cannot follow at once", () => {
  it("on mobile the page takes over the task, and Fit uses the stored config", async () => {
    useMobile();
    await openPage(REGRESSION);
    await userEvent.click(screen.getByRole("tab", { name: "Model" }));
    await settle();
    await perform("Load Preset");
    expect(puts()).toHaveLength(1);
    expect(choiceAmong(OBJECTIVE)).toEqual(["huber"]);
    expect(optionsAmong(OBJECTIVE)).toEqual(OBJECTIVES.regression);
    const fit = screen.getAllByRole("button", { name: "Fit" });
    await userEvent.click(fit[0]);
    await settle();
    expect(server.sent.slice(1)).toEqual([{ call: "fit", body: undefined }]);
    expect(server.config).toMatchObject({ task: "regression" });
  });

  it("imports once the page has reopened on the other tab’s data", async () => {
    // Another tab loads the data; this page hears of it on its next status.
    server.hasData = false;
    await openPage(BOTH);
    replaceContents({ path: "/data.csv" });
    const release = hold("columns");
    await act(async () => {
      void queryClient().refetchQueries({
        queryKey: queryKeys.workspaceStatus(),
      });
    });
    await waitForWorkspace();
    await waitFor(() => expect(button("Import YAML")).toBeDisabled());
    await perform("Import");
    expect(server.sent).toEqual([]);
    release();
    await waitFor(() => expect(button("Import YAML")).toBeEnabled());
    await perform("Import");
    expect(shown()).toEqual(means(server.config));
    expect(shown()).toMatchObject({ task: ["regression"], folds: "3" });
    expect(server.sent).toEqual([{ call: "import", body: undefined }]);
  });
});
