/** P-0143: an opened Workspace sends the name of what it shows. */
import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { beforeEach, expect, it, vi } from "vitest";
import { STATUS_POLL_MS } from "@/api/queries";
import { queryKeys } from "@/api/queryKeys";
import { connectJobProgress } from "@/api/websocket";
import { whenWorkspaceWorkEnds } from "@/lib/workspace-work";
import { waitForWorkspace } from "@/test/helpers";
import { page } from "@/test/replacementMocks";
import {
  BASE,
  button,
  freshPageForEachTest,
  mountWorkspaceRoutes,
  queryClient,
} from "@/test/replacementPage";
import {
  copy,
  hold,
  replaceContents,
  resetServer,
  server,
} from "@/test/workspaceServer";

vi.mock("sonner", async () =>
  (await import("@/test/replacementMocks")).toastMock(),
);
vi.mock("@/api/workspace", async () =>
  (await import("@/test/replacementMocks")).workspaceMock(),
);
vi.mock(
  "@/api/jobs",
  async () => (await import("@/test/workspaceServer")).jobsApi,
);
vi.mock("@/api/websocket", () => ({
  connectJobProgress: vi.fn(() => () => {}),
}));
vi.mock("@/components/workspace/PlotlyChart", () => ({
  PlotlyChart: () => null,
}));
vi.mock("@/components/ui/resizable", async () =>
  (await import("@/test/replacementMocks")).resizableMock(),
);

freshPageForEachTest();
beforeEach(() => {
  page.stored = copy;
  page.suggested.y = "binary";
  page.suggested.a = "binary";
  server.config = {
    ...copy(BASE),
    model: { ...BASE.model, params: { ...BASE.model.params, num_leaves: 31 } },
  };
});

const NOTICE =
  "The Workspace has changed. Showing its current data and settings.";
const pathField = () => screen.getByPlaceholderText("/path/to/data.csv");
const leaves = () => screen.getByLabelText("Leaves");
const target = () => screen.getByRole("combobox", { name: "Target column" });
const focus = () =>
  act(async () => {
    window.dispatchEvent(new Event("focus"));
  });

async function ready() {
  await waitForWorkspace();
  await waitFor(() => expect(leaves()).toBeEnabled());
}

async function openWithRunningJob() {
  mountWorkspaceRoutes("/?job_id=job_other");
  await ready();
  expect(await screen.findByText("Running")).toBeVisible();
}

async function finishShownJob() {
  const subscription = vi.mocked(connectJobProgress).mock.lastCall;
  if (subscription?.[0] !== "job_other" || !subscription[1].onCompleted) {
    throw new Error("The displayed job has no completion subscription");
  }
  const [jobId, { onCompleted }] = subscription;
  await act(async () => {
    server.jobs[jobId].status = "completed";
    onCompleted({ type: "completed", job_id: jobId, message: "Completed." });
  });
}

function editLeaves(value: string) {
  const input = leaves();
  fireEvent.change(input, { target: { value } });
  fireEvent.blur(input);
}

function importYaml() {
  const input = document.querySelector('input[type="file"][accept*="yaml"]');
  if (!input) throw new Error("Config import is missing");
  fireEvent.change(input, {
    target: { files: [new File([JSON.stringify(BASE)], "config.yaml")] },
  });
}

function replaceData({
  config = true,
  path = "/other.csv",
  columns = ["a", "other_only", "y"],
} = {}) {
  return replaceContents({
    path,
    firstCell: 472,
    columns,
    config: config
      ? {
          ...copy(BASE),
          data: { ...BASE.data, path },
          model: {
            ...BASE.model,
            params: { ...BASE.model.params, num_leaves: 57 },
          },
        }
      : undefined,
  });
}

