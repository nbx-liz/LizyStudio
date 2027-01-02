/** P-0143: late answers, Workspace returns and the end of a data handover. */
import { onlineManager } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { STATUS_POLL_MS } from "@/api/queries";
import { workspaceCacheContents } from "@/api/queries/useWorkspace";
import { queryKeys } from "@/api/queryKeys";
import {
  fetchColumns,
  fetchPreview,
  fetchWorkspaceStatus,
  type WorkspaceStatus,
} from "@/api/workspace";
import { makeJob } from "@/test/helpers";
import { N_SPLITS_ERROR } from "@/test/problemDetails";
import { page } from "@/test/replacementMocks";
import {
  BASE,
  button,
  folds,
  freshPageForEachTest,
  mountWorkspaceRoutes,
  openTab,
  queryClient,
  settle,
  TUNING,
} from "@/test/replacementPage";
import {
  copy,
  hold,
  RUNNING,
  replaceContents,
  server,
} from "@/test/workspaceServer";

vi.mock("sonner", async () =>
  (await import("@/test/replacementMocks")).toastMock(),
);
vi.mock("@/api/workspace", async () => {
  const workspace = (await import("@/test/replacementMocks")).workspaceMock();
  return {
    ...workspace,
    fetchColumns: vi.fn(workspace.fetchColumns),
    fetchPreview: vi.fn(workspace.fetchPreview),
    fetchWorkspaceStatus: vi.fn((_options?: { signal?: AbortSignal }) =>
      workspace.fetchWorkspaceStatus(),
    ),
  };
});
vi.mock(
  "@/api/jobs",
  async () => (await import("@/test/workspaceServer")).jobsApi,
);
vi.mock("@/api/websocket", () => ({ connectJobProgress: () => () => {} }));
vi.mock("@/components/workspace/PlotlyChart", () => ({
  PlotlyChart: () => null,
}));
vi.mock("@/components/ui/resizable", async () =>
  (await import("@/test/replacementMocks")).resizableMock(),
);

