/**
 * P-0129: the Workspace page under a job, with its real Data and Model panels.
 *
 * A small in-memory server stands in for the backend. It records every write
 * and every launch, so "nothing is sent" is counted at the API client.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { WorkspaceStatus } from "@/api/workspace";
import { TooltipProvider } from "@/components/ui/tooltip";
import { useWorkspaceLockState } from "@/hooks/workspaceLockContext";
import { workspaceLockedProblem } from "@/test/problemDetails";
import { WorkspacePage } from "./WorkspacePage";

type Config = Record<string, unknown>;

const { server, page, mockToast } = vi.hoisted(() => ({
  server: {
    config: {} as Record<string, unknown>,
    active: null as { job_id: string; status: string } | null,
    hasData: true,
    status: "ok" as "ok" | "fails" | "never",
    /** Every write and launch, in order. */
    sent: [] as Array<{ call: string; body?: unknown }>,
    configReads: 0,
    refuse: false,
  },
  page: {
    results: {} as Record<string, unknown>,
    locked: true,
  },
  mockToast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
    warning: vi.fn(),
  },
}));

const copy = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T;

vi.mock("sonner", () => ({ toast: mockToast }));

vi.mock("@/api/workspace", () => {
  const send = async (call: string, body?: unknown) => {
    server.sent.push({ call, body: body && copy(body) });
    if (server.active || server.refuse) throw workspaceLockedProblem();
  };
  const launch = (call: string) => async (body?: Record<string, unknown>) => {
    await send(call, body);
    if (body) server.config = copy(body);
    server.active = { job_id: "job_mine", status: "running" };
    return { job_id: "job_mine" };
  };
  const column = (name: string) => ({
    name,
    dtype: "float64",
    unique_count: 10,
    suggested_type: "numeric",
    suggested_excluded: false,
    exclude_reason: null,
  });
  const loaded = {
    data_ref: { filename: "new.csv", path: "/new.csv", shape: [50, 5] },
  };
  return {
    fetchWorkspaceStatus: async (): Promise<WorkspaceStatus> => {
      if (server.status === "never") return new Promise(() => {});
      if (server.status === "fails") throw new Error("offline");
      return copy({
        has_data: server.hasData,
        has_config: true,
        has_result: false,
        data_ref: server.hasData
          ? { filename: "data.csv", shape: [50, 5] as [number, number] }
          : null,
        current_job_id: null,
        active_job: server.active as WorkspaceStatus["active_job"],
        files_root: "/",
      });
    },
    fetchConfig: async () => {
      server.configReads += 1;
      return copy(server.config);
    },
    updateConfig: async (body: Record<string, unknown>) => {
      await send("PUT /config", body);
      server.config = copy(body);
      return { config: copy(body), validation_errors: [] };
    },
    uploadConfig: async () => {
      await send("import");
      return { config: server.config, validation_errors: [] };
    },
    loadDataFromPath: async (path: string) => {
      server.sent.push({ call: "load", body: path });
      server.hasData = true;
      return loaded;
    },
    uploadData: async () => {
      server.sent.push({ call: "upload" });
      return loaded;
    },
    runFit: launch("fit"),
    runTune: launch("tune"),
    fetchPreview: async () => ({ columns: ["a"], data: [{ a: 1 }] }),
    fetchColumns: async () => ({
      target: null,
      suggested_task: null,
      columns: ["a", "b", "c", "period", "y"].map(column),
    }),
    fetchColumnStats: async (name: string) => ({
      name,
      dtype: "object",
      unique_count: 3,
      total_count: 50,
      null_count: 0,
      value_counts: ["p1", "p2", "p3"].map((value) => ({ value, count: 10 })),
    }),
    fetchConfigSchema: async () => ({
      type: "object",
      properties: { evaluation: { type: "object" } },
    }),
    fetchBackends: async () => [{ name: "lizyml", version: "0" }],
    fetchUiSchema: async () => ({
      sections: [],
      option_sets: {
        objective: { binary: ["binary"] },
        metric: { binary: ["auc"] },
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

vi.mock("@/components/workspace/ResultsPanel", () => ({
  ResultsPanel: (props: Record<string, unknown>) => {
    page.results = props;
    page.locked = useWorkspaceLockState().configLocked;
    return null;
  },
}));

const CONFIG = {
  config_version: 1,
  task: "binary",
  data: { path: "/data.csv", target: "y" },
  features: { exclude: ["c"], categorical: ["b"] },
  split: { method: "kfold", n_splits: 5, shuffle: true },
  model: { name: "lgbm", params: { objective: "binary", metric: ["auc"] } },
  evaluation: { metrics: ["auc"] },
  training: { early_stopping: { inner_valid: { method: "holdout" } } },
};

const RUNNING = { job_id: "job_other", status: "running" };
const PAUSED = { job_id: "job_other", status: "paused" };

let queryClient: QueryClient;

function openPage(url = "/") {
  return render(
    <QueryClientProvider client={queryClient}>
      <TooltipProvider>
        <MemoryRouter initialEntries={[url]}>
          <WorkspacePage />
        </MemoryRouter>
      </TooltipProvider>
    </QueryClientProvider>,
  );
}

const folds = () => screen.getByRole("textbox", { name: "Folds" });
/** Long enough for every queued effect and write of the page. */
const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 60));
  });
/** The page asks for the status again, as it does when a job ends. */
const jobDone = () => act(async () => (page.results.onJobDone as () => void)());
const unlocked = () => waitFor(() => expect(page.locked).toBe(false));
const shown = () => screen.findByRole("textbox", { name: "Folds" });

/** The path field, after the source type is switched to it. */
async function pathInput(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByText("Path"));
  return screen.getByPlaceholderText("/path/to/data.csv");
}

/** Every way to change the config, the data or the job of the page. */
async function tryEverything(user: ReturnType<typeof userEvent.setup>) {
  const press = async (name: RegExp) => {
    for (const button of screen.queryAllByRole("button", { name })) {
      await user.click(button);
    }
  };
  const input = screen.queryByRole("textbox", { name: "Folds" });
  if (input) {
    await user.type(input, "7{Enter}");
    fireEvent.change(input, { target: { value: "7" } });
    fireEvent.blur(input);
  }
  for (const name of [
    /^load$/i,
    /^import yaml$/i,
    /^undo$/i,
    /^redo$/i,
    /^load preset$/i,
    /^fit$/i,
    /^tune$/i,
    /^running/i,
    /^auc$/i,
    /^logloss$/i,
  ]) {
    await press(name);
  }
  const path = await pathInput(user);
  fireEvent.keyDown(path, { key: "Enter" });
  const files = document.querySelectorAll('input[type="file"]');
  for (const file of files) {
    fireEvent.change(file, {
      target: { files: [new File(["a: 1"], "c.yaml")] },
    });
  }
  fireEvent.keyDown(document.body, { key: "Enter", ctrlKey: true });
  fireEvent.keyDown(document.body, {
    key: "Enter",
    ctrlKey: true,
    shiftKey: true,
  });
  await act(async () =>
    (page.results.onApplyToFit as (c: Config) => Promise<void>)(CONFIG),
  );
  await settle();
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  Object.assign(server, {
    config: copy(CONFIG),
    active: null,
    hasData: true,
    status: "ok",
    sent: [],
    configReads: 0,
    refuse: false,
  });
  page.locked = true;
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    value: () => ({
      matches: false,
      addEventListener: () => {},
      removeEventListener: () => {},
    }),
  });
});