async function expectReplacement(path = "/other.csv", value = "57") {
  expect(await screen.findByRole("cell", { name: "472" })).toBeVisible();
  await ready();
  expect(pathField()).toHaveValue(path);
  expect(leaves()).toHaveValue(value);
  expect(toast.info).toHaveBeenCalledTimes(1);
  expect(toast.info).toHaveBeenCalledWith(NOTICE);
  expect(toast.success).toHaveBeenCalledTimes(0);
  expect(toast.error).toHaveBeenCalledTimes(0);
  expect(toast.warning).toHaveBeenCalledTimes(0);
}

it.each([
  ["edit", "PUT /config"],
  ["Fit", "fit"],
  ["Tune", "tune"],
  ["import", "import"],
] as const)("reopens once when a stale %s is refused", async (action, call) => {
  const original = server.contentsId;
  mountWorkspaceRoutes();
  await ready();
  if (action === "Tune") {
    await userEvent.click(screen.getByRole("tab", { name: "Tune" }));
    await waitFor(() => expect(button("Tune")).toBeEnabled());
  }
  const next = replaceData();
  const kept = copy(server.config);

  if (action === "edit") editLeaves("43");
  else if (action === "import") importYaml();
  else fireEvent.click(button(action));

  await expectReplacement();
  expect(server.named).toEqual([{ call, shown: original }]);
  expect(server.config).toEqual(kept);
  expect(server.active).toBeNull();

  editLeaves("61");
  await waitFor(() => expect(server.named).toHaveLength(2));
  expect(server.named[1]).toEqual({ call: "PUT /config", shown: next });
  expect(server.config).toMatchObject({
    data: { path: "/other.csv", target: "y" },
    model: { params: { num_leaves: 61 } },
  });
});

it("opens replaced data with a config that names the old path", async () => {
  mountWorkspaceRoutes();
  await ready();
  const next = replaceData({ config: false });
  editLeaves("43");
  await expectReplacement("/other.csv", "31");
  fireEvent.click(button("Fit"));
  await waitFor(() => expect(server.sent).toHaveLength(2));
  expect(server.named[1]).toEqual({ call: "fit", shown: next });
  expect(server.sent[1].body).toMatchObject({
    data: { path: "/other.csv", target: "y" },
  });
});

it("reopens on window focus alone", async () => {
  mountWorkspaceRoutes();
  await ready();
  replaceData();
  await focus();
  await expectReplacement();
  expect(server.sent).toEqual([]);
});

it("keeps the status of a return when the shown job ends", async () => {
  await openWithRunningJob();
  expect(screen.getByRole("cell", { name: "1" })).toBeVisible();
  await act(async () => {
    window.dispatchEvent(new Event("blur"));
  });
  replaceData();
  const before = server.statusReads;
  const release = hold("status answer");
  try {
    await focus();
    await waitFor(() => expect(server.statusReads).toBe(before + 1));
    server.status = "never";
    await finishShownJob();
  } finally {
    await act(async () => release());
  }

  const left = await waitFor(
    () => expect(screen.queryByRole("cell", { name: "1" })).toBeNull(),
    { timeout: 1000 },
  )
    .then(() => true)
    .catch(() => false);
  expect(left, "P-0143: the end of a job keeps the status of a return").toBe(
    true,
  );
  server.status = "ok";
  await screen.findByRole("cell", { name: "472" }, { timeout: 5000 });
  await expectReplacement();
  expect(server.sent).toEqual([]);
}, 15_000);

it("asks for status when the shown job ends without a return", async () => {
  await openWithRunningJob();
  const before = server.statusReads;
  await finishShownJob();
  expect(server.statusReads).toBe(before + 1);
});