freshPageForEachTest();
beforeEach(() => {
  server.config = copy(BASE);
  page.stored = copy;
  page.suggested.y = "binary";
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const loaded = "Data loaded: 50 rows x 5 columns";
const notice =
  "The Workspace has changed. Showing its current data and settings.";
const pathField = () => screen.getByPlaceholderText("/path/to/data.csv");
const leaves = () => screen.getByLabelText("Leaves");
const target = () => screen.getByRole("combobox", { name: "Target column" });
const results = () =>
  within(screen.getByRole("region", { name: "Results region" }));
const calls = () => server.sent.map(({ call }) => call);
const status = () =>
  queryClient().getQueryData<WorkspaceStatus>(queryKeys.workspaceStatus());
const go = (name: "Jobs" | "Workspace") =>
  fireEvent.click(screen.getByRole("link", { name }));
const leave = () => window.dispatchEvent(new Event("blur"));
const returnBy = (event: "focus" | "visibilitychange" = "focus") =>
  act(async () => {
    (event === "focus" ? window : document).dispatchEvent(new Event(event));
  });

function expectToasts({
  success = [],
  error = [],
  info = [],
  warning = [],
}: Partial<Record<"success" | "error" | "info" | "warning", string[]>> = {}) {
  expect(vi.mocked(toast.success).mock.calls).toEqual(
    success.map((message) => [message]),
  );
  expect(vi.mocked(toast.error).mock.calls).toEqual(error.map((s) => [s]));
  expect(vi.mocked(toast.info).mock.calls).toEqual(info.map((s) => [s]));
  expect(vi.mocked(toast.warning).mock.calls).toEqual(
    warning.map((message) => [message]),
  );
}

async function ready() {
  await waitFor(() => expect(leaves()).toBeEnabled());
  await settle();
}

async function open(url?: string) {
  mountWorkspaceRoutes(url);
  await ready();
}

function load() {
  fireEvent.change(pathField(), { target: { value: "/own.csv" } });
  fireEvent.click(button("Load"));
}

function edit(value: string) {
  fireEvent.change(leaves(), { target: { value } });
  fireEvent.blur(leaves());
}

async function savedEdit(value: string, count: number) {
  edit(value);
  await waitFor(() => expect(calls()).toHaveLength(count));
  await waitFor(() => expect(button("Import YAML")).toBeEnabled());
}

async function pickTarget() {
  const user = userEvent.setup();
  await user.click(target());
  await user.click(await screen.findByRole("option", { name: "y" }));
  await waitFor(() => expect(target()).toBeEnabled());
}

function importYaml(data: Record<string, unknown> = BASE.data) {
  const input = document.querySelector('input[type="file"][accept*="yaml"]');
  if (!input) throw new Error("Config import is missing");
  const config = { ...BASE, data, split: { ...BASE.split, n_splits: 7 } };
  fireEvent.change(input, {
    target: { files: [new File([JSON.stringify(config)], "config.yaml")] },
  });
}

function replaceData() {
  replaceContents({
    path: "/other.csv",
    columns: ["a", "other_only", "y"],
    firstCell: 472,
    config: { ...BASE, data: { ...BASE.data, path: "/other.csv" } },
  });
}

async function expectHandover() {
  await waitFor(() => expect(pathField()).toBeEnabled());
  expect(pathField()).toHaveValue("/own.csv");
}

it("tells the user when a load fails after leaving", async () => {
  await open();
  const release = hold("load answer");
  server.loadErrorAfterSave = true;
  try {
    load();
    await waitFor(() => expect(calls()).toEqual(["load"]));
    go("Jobs");
    await act(async () => release());

    const told = await waitFor(
      () =>
        expect(vi.mocked(toast.error).mock.calls).toEqual([
          ["Failed to load data: Connection lost"],
        ]),
      { timeout: 1000 },
    )
      .then(() => true)
      .catch(() => false);
    expect(told, "P-0143: a load that fails after leaving is told").toBe(true);
    expect(screen.getByRole("heading", { name: "Jobs page" })).toBeVisible();
    expect(calls()).toEqual(["load"]);
    expectToasts({ error: ["Failed to load data: Connection lost"] });
  } finally {
    release();
  }
});

it.each(["Jobs", "Workspace"] as const)(
  "tells the user when a departed load succeeds on %s",
  async (route) => {
    await open();
    const release = hold("load answer");
    try {
      load();
      await waitFor(() => expect(calls()).toEqual(["load"]));
      go("Jobs");
      if (route === "Workspace") {
        go("Workspace");
        await ready();
        expect(pathField()).toHaveValue("/own.csv");
      }
      const reads = server.configReads;
      const columns = vi.mocked(fetchColumns).mock.calls.length;
      const previews = vi.mocked(fetchPreview).mock.calls.length;
      const statuses = server.statusReads;
      const cached = queryClient().getQueryData(queryKeys.config());
      await act(async () => release());
      expectToasts({ success: [loaded] });
      expect(calls()).toEqual(["load"]);
      expect(server.configReads).toBe(reads);
      expect(vi.mocked(fetchColumns).mock.calls).toHaveLength(columns);
      expect(vi.mocked(fetchPreview).mock.calls).toHaveLength(previews);
      expect(server.statusReads).toBe(statuses);
      expect(queryClient().getQueryData(queryKeys.config())).toBe(cached);
    } finally {
      release();
    }
  },
);

it("tells the user when the loaded config arrives on Jobs", async () => {
  await open();
  const before = server.configReads;
  const release = hold("config answer");
  try {
    load();
    await waitFor(() => expect(server.configReads).toBe(before + 1));
    go("Jobs");
    const columns = vi.mocked(fetchColumns).mock.calls.length;
    const previews = vi.mocked(fetchPreview).mock.calls.length;
    const reads = server.statusReads;
    const cached = queryClient().getQueryData(queryKeys.config());
    await act(async () => release());
    expectToasts({ success: [loaded] });
    expect(calls()).toEqual(["load"]);
    expect(server.configReads).toBe(before + 1);
    expect(vi.mocked(fetchColumns).mock.calls).toHaveLength(columns);
    expect(vi.mocked(fetchPreview).mock.calls).toHaveLength(previews);
    expect(server.statusReads).toBe(reads);
    expect(queryClient().getQueryData(queryKeys.config())).toBe(cached);
  } finally {
    release();
  }
});

it.each(["leaves", "refused on Workspace", "opens other data"] as const)(
  "decides whether to send a load waiting for a save (%s)",
  async (outcome) => {
    await open();
    const release = hold("PUT /config");
    try {
      edit("45");
      load();
      await waitFor(() => expect(calls()).toEqual(["PUT /config"]));
      if (outcome !== "refused on Workspace") go("Jobs");
      if (outcome !== "leaves") replaceData();
      if (outcome === "opens other data") {
        go("Workspace");
        expect(await screen.findByRole("cell", { name: "472" })).toBeVisible();
      }
      await act(async () => release());
      if (outcome === "leaves") {
        await waitFor(() => expectToasts({ success: [loaded] }));
        expect(calls()).toEqual(["PUT /config", "load"]);
      } else {
        await ready();
        expect(pathField()).toHaveValue("/other.csv");
        expect(calls()).toEqual(["PUT /config"]);
        expectToasts({
          info: outcome === "refused on Workspace" ? [notice] : [],
        });
      }
    } finally {
      release();
    }
  },
);

it.each([
  ["Fit", "fit"],
  ["Tune", "tune"],
  ["Import", "import"],
] as const)(
  "tells the user when %s is refused after leaving",
  async (label, call) => {
    await open();
    if (label === "Tune") await openTab("Tune");
    server.refusal = [N_SPLITS_ERROR];
    page.outcome = "refused";
    const release = hold(call);
    try {
      if (label === "Import") importYaml();
      else fireEvent.click(button(label));
      await waitFor(() => expect(calls()).toEqual([call]));
      go("Jobs");
      await act(async () => release());
      expect(screen.getByRole("heading", { name: "Jobs page" })).toBeVisible();
      expect(calls()).toEqual([call]);
      expectToasts({ error: [`${label} failed: ${N_SPLITS_ERROR.message}`] });
    } finally {
      release();
    }
  },
);

it.each(["success", "warning"] as const)(
  "tells the user about a departed import's %s and the cache takes the answer",
  async (outcome) => {
    await open();
    const unused = "tuning.model_params";
    if (outcome === "warning") {
      server.importWarnings = [
        { ...N_SPLITS_ERROR, path: unused, severity: "warning" },
      ];
    }
    const release = hold("import answer");
    try {
      importYaml();
      await waitFor(() =>
        expect(server.config).toMatchObject({ split: { n_splits: 7 } }),
      );
      go("Jobs");
      await act(async () => release());
      expectToasts(
        outcome === "success"
          ? { success: ["Config imported"] }
          : { warning: [`Config imported. Not used: ${unused}`] },
      );
      expect(queryClient().getQueryData(queryKeys.config())).toEqual(
        server.config,
      );
      expect(calls()).toEqual(["import"]);
    } finally {
      release();
    }
  },
);

it.each(["completed", "running"] as const)(
  "reports a job completion once when it is %s at the reopening",
  async (jobStatus) => {
    const notification = vi.fn(function Notification() {});
    vi.stubGlobal(
      "Notification",
      Object.assign(notification, { permission: "granted" }),
    );
    vi.spyOn(document, "hasFocus").mockReturnValue(false);
    const jobId = jobStatus === "completed" ? "job_tuned" : "job_other";
    await open(`/?job_id=${jobId}`);
    const alreadyTold = jobStatus === "completed" ? 1 : 0;
    expect(notification).toHaveBeenCalledTimes(alreadyTold);

    replaceData();
    await returnBy();
    expect(await screen.findByRole("cell", { name: "472" })).toBeVisible();
    await ready();
    expect(notification).toHaveBeenCalledTimes(alreadyTold);

    if (jobStatus === "running") {
      expect(results().getByText("Running")).toBeVisible();
      const before = server.statusReads;
      server.jobs[jobId] = makeJob({ job_id: jobId });
      await act(async () => {
        await queryClient().invalidateQueries({
          queryKey: queryKeys.job(jobId),
        });
      });
      await waitFor(() => expect(notification).toHaveBeenCalledTimes(1));
      expect(server.statusReads).toBe(before + 1);
    }

    expect(notification.mock.calls).toEqual([
      ["LizyStudio", { body: "Job completed", icon: "/favicon.ico" }],
    ]);
    expectToasts({ info: [notice] });
    expect(calls()).toEqual([]);
  },
);

it.each([
  ["focus", "visibilitychange", 0, false, 1],
  ["visibilitychange", "focus", 0, false, 1],
  ["focus", "visibilitychange", 1100, false, 2],
  ["visibilitychange", "focus", 1100, false, 2],
  ["focus", "focus", 0, false, 2],
  ["visibilitychange", "visibilitychange", 0, false, 2],
  ["focus", "visibilitychange", 0, true, 2],
] as const)(
  "%s then %s after %i ms (departed again: %s) makes %i return requests",
  async (first, second, delay, departed, count) => {
    await open();
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    const before = server.statusReads;
    const previous = status();
    leave();
    await returnBy(first);
    await waitFor(() => expect(status()).not.toBe(previous));
    expect(server.statusReads).toBe(before + 1);
    if (delay) await new Promise((resolve) => setTimeout(resolve, delay));
    if (departed) leave();
    await returnBy(second);
    expect(server.statusReads).toBe(before + count);
    expectToasts();
    expect(calls()).toEqual([]);
  },
);

it("keeps the new config read when a departed unlock gets columns", async () => {
  server.active = RUNNING;
  const releaseColumns = hold("columns");
  let releaseConfig = () => {};
  try {
    mountWorkspaceRoutes("/?job_id=job_other");
    expect(await screen.findByText("Running")).toBeVisible();
    await waitFor(() => expect(fetchColumns).toHaveBeenCalledTimes(1));
    await settle();

    server.active = null;
    server.jobs.job_other = makeJob({ job_id: "job_other" });
    const beforeUnlock = server.configReads;
    await returnBy();
    await waitFor(() => expect(server.configReads).toBe(beforeUnlock + 1));
    go("Jobs");
    replaceData();
    server.jobs.job_tuned.status = "paused";
    server.active = { job_id: "job_tuned", status: "paused" };

    releaseConfig = hold("GET /config");
    const beforeOpen = server.configReads;
    go("Workspace");
    expect(await screen.findByTestId("paused-info-bar")).toBeVisible();
    await waitFor(() => expect(server.configReads).toBe(beforeOpen + 1));
    await act(async () => releaseColumns());
    expect(server.configReads).toBe(beforeOpen + 1);
    await act(async () => releaseConfig());
    expect(await screen.findByRole("cell", { name: "472" })).toBeVisible();
    expect(pathField()).toHaveValue("/other.csv");
    expect(calls()).toEqual([]);
    expectToasts();
  } finally {
    releaseColumns();
    releaseConfig();
  }
});

it.each(["earlier", "later"] as const)(
  "selects the later launch across a reopening with the %s answer first",
  async (firstAnswer) => {
    await open();
    const earlier = hold("fit answer");
    const later = hold("tune answer");
    try {
      fireEvent.click(button("Fit"));
      await waitFor(() => expect(server.active?.job_id).toBe("job_mine"));
      server.active = null;
      server.jobs.job_mine = makeJob({ job_id: "job_mine" });
      replaceData();
      await returnBy();
      expect(await screen.findByRole("cell", { name: "472" })).toBeVisible();
      await ready();

      await openTab("Tune");
      server.launchJobId = "job_later";
      fireEvent.click(button("Tune"));
      await waitFor(() => expect(server.active?.job_id).toBe("job_later"));
      const [first, second] =
        firstAnswer === "earlier" ? [earlier, later] : [later, earlier];
      await act(async () => first());
      expect(
        await results().findByText(
          firstAnswer === "earlier" ? /^Fit #/ : /^Tune #/,
        ),
      ).toBeVisible();
      await act(async () => second());
      await settle();
      expect(results().getByText(/^Tune #/)).toBeVisible();
      expect(results().queryByText(/^Fit #/)).toBeNull();
      expect(calls()).toEqual(["fit", "tune"]);
      expectToasts({ info: [notice] });
    } finally {
      earlier();
      later();
    }
  },
);

it.each([true, false])(
  "asks once per period through silence after loading (during a return: %s)",
  async (withReturn) => {
    await open();
    const release = hold("load answer");
    load();
    await waitFor(() => expect(calls()).toEqual(["load"]));
    const before = server.statusReads;
    const advance = (ms: number) =>
      act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });
    vi.useFakeTimers();
    try {
      server.status = "never";
      if (withReturn) await returnBy();
      const floor = before + Number(withReturn);
      expect(server.statusReads).toBe(floor);

      await act(async () => release());
      // Query observers can deliver the handover's cache updates.
      await advance(10);
      await advance(10);
      expect(pathField()).toBeEnabled();
      expect(server.statusReads).toBe(floor + 1);
      expectToasts({ success: [loaded] });

      for (let period = 1; period <= 5; period += 1) {
        await advance(STATUS_POLL_MS);
        expect(server.statusReads).toBe(floor + 1 + period);
        const openRequests = vi
          .mocked(fetchWorkspaceStatus)
          .mock.calls.slice(before)
          .filter(([options]) => !options?.signal?.aborted);
        expect(openRequests).toHaveLength(Math.min(period + 1, 4));
      }
      replaceData();
      server.status = "ok";
      await advance(STATUS_POLL_MS);
      for (let frame = 0; frame < 5; frame += 1) await advance(20);
      expect(screen.getByRole("cell", { name: "472" })).toBeVisible();
      expect(leaves()).toBeEnabled();
      expect(server.statusReads).toBe(floor + 9);
      expectToasts({ success: [loaded], info: [notice] });
      await advance(STATUS_POLL_MS * 2);
      expect(server.statusReads).toBe(floor + 9);
      expect(calls()).toEqual(["load"]);
    } finally {
      release();
      vi.useRealTimers();
    }
  },
);

it("drops a Tune parameter row added by hand before a load", async () => {
  await open();
  await openTab("Tune");
  const user = userEvent.setup();
  const addRow = screen.getByRole("combobox", {
    name: "Add parameter to search space",
  });
  const row = () =>
    screen.queryByText("min_child_weight", { selector: "span" });
  await user.click(addRow);
  await user.click(
    await screen.findByRole("option", { name: "min_child_weight" }),
  );
  expect(row()).toBeVisible();
  expect(calls()).toEqual([]);

  load();
  await expectHandover();
  expect(row()).toBeNull();
  expect(
    screen.getByRole("combobox", { name: "Add parameter to search space" }),
  ).toBeEnabled();
  expect(calls()).toEqual(["load"]);
  expectToasts({ success: [loaded] });
});

it("starts the edit history anew after loading data", async () => {
  await open();
  await savedEdit("31", 1);
  await savedEdit("63", 2);
  expect(button("Undo")).toBeEnabled();

  load();
  await expectHandover();
  expect(calls()).toEqual(["PUT /config", "PUT /config", "load"]);
  await savedEdit("45", 4);
  expect(server.sent[3].body).toMatchObject({
    model: { params: { num_leaves: 45 } },
  });
  expect(server.named.at(-1)).toEqual({
    call: "PUT /config",
    shown: server.contentsId,
  });
  expect(button("Undo")).toBeDisabled();
  fireEvent.click(button("Undo"));
  await settle();
  expect(calls()).toHaveLength(4);
  expectToasts({ success: [loaded] });
});

it("discards an available Redo when data is loaded", async () => {
  await open();
  await savedEdit("31", 1);
  await savedEdit("63", 2);
  fireEvent.click(button("Undo"));
  await waitFor(() => expect(button("Redo")).toBeEnabled());

  load();
  await expectHandover();
  expect(button("Redo")).toBeDisabled();
  fireEvent.click(button("Redo"));
  await settle();
  expect(calls()).toEqual([
    "PUT /config",
    "PUT /config",
    "PUT /config",
    "load",
  ]);
  expectToasts({ success: [loaded], info: ["Config undone"] });
});

it("shows only the new columns and caches them after a load", async () => {
  await open();
  const names = () =>
    queryClient()
      .getQueryData<Awaited<ReturnType<typeof fetchColumns>>>(
        queryKeys.columns(),
      )
      ?.columns.map(({ name }) => name);
  expect(names()).toEqual(["a", "b", "c", "period", "y"]);
  expect(screen.getByTestId("column-row-b")).toBeVisible();

  server.columns = ["a", "new_only", "y"];
  load();
  await expectHandover();
  expect(names()).toEqual(server.columns);
  await userEvent.click(target());
  const options = await screen.findAllByRole("option");
  expect(options.map((option) => option.textContent)).toEqual(server.columns);
  expect(calls()).toEqual(["load"]);
  expectToasts({ success: [loaded] });
});

it("refreshes the cached Tune settings after a load", async () => {
  server.config = { ...BASE, tuning: TUNING };
  await open();
  await openTab("Tune");
  const snapshot = () => queryClient().getQueryData(queryKeys.tuningSnapshot());
  await waitFor(() =>
    expect(snapshot()).toMatchObject({
      tuning_effective: { user_set_paths: ["space.learning_rate"] },
    }),
  );
  await openTab("Fit");
  const before = page.snapshotReads;
  server.config = copy(BASE);
  load();
  await expectHandover();
  expect(page.snapshotReads).toBe(before + 1);
  expect(snapshot()).toMatchObject({
    tuning_effective: { user_set_paths: [] },
  });
  expect(calls()).toEqual(["load"]);
  expectToasts({ success: [loaded] });
});

it("enables Fit on the new data after an edit was refused", async () => {
  await open();
  expect(button("Fit")).toBeEnabled();
  page.outcome = "refused";
  edit("45");
  const banner = await screen.findByTestId("config-error-banner");
  expect(banner).toHaveTextContent(N_SPLITS_ERROR.message);
  expect(button("Fit")).toBeDisabled();
  expect(calls()).toEqual(["PUT /config"]);

  page.outcome = "saved";
  load();
  await expectHandover();
  await waitFor(() =>
    expect(screen.queryByTestId("config-error-banner")).toBeNull(),
  );
  await pickTarget();
  await settle();
  expect(button("Fit")).toBeEnabled();
  expect(screen.queryByTestId("config-error-banner")).toBeNull();
  expect(calls()).toEqual([
    "PUT /config",
    "load",
    "PUT /config",
    "PUT /config",
  ]);
  expect(server.sent[2].body).toMatchObject({
    data: { path: "/own.csv", target: "y" },
  });
  expectToasts({
    success: [loaded],
    error: [`Config not saved: ${N_SPLITS_ERROR.message}`],
  });
});

it("clears a Tune refusal on load with the same saved config", async () => {
  await open();
  await openTab("Tune");
  server.refusal = [N_SPLITS_ERROR];
  fireEvent.click(button("Tune"));
  expect(await screen.findByTestId("tune-refusal-banner")).toHaveTextContent(
    N_SPLITS_ERROR.message,
  );

  const stored = copy(server.config);
  load();
  await expectHandover();
  expect(server.config).toEqual(stored);
  expect(screen.queryByTestId("tune-refusal-banner")).toBeNull();
  expect(calls()).toEqual(["tune", "load"]);
  expectToasts({
    success: [loaded],
    error: [`Tune failed: ${N_SPLITS_ERROR.message}`],
  });
});

it("keeps a lineage selection while a Fit answer is held", async () => {
  await open("/?job_id=job_tuned");
  const pick = await results().findByRole("button", { name: /job_failed/ });
  const release = hold("fit answer");
  try {
    fireEvent.click(button("Fit"));
    await waitFor(() => expect(server.active?.job_id).toBe("job_mine"));
    await userEvent.click(pick);
    expect(await results().findByText("boom")).toBeVisible();

    await act(async () => release());
    await settle();
    expect(results().getByText("boom")).toBeVisible();
    expect(results().queryByText(/^Fit #/)).toBeNull();
    expect(calls()).toEqual(["fit"]);
    expectToasts();
  } finally {
    release();
  }
});

it.each(["Undo", "Redo", "Apply to Fit", "Apply Best Params to Fit"] as const)(
  "only tells of the replacement when %s is refused",
  async (label) => {
    const history = label === "Undo" || label === "Redo";
    if (history) {
      await open();
      await savedEdit("31", 1);
      await savedEdit("63", 2);
      if (label === "Redo") {
        fireEvent.click(button("Undo"));
        await waitFor(() => expect(button("Redo")).toBeEnabled());
        expectToasts({ info: ["Config undone"] });
        vi.mocked(toast.info).mockClear();
      }
    } else {
      const result = server.jobs.job_tuned.tune_result;
      if (!result) throw new Error("Missing Tune result");
      result.rounds = [1, 2].map((round) => ({
        round,
        n_trials: 5,
        best_score_before: 0.87,
        best_score_after: 0.87,
        expanded_dims: [],
      }));
      await open("/?job_id=job_tuned");
    }
    const original = server.contentsId;
    const action = button(label);
    expect(action).toBeEnabled();
    replaceData();
    fireEvent.click(action);

    expect(await screen.findByRole("cell", { name: "472" })).toBeVisible();
    await ready();
    const count = label === "Undo" ? 3 : label === "Redo" ? 4 : 1;
    expect(server.named).toEqual(
      Array.from({ length: count }, () => ({
        call: "PUT /config",
        shown: original,
      })),
    );
    expectToasts({ info: [notice] });
  },
);

it.each(["preview", "columns"] as const)(
  "blocks Fit and Tune shortcuts while the loaded %s are held",
  async (heldRead) => {
    await open();
    const read = heldRead === "preview" ? fetchPreview : fetchColumns;
    const before = vi.mocked(read).mock.calls.length;
    const release = hold(heldRead);
    try {
      load();
      await waitFor(() => expect(read).toHaveBeenCalledTimes(before + 1));
      expect(calls()).toEqual(["load"]);
      expect(pathField()).toBeDisabled();
      const region = screen.getByRole("region", { name: "Data region" });
      region.focus();
      expect(region).toHaveFocus();
      for (const shiftKey of [false, true]) {
        const allowed = fireEvent.keyDown(region, {
          key: "Enter",
          ctrlKey: true,
          shiftKey,
        });
        expect(allowed).toBe(false);
      }
      await settle();
      expect(calls()).toEqual(["load"]);
      expectToasts();
    } finally {
      await act(async () => release());
    }

    await expectHandover();
    await settle();
    expect(calls()).toEqual(["load"]);
    expectToasts({ success: [loaded] });
  },
);

it("finds a replacement during preview after the load answer", async () => {
  await open();
  const reads = server.statusReads;
  const before = vi.mocked(fetchPreview).mock.calls.length;
  const last = status();
  const release = hold("preview");
  try {
    load();
    await waitFor(() => expect(fetchPreview).toHaveBeenCalledTimes(before + 1));
    expect(calls()).toEqual(["load"]);
    expect(server.statusReads).toBe(reads);
    expect(status()).toBe(last);
    expectToasts();
    replaceData();
  } finally {
    await act(async () => release());
  }
  expect(await screen.findByRole("cell", { name: "472" })).toBeVisible();
  await ready();
  expect(pathField()).toHaveValue("/other.csv");
  expect(server.statusReads).toBe(reads + 3);
  expect(calls()).toEqual(["load"]);
  expectToasts({ success: [loaded], info: [notice] });
});

it("keeps an import answered after a return in the next edit", async () => {
  // A selected target would also trigger the Data panel's CV sync.
  const data = { ...BASE.data, target: null };
  server.config = { ...BASE, data };
  await open();
  const release = hold("import");
  try {
    importYaml(data);
    await waitFor(() => expect(calls()).toEqual(["import"]));
    go("Jobs");
    go("Workspace");
    await ready();
    await act(async () => release());

    const kept = await waitFor(() => expect(folds()).toHaveValue("7"), {
      timeout: 1000,
    })
      .then(() => true)
      .catch(() => false);
    expect(kept, "P-0143: an import answered after a return is kept").toBe(
      true,
    );
    await savedEdit("45", 2);
    await settle();
    expect(calls()).toEqual(["import", "PUT /config"]);
    expect(server.sent[1].body).toMatchObject({
      model: { params: { num_leaves: 45 } },
      split: { n_splits: 7 },
    });
    expectToasts({ success: ["Config imported"] });
  } finally {
    release();
  }
});

it("drops a departed load when its edit is refused as replaced", async () => {
  await open();
  const release = hold("PUT /config");
  try {
    edit("45");
    load();
    await waitFor(() => expect(calls()).toEqual(["PUT /config"]));
    go("Jobs");
    replaceData();
    await act(async () => {
      release();
      await new Promise((resolve) => setTimeout(resolve, 300));
    });
    expect(calls()).toEqual(["PUT /config"]);
    expectToasts();
    expect(server.dataPath).toBe("/other.csv");
  } finally {
    release();
  }
});

it("sends a departed load once the job that locked the page has ended", async () => {
  await open();
  const release = hold("write answer");
  try {
    edit("45");
    load();
    await waitFor(() =>
      expect(server.config).toMatchObject({
        model: { params: { num_leaves: 45 } },
      }),
    );
    expect(calls()).toEqual(["PUT /config"]);
    server.active = RUNNING;
    await returnBy();
    expect(await screen.findByTestId("running-info-bar")).toBeVisible();
    go("Jobs");
    server.active = null;
    server.jobs.job_other = makeJob({ job_id: "job_other" });
    await act(async () => release());
    await waitFor(() => expectToasts({ success: [loaded] }));
    expect(calls()).toEqual(["PUT /config", "load"]);
    expect(server.dataPath).toBe("/own.csv");
  } finally {
    release();
  }
});

it.each(["succeeds", "fails validation"] as const)(
  "warns about the saved config when a departed Fit %s",
  async (outcome) => {
    await open();
    const reads = server.configReads;
    server.configReadsToFail = 1;
    const refused = outcome === "fails validation";
    if (refused) server.refusal = [N_SPLITS_ERROR];
    const release = hold(refused ? "fit" : "fit answer");
    try {
      fireEvent.click(button("Fit"));
      await waitFor(() => expect(calls()).toEqual(["fit"]));
      expect(server.configReads).toBe(reads + 1);
      expect(server.sent[0].body).toBeUndefined();
      go("Jobs");
      await act(async () => release());
      expectToasts({
        warning: [
          "Using last saved config for this run — live config unavailable (offline)",
        ],
        error: refused ? [`Fit failed: ${N_SPLITS_ERROR.message}`] : [],
      });
      expect(calls()).toEqual(["fit"]);
      expect(server.configReads).toBe(reads + 1);
    } finally {
      release();
    }
  },
);

it("checks a return while the post-load status answer is pending", async () => {
  await open();
  const reads = server.statusReads;
  const release = hold("status answer");
  try {
    load();
    await expectHandover();
    expect(server.statusReads).toBe(reads + 1);
    replaceData();
    await returnBy();
    await act(async () => release());
    expect(
      await screen.findByRole(
        "cell",
        { name: "472" },
        { timeout: STATUS_POLL_MS + 1000 },
      ),
    ).toBeVisible();
    await ready();
    expect(pathField()).toHaveValue("/other.csv");
    expect(server.statusReads).toBe(reads + 4);
    expect(calls()).toEqual(["load"]);
    expectToasts({ success: [loaded], info: [notice] });
  } finally {
    release();
  }
});

it("checks for a lost load answer while the query client is offline", async () => {
  await open();
  const reads = server.statusReads;
  const release = hold("load answer");
  server.loadErrorAfterSave = true;
  try {
    load();
    await waitFor(() => expect(calls()).toEqual(["load"]));
    onlineManager.setOnline(false);
    await act(async () => release());
    await waitFor(() => expect(server.statusReads).toBe(reads + 3));
    expect(onlineManager.isOnline()).toBe(false);
    expect(workspaceCacheContents.get(queryClient())).toBe(server.contentsId);
    expectToasts({
      error: ["Failed to load data: Connection lost"],
      info: [notice],
    });
  } finally {
    release();
    onlineManager.setOnline(true);
  }
  await expectHandover();
  expect(server.statusReads).toBe(reads + 3);
  expect(calls()).toEqual(["load"]);
  expectToasts({
    error: ["Failed to load data: Connection lost"],
    info: [notice],
  });
});

it("counts focus and visibility as one return across a reopening", async () => {
  await open();
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  const reads = server.statusReads;
  replaceData();
  await returnBy("visibilitychange");
  expect(await screen.findByRole("cell", { name: "472" })).toBeVisible();
  await ready();
  expect(server.statusReads).toBe(reads + 3);
  await returnBy("focus");
  expect(server.statusReads).toBe(reads + 3);
  expect(calls()).toEqual([]);
  expectToasts({ info: [notice] });
});

function watchNotifications() {
  const notification = vi.fn(function Notification() {});
  vi.stubGlobal(
    "Notification",
    Object.assign(notification, { permission: "granted" }),
  );
  vi.spyOn(document, "hasFocus").mockReturnValue(false);
  return notification;
}

async function finishJob(jobId: string) {
  server.active = null;
  server.jobs[jobId] = makeJob({ job_id: jobId });
  await act(async () => {
    await queryClient().invalidateQueries({ queryKey: queryKeys.job(jobId) });
  });
}

it("reports the real end after an unconfirmed Cancel and a reopening", async () => {
  const notification = watchNotifications();
  server.active = RUNNING;
  server.cancelFails = true;
  mountWorkspaceRoutes("/?job_id=job_other");
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: /^Cancel$/ }));
  await user.click(await screen.findByRole("button", { name: /Yes, Cancel/ }));
  await waitFor(() => expect(notification).toHaveBeenCalledTimes(1));
  expect(server.cancels).toBe(1);
  expect(server.active).toEqual(RUNNING);
  expectToasts({ error: ["Failed to cancel job"] });

  replaceData();
  await returnBy();
  expect(await screen.findByRole("cell", { name: "472" })).toBeVisible();
  expect(await results().findByText("Running")).toBeVisible();
  expect(notification).toHaveBeenCalledTimes(1);

  await finishJob("job_other");
  await waitFor(() => expect(notification).toHaveBeenCalledTimes(2));
  expect(server.cancels).toBe(1);
  expect(calls()).toEqual([]);
  expectToasts({ error: ["Failed to cancel job"], info: [notice] });
});

it("reports the end of a second job launched after a reopening", async () => {
  const notification = watchNotifications();
  await open("/?job_id=job_tuned");
  expect(notification).toHaveBeenCalledTimes(1);
  replaceData();
  await returnBy();
  expect(await screen.findByRole("cell", { name: "472" })).toBeVisible();
  await ready();
  expect(notification).toHaveBeenCalledTimes(1);

  fireEvent.click(button("Fit"));
  expect(await results().findByText("Running")).toBeVisible();
  expect(server.active?.job_id).toBe("job_mine");
  expect(notification).toHaveBeenCalledTimes(1);
  await finishJob("job_mine");
  await waitFor(() => expect(notification).toHaveBeenCalledTimes(2));
  expect(calls()).toEqual(["fit"]);
  expectToasts({ info: [notice] });
});

it("blocks both launch shortcuts while the handover cache has no name", async () => {
  await open();
  const reads = page.snapshotReads;
  let release = () => {};
  page.slowSnapshot = new Promise<void>((resolve) => {
    release = resolve;
  });
  try {
    load();
    await waitFor(() => expect(page.snapshotReads).toBe(reads + 1));
    expect(workspaceCacheContents.has(queryClient())).toBe(false);
    expect(pathField()).toBeDisabled();
    expect(calls()).toEqual(["load"]);
    const region = screen.getByRole("region", { name: "Data region" });
    region.focus();
    for (const shiftKey of [false, true]) {
      expect(
        fireEvent.keyDown(region, { key: "Enter", ctrlKey: true, shiftKey }),
      ).toBe(false);
    }
    await settle();
    expect(calls()).toEqual(["load"]);
    expectToasts();
  } finally {
    page.slowSnapshot = null;
    await act(async () => release());
  }
  await expectHandover();
  await settle();
  expect(page.snapshotReads).toBe(reads + 1);
  expect(calls()).toEqual(["load"]);
  expectToasts({ success: [loaded] });
});

it("drops a departed load after a saved edit when other contents are opened", async () => {
  await open();
  const release = hold("write answer");
  try {
    edit("45");
    load();
    await waitFor(() =>
      expect(server.config).toMatchObject({
        model: { params: { num_leaves: 45 } },
      }),
    );
    expect(calls()).toEqual(["PUT /config"]);
    go("Jobs");
    replaceData();
    go("Workspace");
    expect(await screen.findByRole("cell", { name: "472" })).toBeVisible();
    await ready();
    await act(async () => release());
    await settle();
    expect(calls()).toEqual(["PUT /config"]);
    expect(server.dataPath).toBe("/other.csv");
    expectToasts();
  } finally {
    release();
  }
});