afterEach(() => {
  cleanup();
  queryClient.clear();
});

describe("a page under a job", () => {
  it.each([
    {
      how: "started the job itself",
      open: async (user: ReturnType<typeof userEvent.setup>) => {
        openPage();
        await unlocked();
        await user.click(screen.getByRole("button", { name: "Fit" }));
        await waitFor(() => expect(page.results.jobId).toBe("job_mine"));
        await settle();
        expect(server.sent).toEqual([
          { call: "fit", body: expect.objectContaining({ task: "binary" }) },
        ]);
        server.sent = [];
      },
    },
    {
      how: "reloaded during the job",
      open: async () => {
        server.active = RUNNING;
        openPage();
      },
    },
    {
      how: "left and opened again",
      open: async () => {
        const { unmount } = openPage();
        await unlocked();
        unmount();
        server.active = RUNNING;
        openPage();
      },
    },
    {
      how: "opened on another, completed job",
      open: async () => {
        server.active = RUNNING;
        openPage("/?job_id=job_done");
      },
    },
    {
      how: "opened during a paused Tune",
      open: async () => {
        server.active = PAUSED;
        openPage();
      },
      dataAllowed: true,
    },
  ])("$how: nothing is sent, and Export works", async (way) => {
    const user = userEvent.setup();
    const open = vi.spyOn(window, "open").mockImplementation(() => null);
    await way.open(user);
    await shown();
    await settle();

    await tryEverything(user);

    const loads = server.sent.filter(({ call }) => /load/.test(call));
    if (!way.dataAllowed) expect(loads).toEqual([]);
    expect(server.sent.filter((s) => !loads.includes(s))).toEqual([]);
    expect(mockToast.error).toHaveBeenCalledTimes(0);
    expect(server.config).toMatchObject({ split: CONFIG.split });

    await user.click(screen.getByRole("button", { name: /export yaml/i }));
    expect(open).toHaveBeenCalledTimes(1);
    open.mockRestore();
  });

  it.each(["never", "fails"] as const)(
    "sends nothing while the first status %s to arrive",
    async (status) => {
      server.status = status;
      openPage();
      await settle();
      expect(screen.queryByText(/a job is currently/i)).toBeNull();
      await tryEverything(userEvent.setup());
      expect(server.sent).toEqual([]);
      expect(mockToast.error).toHaveBeenCalledTimes(0);
    },
  );

  it("shows a paused Tune as such, and a running job as before", async () => {
    server.active = PAUSED;
    openPage();
    expect(await screen.findByTestId("paused-info-bar")).toHaveTextContent(
      "A Tune is paused. Open it on the Jobs page to resume or cancel it. The configuration is locked until then.",
    );
    expect(screen.queryByTestId("running-info-bar")).toBeNull();
    expect(screen.getByRole("button", { name: "Fit" })).toBeDisabled();
    expect(document.title).not.toMatch(/running/i);

    server.active = RUNNING;
    await jobDone();
    expect(await screen.findByTestId("running-info-bar")).toBeVisible();
    expect(screen.queryByTestId("paused-info-bar")).toBeNull();
    expect(screen.getByRole("button", { name: "Running..." })).toBeDisabled();
    expect(document.title).toMatch(/running/i);
  });
});