it.each([
  ["no departure", "visibilitychange", "focus"],
  ["no departure", "focus", "visibilitychange"],
  ["blur", "visibilitychange", "focus"],
  ["blur", "focus", "visibilitychange"],
  ["hidden", "visibilitychange", "focus"],
  ["hidden", "focus", "visibilitychange"],
] as const)(
  "with %s, %s then %s share a return status",
  async (departure, first, second) => {
    mountWorkspaceRoutes();
    await ready();
    expect(screen.getByRole("cell", { name: "1" })).toBeVisible();
    const before = server.statusReads;
    const release = hold("status answer");
    const visibility = vi.spyOn(document, "visibilityState", "get");
    try {
      await act(async () => {
        if (departure === "blur") window.dispatchEvent(new Event("blur"));
        if (departure === "hidden") {
          visibility.mockReturnValue("hidden");
          document.dispatchEvent(new Event("visibilitychange"));
        }
        visibility.mockReturnValue("visible");
        replaceData();
        for (const event of [first, second]) {
          (event === "focus" ? window : document).dispatchEvent(
            new Event(event),
          );
        }
      });
      expect(server.statusReads).toBe(before + 1);
    } finally {
      visibility.mockRestore();
      await act(async () => release());
    }

    const left = await waitFor(
      () => expect(screen.queryByRole("cell", { name: "1" })).toBeNull(),
      { timeout: 1000 },
    )
      .then(() => true)
      .catch(() => false);
    expect(
      left,
      "P-0143: one return takes the answer to its first status",
    ).toBe(true);
    await expectReplacement();
    expect(server.sent).toEqual([]);
  },
);

it.each(["blur", "hidden"] as const)(
  "rejects a status from before a second return after %s",
  async (departure) => {
    mountWorkspaceRoutes();
    await ready();
    const before = server.statusReads;
    const release = hold("status answer");
    const visibility = vi.spyOn(document, "visibilityState", "get");
    try {
      await focus();
      await waitFor(() => expect(server.statusReads).toBe(before + 1));
      await act(async () => {
        if (departure === "blur") {
          window.dispatchEvent(new Event("blur"));
        } else {
          visibility.mockReturnValue("hidden");
          document.dispatchEvent(new Event("visibilitychange"));
          visibility.mockReturnValue("visible");
        }
        replaceData();
        window.dispatchEvent(new Event("focus"));
      });
    } finally {
      visibility.mockRestore();
      await act(async () => release());
    }

    await screen.findByRole("cell", { name: "472" }, { timeout: 5000 });
    expect(server.statusReads).toBeGreaterThan(before + 1);
    await expectReplacement();
    expect(server.sent).toEqual([]);
  },
  8000,
);

it.each(["fails", "never"] as const)(
  "retries a return whose first status %s",
  async (interruption) => {
    mountWorkspaceRoutes();
    await ready();
    replaceData();
    const before = server.statusReads;
    server.status = interruption;
    await focus();
    await waitFor(() => {
      if (server.statusReads === before) throw new Error("Waiting for status");
    });
    server.status = "ok";
    await screen
      .findByRole("cell", { name: "472" }, { timeout: 5000 })
      .catch(() => {});
    expect(
      server.statusReads - before > 1,
      "P-0143: a return asks again until a status has answered",
    ).toBe(true);
    await expectReplacement();
    expect(server.sent).toEqual([]);
  },
  15_000,
);

it("stops asking after a return with unchanged contents", async () => {
  mountWorkspaceRoutes();
  await ready();
  const before = server.statusReads;
  const status = queryClient().getQueryData(queryKeys.workspaceStatus());
  const release = hold("status answer");
  try {
    await focus();
    await waitFor(() => expect(server.statusReads).toBe(before + 1));
    expect(pathField()).toBeEnabled();
    expect(leaves()).toBeEnabled();
    expect(toast.info).toHaveBeenCalledTimes(0);
  } finally {
    await act(async () => release());
  }
  await waitFor(() =>
    expect(queryClient().getQueryData(queryKeys.workspaceStatus())).not.toBe(
      status,
    ),
  );
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, STATUS_POLL_MS + 100));
  });
  expect(server.statusReads).toBe(before + 1);
  expect(leaves()).toBeEnabled();
  expect(toast.info).toHaveBeenCalledTimes(0);
}, 8000);

it("deduplicates a status and a refusal of the same replacement", async () => {
  mountWorkspaceRoutes();
  await ready();
  const release = hold("PUT /config");
  editLeaves("43");
  await waitFor(() => expect(server.sent).toHaveLength(1));
  replaceData();
  await act(async () => {
    window.dispatchEvent(new Event("focus"));
    release();
  });
  await expectReplacement();
  expect(server.sent).toHaveLength(1);
});

it.each(["fails", "never"] as const)(
  "waits for Re-fit through a status that %s",
  async (interruption) => {
    server.refitRunning = true;
    mountWorkspaceRoutes();
    await waitFor(() => expect(server.statusReads).toBe(1));
    expect(screen.getByRole("status")).toHaveTextContent(
      "Loading the Workspace...",
    );
    expect(screen.queryByRole("tab", { name: "Fit" })).toBeNull();
    expect(server.configReads).toBe(0);

    server.status = interruption;
    await waitFor(() => expect(server.statusReads).toBe(2), { timeout: 3000 });
    expect(screen.queryByRole("tab", { name: "Fit" })).toBeNull();
    server.status = "ok";
    server.refitRunning = false;
    await waitForWorkspaceAfterRetry();
    expect(toast.info).toHaveBeenCalledTimes(0);
    expect(toast.error).toHaveBeenCalledTimes(0);
  },
  8000,
);

async function waitForWorkspaceAfterRetry() {
  await screen.findByRole("tab", { name: "Fit" }, { timeout: 3500 });
  await ready();
}

it("leaves the panels empty while opening after navigation", async () => {
  mountWorkspaceRoutes();
  await ready();
  expect(screen.getByRole("cell", { name: "1" })).toBeVisible();
  expect(screen.getByTestId("column-row-b")).toBeVisible();
  expect(leaves()).toHaveValue("31");
  fireEvent.click(screen.getByRole("link", { name: "Jobs" }));
  const configReads = server.configReads;
  replaceData({
    path: "/data.csv",
    columns: server.columns.map((column) =>
      column === "b" ? "other_only" : column,
    ),
  });
  const releaseStatus = hold("status");
  const releaseConfig = hold("GET /config");
  const releaseColumns = hold("columns");
  const stale = new Set<string>();
  const recordStalePanels = () => {
    if (screen.queryByRole("cell", { name: "1" })) stale.add("A's preview");
    if (screen.queryByTestId("column-row-b")) stale.add("A's column rows");
    const input = screen.queryByLabelText("Leaves");
    if (input instanceof HTMLInputElement && input.value === "31") {
      stale.add("Leaves 31");
    }
  };
  const observer = new MutationObserver(recordStalePanels);
  observer.observe(document.body, {
    attributes: true,
    characterData: true,
    childList: true,
    subtree: true,
  });
  try {
    fireEvent.click(screen.getByRole("link", { name: "Workspace" }));
    expect(screen.getByRole("status")).toHaveTextContent(
      "Loading the Workspace...",
    );
    expect(screen.queryByRole("cell", { name: "1" })).toBeNull();
    expect(screen.queryByTestId("column-row-b")).toBeNull();
    expect(screen.queryByLabelText("Leaves")).toBeNull();
    expect(server.configReads).toBe(configReads);
    await act(async () => releaseStatus());
    await waitForWorkspace();
    await waitFor(() =>
      expect(server.configReads).toBeGreaterThan(configReads),
    );
    recordStalePanels();
    expect([...stale]).toEqual([]);

    await act(async () => {
      releaseConfig();
      releaseColumns();
    });
    expect(await screen.findByRole("cell", { name: "472" })).toBeVisible();
    await ready();
    expect([...stale]).toEqual([]);
  } finally {
    observer.disconnect();
    releaseStatus();
    releaseConfig();
    releaseColumns();
  }
  expect(screen.queryByTestId("column-row-b")).toBeNull();
  expect(screen.getByTestId("column-row-other_only")).toBeVisible();
  expect(leaves()).toHaveValue("57");
  expect(toast.info).toHaveBeenCalledTimes(0);
});