describe("the end of the lock", () => {
  it("another job's end does not unlock; the holder's end does", async () => {
    server.active = RUNNING;
    openPage();
    await shown();
    await jobDone();
    await settle();
    expect(folds()).toBeDisabled();
    expect(page.locked).toBe(true);

    server.active = null;
    await jobDone();
    await unlocked();
    expect(folds()).toBeEnabled();
  });

  it("shows what the server holds and sends nothing back", async () => {
    server.active = RUNNING;
    openPage();
    await shown();
    await settle();
    // Changed by another tab once the job had ended.
    server.config = {
      ...copy(CONFIG),
      features: { exclude: ["a", "b"], categorical: ["c"] },
      split: { method: "kfold", n_splits: 9, shuffle: false },
    };
    const theirs = copy(server.config);
    server.active = null;
    await jobDone();
    await unlocked();
    await settle();
    expect(folds()).toHaveValue("9");
    expect(server.sent).toEqual([]);

    // The next edit keeps their values.
    fireEvent.change(folds(), { target: { value: "4" } });
    fireEvent.blur(folds());
    await waitFor(() => expect(server.sent).toHaveLength(1));
    await settle();
    expect(server.sent).toHaveLength(1);
    const saved = server.sent[0].body as typeof CONFIG;
    expect(saved.features).toEqual(theirs.features);
    expect(saved.split).toMatchObject({ n_splits: 4, shuffle: false });
  });

  it("takes over other data that another tab loaded and saved", async () => {
    server.active = RUNNING;
    openPage();
    await shown();
    await settle();
    server.config = {
      ...copy(CONFIG),
      data: { path: "/theirs.csv", target: "y" },
    };
    server.active = null;
    await jobDone();
    await unlocked();
    await settle();
    expect(await pathInput(userEvent.setup())).toHaveValue("/theirs.csv");
    expect(server.sent).toEqual([]);

    fireEvent.change(folds(), { target: { value: "4" } });
    fireEvent.blur(folds());
    await waitFor(() => expect(server.sent).toHaveLength(1));
    expect(server.sent[0].body).toMatchObject({
      data: { path: "/theirs.csv", target: "y" },
      split: { n_splits: 4 },
    });
  });

  it("keeps data loaded here under a paused Tune", async () => {
    server.active = PAUSED;
    openPage();
    await shown();
    await settle();
    const user = userEvent.setup();
    const path = await pathInput(user);
    fireEvent.change(path, { target: { value: "/mine.csv" } });
    await user.click(screen.getByRole("button", { name: "Load" }));
    await settle();
    server.active = null;
    await jobDone();
    await unlocked();
    await settle();
    expect(await pathInput(user)).toHaveValue("/mine.csv");
    expect(server.sent[0]).toEqual({ call: "load", body: "/mine.csv" });
  });

  it("opens a stored blocked split without writing its cutoffs anew", async () => {
    server.config = {
      ...copy(CONFIG),
      split: {
        method: "blocked_group_kfold",
        blocks: {
          col: "period",
          cutoffs: ["p2", "p3"],
          mode: "sliding",
          train_window: 2,
        },
        groups: { col: "a", n_splits: 3, stratify: false },
      },
    };
    openPage();
    await unlocked();
    expect(await screen.findByTestId("cutoff-p2")).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await settle();
    expect(server.sent).toEqual([]);
  });

  it("completes a config without metrics once, and not during the lock", async () => {
    server.config = { ...copy(CONFIG), evaluation: { metrics: [] } };
    server.active = RUNNING;
    openPage();
    await shown();
    await settle();
    expect(server.sent).toEqual([]);
    expect(mockToast.info).toHaveBeenCalledTimes(0);

    server.active = null;
    await jobDone();
    await unlocked();
    await settle();
    expect(server.sent).toHaveLength(1);
    expect(server.config).toMatchObject({
      evaluation: { metrics: ["auc", "logloss"] },
    });
    expect(mockToast.info).toHaveBeenCalledTimes(0);
  });
});