it.each(["success", "refusal"] as const)(
  "keeps departed writes on their own contents after a late %s",
  async (outcome) => {
    const original = server.contentsId;
    mountWorkspaceRoutes();
    await ready();
    const gate = outcome === "success" ? "write answer" : "PUT /config";
    const release = hold(gate);
    editLeaves("43");
    await waitFor(() => expect(server.named).toHaveLength(1));
    // Another writer queues behind the held PUT.
    const folds = screen.getByRole("textbox", { name: "Folds" });
    fireEvent.change(folds, { target: { value: "8" } });
    fireEvent.blur(folds);
    await act(async () => {});
    fireEvent.click(screen.getByRole("link", { name: "Jobs" }));
    const next = replaceData();
    fireEvent.click(screen.getByRole("link", { name: "Workspace" }));
    expect(await screen.findByRole("cell", { name: "472" })).toBeVisible();
    await ready();
    const config = copy(queryClient().getQueryData(queryKeys.config()));
    await act(async () => release());
    await waitFor(() => expect(server.named).toHaveLength(2));
    expect(server.named).toEqual([
      { call: "PUT /config", shown: original },
      { call: "PUT /config", shown: original },
    ]);
    expect(queryClient().getQueryData(queryKeys.config())).toEqual(config);
    expect(leaves()).toHaveValue("57");
    expect(toast.info).toHaveBeenCalledTimes(0);
    expect(toast.error).toHaveBeenCalledTimes(0);
    expect(toast.success).toHaveBeenCalledTimes(0);
    expect(toast.warning).toHaveBeenCalledTimes(0);

    editLeaves("63");
    await waitFor(() => expect(server.named).toHaveLength(3));
    expect(server.named[2]).toEqual({ call: "PUT /config", shown: next });
  },
);

it.each(["success", "refusal"] as const)(
  "keeps reopened contents when a departed Fit returns a late %s",
  async (outcome) => {
    mountWorkspaceRoutes();
    await ready();
    const original = server.contentsId;
    const release = hold(outcome === "success" ? "fit answer" : "fit");
    try {
      fireEvent.click(button("Fit"));
      await waitFor(() =>
        expect(server.named).toEqual([{ call: "fit", shown: original }]),
      );
      if (outcome === "success") {
        await waitFor(() => expect(server.active?.job_id).toBe("job_mine"));
      }
      fireEvent.click(screen.getByRole("link", { name: "Jobs" }));
      expect(screen.getByRole("heading", { name: "Jobs page" })).toBeVisible();
      server.active = null;
      server.currentJobId = null;
      const next = replaceData();
      fireEvent.click(screen.getByRole("link", { name: "Workspace" }));
      expect(await screen.findByRole("cell", { name: "472" })).toBeVisible();
      await ready();
      const cache = () =>
        copy(
          [
            queryKeys.config(),
            queryKeys.columns(),
            queryKeys.tuningSnapshot(),
            queryKeys.workspaceStatus(),
          ].map((key) => queryClient().getQueryData(key)),
        );
      const before = cache();
      await act(async () => {
        release();
        await whenWorkspaceWorkEnds();
      });

      expect(cache()).toEqual(before);
      expect(pathField()).toHaveValue("/other.csv");
      expect(leaves()).toHaveValue("57");
      expect(screen.getByRole("cell", { name: "472" })).toBeVisible();
      expect(screen.getByTestId("column-row-other_only")).toBeVisible();
      expect(screen.queryByText(/^Fit #/)).toBeNull();
      expect(toast.info).toHaveBeenCalledTimes(0);
      expect(toast.error).toHaveBeenCalledTimes(0);
      expect(toast.success).toHaveBeenCalledTimes(0);
      expect(toast.warning).toHaveBeenCalledTimes(0);

      editLeaves("63");
      await waitFor(() =>
        expect(server.config).toMatchObject({
          data: { path: "/other.csv" },
          model: { params: { num_leaves: 63 } },
        }),
      );
      expect(server.named).toEqual([
        { call: "fit", shown: original },
        { call: "PUT /config", shown: next },
      ]);
    } finally {
      release();
    }
  },
);

it("reopens on a restarted server with a different name", async () => {
  const original = server.contentsId;
  mountWorkspaceRoutes();
  await ready();
  resetServer();
  expect(server.contentsId).not.toBe(original);
  server.firstCell = 472;
  server.config = {
    ...copy(BASE),
    model: { ...BASE.model, params: { ...BASE.model.params, num_leaves: 57 } },
  };
  await focus();
  await expectReplacement("/data.csv");
});

it.each([
  { label: "Fit", bodyless: false },
  { label: "Fit", bodyless: true },
  { label: "Tune", bodyless: false },
  { label: "Tune", bodyless: true },
] as const)(
  "$label names the shown contents (body-less: $bodyless)",
  async ({ label, bodyless }) => {
    mountWorkspaceRoutes();
    await ready();
    if (label === "Tune") {
      await userEvent.click(screen.getByRole("tab", { name: "Tune" }));
      await waitFor(() => expect(button("Tune")).toBeEnabled());
    }
    if (bodyless) server.configReadsToFail = 1;
    const call = label.toLowerCase();
    fireEvent.click(button(label));
    await waitFor(() => expect(server.named).toHaveLength(1));
    expect(server.named).toEqual([{ call, shown: server.contentsId }]);
    const sent = server.sent[0].body;
    if (bodyless) expect(sent).toBeUndefined();
    else expect(sent).toMatchObject({ data: { path: "/data.csv" } });
    await waitFor(() => expect(server.active?.job_id).toBe("job_mine"));
  },
);

it("only shows the replacement notice for a body-less launch", async () => {
  mountWorkspaceRoutes();
  await ready();
  const original = server.contentsId;
  replaceData();
  server.configReadsToFail = 1;
  fireEvent.click(button("Fit"));
  await expectReplacement();
  expect(server.named).toEqual([{ call: "fit", shown: original }]);
  expect(server.sent[0].body).toBeUndefined();
});

it("selects the job if no selection followed the launch", async () => {
  mountWorkspaceRoutes();
  await ready();
  fireEvent.click(button("Fit"));
  const results = within(
    screen.getByRole("region", { name: "Results region" }),
  );
  expect(await results.findByText(/^Fit #/)).toBeVisible();
  expect(server.sent.filter(({ call }) => call === "fit")).toHaveLength(1);
});

it("keeps an empty job selection over a reopen", async () => {
  queryClient().setQueryData(queryKeys.job("job_tuned"), server.jobs.job_tuned);
  mountWorkspaceRoutes();
  await ready();
  server.currentJobId = "job_tuned";
  replaceData();
  await focus();
  await expectReplacement();

  const results = within(
    screen.getByRole("region", { name: "Results region" }),
  );
  expect(results.queryByText(/^Tune #/)).toBeNull();
  expect(results.queryByText("Best Params")).toBeNull();
});

it.each(["none", "different", "returned", "after reopen"] as const)(
  "keeps the last selection across a reopen before a launch answers (%s)",
  async (selection) => {
    mountWorkspaceRoutes("/?job_id=job_tuned");
    await ready();
    expect(await screen.findByText("Best Params")).toBeVisible();
    const release = hold("fit answer");
    fireEvent.click(button("Fit"));
    await waitFor(() => expect(server.active?.job_id).toBe("job_mine"));

    if (selection === "different" || selection === "returned") {
      fireEvent.click(screen.getByRole("link", { name: "Failed Tune" }));
      expect(await screen.findByText("boom")).toBeVisible();
    }
    if (selection === "returned") {
      fireEvent.click(screen.getByRole("link", { name: "Earlier Tune" }));
      expect(await screen.findByText("Best Params")).toBeVisible();
    }
    server.active = null;
    replaceData();
    await focus();
    await expectReplacement();
    if (selection === "after reopen") {
      fireEvent.click(screen.getByRole("link", { name: "Failed Tune" }));
      expect(await screen.findByText("boom")).toBeVisible();
    }
    await act(async () => release());
    const results = within(
      screen.getByRole("region", { name: "Results region" }),
    );
    if (selection === "none") {
      expect(await results.findByText(/^Fit #/)).toBeVisible();
    } else if (selection === "different" || selection === "after reopen") {
      expect(await results.findByText("boom")).toBeVisible();
      expect(results.queryByText(/^Fit #/)).toBeNull();
    } else {
      expect(await results.findByText("Best Params")).toBeVisible();
      expect(results.queryByText(/^Fit #/)).toBeNull();
    }
    expect(server.named).toHaveLength(1);
  },
);

it("keeps the page's paused Tune selected over a reopen", async () => {
  mountWorkspaceRoutes("/?job_id=job_tuned");
  await ready();
  await userEvent.click(screen.getByRole("tab", { name: "Tune" }));
  await waitFor(() => expect(button("Tune")).toBeEnabled());
  const results = within(
    screen.getByRole("region", { name: "Results region" }),
  );
  expect(await results.findByText("Best Params")).toBeVisible();
  fireEvent.click(button("Tune"));
  await waitFor(() => expect(results.queryByText("Best Params")).toBeNull());
  expect(await results.findByText(/^Tune #/)).toBeVisible();

  server.active = { job_id: "job_mine", status: "paused" };
  server.jobs.job_mine.status = "paused";
  server.currentJobId = "job_tuned";
  await queryClient().invalidateQueries({
    queryKey: queryKeys.job("job_mine"),
  });
  replaceData();
  await focus();
  expect(await screen.findByRole("cell", { name: "472" })).toBeVisible();
  expect(await screen.findByTestId("paused-info-bar")).toBeVisible();
  const reopened = within(
    screen.getByRole("region", { name: "Results region" }),
  );
  expect(await reopened.findByText(/^Tune #/)).toBeVisible();
  expect(reopened.queryByText("Best Params")).toBeNull();
  expect(server.named).toHaveLength(1);
  expect(toast.info).toHaveBeenCalledTimes(1);
});

it("names edits, history, presets and import", async () => {
  localStorage.setItem(
    "lizystudio-config-presets",
    JSON.stringify([
      {
        name: "different",
        createdAt: "2026-01-01",
        config: { split: { method: "kfold", n_splits: 3 } },
      },
    ]),
  );
  mountWorkspaceRoutes();
  await ready();
  const shown = server.contentsId;
  const user = userEvent.setup();
  const write = async (action: () => unknown, call = "PUT /config") => {
    const before = server.named.length;
    await action();
    await waitFor(() => expect(server.named.length).toBeGreaterThan(before));
    await waitFor(() => expect(button("Import YAML")).toBeEnabled());
    expect(server.named.slice(before)).toContainEqual({ call, shown });
    expect(server.named.slice(before).map((request) => request.shown)).toEqual(
      server.named.slice(before).map(() => shown),
    );
  };
  await write(async () => {
    await user.click(target());
    await user.click(await screen.findByRole("option", { name: "a" }));
  });
  await write(() =>
    user.click(screen.getByRole("radio", { name: /^multiclass$/i })),
  );
  await write(() => {
    const column = within(screen.getByTestId("column-row-b"));
    fireEvent.click(column.getByRole("checkbox"));
  });
  await write(() => {
    const folds = screen.getByRole("textbox", { name: "Folds" });
    fireEvent.change(folds, { target: { value: "7" } });
    fireEvent.blur(folds);
  });
  await write(() => editLeaves("41"));
  await write(() => editLeaves("43"));
  await write(() => fireEvent.click(button("Undo")));
  await write(() => fireEvent.click(button("Redo")));
  await write(async () => {
    await user.click(button("Load preset"));
    await user.click(screen.getByRole("menuitem", { name: "different" }));
  });
  await write(importYaml, "import");
});

it.each(["Apply to Fit", "Apply Best Params to Fit"])(
  "names the contents for %s in Results",
  async (label) => {
    const result = server.jobs.job_tuned.tune_result;
    if (!result) throw new Error("Missing Tune result");
    result.rounds = [1, 2].map((round) => ({
      round,
      n_trials: 5,
      best_score_before: 0.87,
      best_score_after: 0.87,
      expanded_dims: [],
    }));
    mountWorkspaceRoutes("/?job_id=job_tuned");
    await ready();
    const apply = await screen.findByRole("button", { name: label });
    await waitFor(() => expect(apply).toBeEnabled());
    fireEvent.click(apply);
    await waitFor(() => expect(server.named).toHaveLength(1));
    expect(server.named[0]).toEqual({
      call: "PUT /config",
      shown: server.contentsId,
    });
    expect(server.sent[0].body).toMatchObject({
      model: { params: { learning_rate: 0.05 } },
    });
  },
);

it("names the contents for an automatic correction", async () => {
  server.config = { ...server.config, evaluation: { metrics: [] } };
  mountWorkspaceRoutes();
  await ready();
  await waitFor(() => expect(server.named).toHaveLength(1));
  expect(server.named[0]).toEqual({
    call: "PUT /config",
    shown: server.contentsId,
  });
  expect(server.sent[0].body).toMatchObject({
    evaluation: { metrics: expect.arrayContaining(["auc", "logloss"]) },
  });
});

it("ignores an earlier false status during Re-fit", async () => {
  const release = hold("status answer");
  mountWorkspaceRoutes();
  await act(async () => {});
  expect(server.statusReads).toBe(1);
  hold("status answer")();
  server.refitRunning = true;
  await waitFor(() => expect(server.statusReads).toBe(2), { timeout: 3000 });
  await act(async () => {});
  await act(async () => release());
  expect(screen.getByRole("status")).toHaveTextContent(
    "Loading the Workspace...",
  );
  expect(screen.queryByRole("tab", { name: "Fit" })).toBeNull();

  server.refitRunning = false;
  await waitForWorkspaceAfterRetry();
  expect(toast.info).toHaveBeenCalledTimes(0);
}, 8000);

it.each(["success", "refusal"] as const)(
  "ignores a departed import's late %s after another opening",
  async (outcome) => {
    const original = server.contentsId;
    mountWorkspaceRoutes();
    await ready();
    const release = hold(outcome === "success" ? "import answer" : "import");
    importYaml();
    await waitFor(() => expect(server.named).toHaveLength(1));
    fireEvent.click(screen.getByRole("link", { name: "Jobs" }));
    replaceData();
    fireEvent.click(screen.getByRole("link", { name: "Workspace" }));
    expect(await screen.findByRole("cell", { name: "472" })).toBeVisible();
    await ready();
    const config = copy(queryClient().getQueryData(queryKeys.config()));
    await act(async () => release());
    expect(server.named).toEqual([{ call: "import", shown: original }]);
    expect(queryClient().getQueryData(queryKeys.config())).toEqual(config);
    expect(leaves()).toHaveValue("57");
    expect(toast.info).toHaveBeenCalledTimes(0);
    expect(toast.error).toHaveBeenCalledTimes(0);
    expect(toast.success).toHaveBeenCalledTimes(0);
    expect(toast.warning).toHaveBeenCalledTimes(0);
  },
);