describe("edits around the lock", () => {
  it("a Fit sends the edit made just before it first", async () => {
    openPage();
    await unlocked();
    await settle();
    fireEvent.change(folds(), { target: { value: "8" } });
    fireEvent.blur(folds());
    fireEvent.keyDown(document.body, { key: "Enter", ctrlKey: true });
    await waitFor(() => expect(page.results.jobId).toBe("job_mine"));
    await settle();

    expect(server.sent.map(({ call }) => call)).toEqual(["PUT /config", "fit"]);
    for (const { body } of server.sent) {
      expect(body).toMatchObject({ split: { n_splits: 8 } });
    }
    expect(mockToast.info).toHaveBeenCalledTimes(0);
  });

  it("an edit the server refuses is reported once and not shown as saved", async () => {
    openPage();
    await unlocked();
    await settle();
    // A job of another tab, which this page has not heard of.
    server.active = RUNNING;
    fireEvent.change(folds(), { target: { value: "8" } });
    fireEvent.blur(folds());
    await waitFor(() => expect(mockToast.info).toHaveBeenCalledTimes(1));
    expect(mockToast.info).toHaveBeenCalledWith(
      "Config is locked while a job is running",
    );
    await waitFor(() => expect(folds()).toBeDisabled());
    await settle();
    expect(server.sent).toHaveLength(1);

    server.active = null;
    await jobDone();
    await unlocked();
    await settle();
    expect(folds()).toHaveValue("5");
    expect(server.sent).toHaveLength(1);
    expect(mockToast.info).toHaveBeenCalledTimes(1);
  });

  it("loading data under a paused Tune keeps the config", async () => {
    server.active = PAUSED;
    server.hasData = false; // the server was restarted
    openPage();
    const path = await pathInput(userEvent.setup());
    await waitFor(() => expect(path).toBeEnabled());
    fireEvent.change(path, { target: { value: "/data.csv" } });
    await userEvent.click(screen.getByRole("button", { name: "Load" }));
    await settle();
    expect(server.sent).toEqual([{ call: "load", body: "/data.csv" }]);

    server.active = null;
    await jobDone();
    await unlocked();
    await settle();
    expect(folds()).toHaveValue("5");
    expect(server.sent).toHaveLength(1);
    expect(server.config).toEqual(CONFIG);
  });
});
