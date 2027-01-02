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
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { useWorkspaceLockState } from "@/hooks/workspaceLockContext";
import { waitForWorkspace } from "@/test/helpers";
import {
  CONFIG,
  copy,
  hold,
  PAUSED,
  RUNNING,
  replaceContents,
  resetServer,
  server,
} from "@/test/workspaceServer";
import { WorkspacePage } from "./WorkspacePage";

type Config = Record<string, unknown>;

const { page, mockToast } = vi.hoisted(() => ({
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

vi.mock("sonner", () => ({ toast: mockToast }));

vi.mock("@/api/workspace", async () => {
  return (await import("@/test/workspaceServer")).workspaceApi;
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

vi.mock("@/components/workspace/ResultsPanel", () => ({
  ResultsPanel: (props: Record<string, unknown>) => {
    page.results = props;
    page.locked = useWorkspaceLockState().configLocked;
    return null;
  },
}));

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
  await waitForWorkspace();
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
  resetServer();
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
      expect(screen.getByRole("status")).toHaveTextContent(
        "Loading the Workspace...",
      );
      expect(screen.queryByRole("region", { name: "Data region" })).toBeNull();
      fireEvent.keyDown(document.body, { key: "Enter", ctrlKey: true });
      fireEvent.keyDown(document.body, {
        key: "Enter",
        ctrlKey: true,
        shiftKey: true,
      });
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
    replaceContents({
      path: "/theirs.csv",
      config: { ...copy(CONFIG), data: { path: "/theirs.csv", target: "y" } },
    });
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

  it("takes over data that came while older data was being read", async () => {
    server.active = RUNNING;
    openPage();
    await shown();
    await settle();
    const theirs = (path: string) => {
      replaceContents({
        path,
        columns: ["a", `only_${path[1]}`, "y"],
        config: { ...copy(CONFIG), data: { path, target: "y" } },
      });
    };
    const older = hold("columns");
    theirs("/b.csv");
    server.active = null;
    await jobDone();
    await settle();
    const newer = hold("columns");
    theirs("/c.csv");
    await jobDone();
    await settle();
    older();
    await settle();
    expect(page.locked).toBe(true);
    newer();
    await unlocked();
    await settle();
    expect(await pathInput(userEvent.setup())).toHaveValue("/c.csv");
    expect(screen.getAllByText(/only_c/).length).toBeGreaterThan(0);
    expect(server.sent).toEqual([]);

    fireEvent.change(folds(), { target: { value: "4" } });
    fireEvent.blur(folds());
    await waitFor(() => expect(server.sent).toHaveLength(1));
    expect(server.sent[0].body).toMatchObject({ data: { path: "/c.csv" } });
  });

  it.each([false, true])(
    "a reset during the unlock leaves nothing to land after it (read fails: %s)",
    async (fails) => {
      server.active = RUNNING;
      openPage();
      await shown();
      await settle();
      const release = hold("columns");
      replaceContents({ path: "/b.csv" });
      server.columns = ["a", "only_b", "y"];
      server.config = {
        ...copy(CONFIG),
        data: { path: "/b.csv", target: "y" },
      };
      server.active = null;
      await jobDone();
      await settle();
      // Another client resets the workspace while B is read.
      replaceContents({ path: null, config: {} });
      server.columnsFail = fails;
      await jobDone();
      await settle();
      await unlocked();
      expect(screen.queryAllByText(/only_b/)).toHaveLength(0);
      release();
      // The old read leaves the reopened Workspace unlocked.
      await waitFor(() => expect(page.locked).toBe(false), { timeout: 4000 });
      await settle();
      expect(server.sent).toEqual([]);
      const target = screen.getByRole("combobox", { name: /target/i });
      expect(target).toBeDisabled();
      expect(target).not.toHaveTextContent(/^y$/);
      expect(screen.queryAllByText(/only_b/)).toHaveLength(0);
      const user = userEvent.setup();
      const path = await pathInput(user);
      expect(path).toHaveValue("");

      server.columnsFail = false;
      server.columns = ["a", "only_d", "y"];
      fireEvent.change(path, { target: { value: "/d.csv" } });
      await user.click(screen.getByRole("button", { name: "Load" }));
      await settle();
      expect(server.sent[0]).toEqual({ call: "load", body: "/d.csv" });
      expect(path).toHaveValue("/d.csv");
      await user.click(target);
      expect(
        await screen.findByRole("option", { name: /only_d/ }),
      ).toBeVisible();
      expect(screen.queryByRole("option", { name: /only_b/ })).toBeNull();
    },
  );

  it.each([false, true])(
    "data still being read when the workspace is cleared is not shown (read fails: %s)",
    async (fails) => {
      const release = hold("columns");
      server.active = RUNNING;
      server.columns = ["a", "only_b", "y"];
      openPage();
      await settle();
      server.active = null;
      replaceContents({ path: null, config: {} });
      server.columnsFail = fails;
      await jobDone();
      await settle();
      release();
      await waitFor(() => expect(page.locked).toBe(false), { timeout: 4000 });
      await settle();
      expect(screen.getByRole("combobox", { name: /target/i })).toBeDisabled();
      expect(screen.queryAllByText(/only_b/)).toHaveLength(0);
      expect(await pathInput(userEvent.setup())).toHaveValue("");
      expect(server.sent).toEqual([]);
    },
  );

  it("a read that failed before the workspace was cleared leaves nothing", async () => {
    server.columnsFail = true;
    openPage();
    await settle();
    expect(page.locked).toBe(true);
    replaceContents({ path: null, config: {} });
    await jobDone();
    await waitFor(() => expect(page.locked).toBe(false), { timeout: 4000 });
    await settle();
    expect(screen.getByRole("combobox", { name: /target/i })).toBeDisabled();
    expect(await pathInput(userEvent.setup())).toHaveValue("");
    expect(server.sent).toEqual([]);
  });

  it("a page without data reads the config once", async () => {
    replaceContents({ path: null, config: {} });
    openPage();
    await unlocked();
    await settle();
    expect(server.configReads).toBe(1);
  });

  it("a load that failed after the workspace was cleared leaves nothing", async () => {
    server.active = PAUSED;
    server.hasData = false; // the server was restarted
    openPage();
    const path = await pathInput(userEvent.setup());
    await waitFor(() => expect(path).toBeEnabled());
    const release = hold("columns");
    fireEvent.change(path, { target: { value: "/data.csv" } });
    await userEvent.click(screen.getByRole("button", { name: "Load" }));
    await settle();
    expect(screen.getAllByRole("table")).toHaveLength(1); // the preview
    server.active = null;
    replaceContents({ path: null, config: {} });
    server.columnsFail = true;
    await jobDone();
    await settle();
    release();
    await waitFor(() => expect(page.locked).toBe(false), { timeout: 4000 });
    await settle();
    expect(screen.queryAllByText(/50 rows/)).toHaveLength(0);
    expect(screen.queryAllByRole("table")).toHaveLength(0);
    expect(screen.getByRole("combobox", { name: /target/i })).toBeDisabled();
    expect(server.sent).toEqual([{ call: "load", body: "/data.csv" }]);
    server.columnsFail = false;
    const currentPath = await pathInput(userEvent.setup());
    fireEvent.change(currentPath, { target: { value: "/d.csv" } });
    await userEvent.click(screen.getByRole("button", { name: "Load" }));
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: /target/i })).toBeEnabled(),
    );
  });

  async function uploadThenReset(typedPaths: string[], hasData = false) {
    server.active = PAUSED;
    server.hasData = hasData;
    openPage();
    const user = userEvent.setup();

    await screen.findByTestId("paused-info-bar");
    if (hasData) {
      await shown();
      await settle();
      expect(await pathInput(user)).toHaveValue("/data.csv");
      expect(screen.getAllByRole("table")).toHaveLength(1);
    }
    await user.click(screen.getByText("Upload"));
    const file = screen.getByLabelText("Drop CSV/Parquet or click to upload");
    await waitFor(() => expect(file).toBeEnabled());
    const release = hold("columns");
    await user.upload(file, new File(["a\n1"], "new.csv"));
    await screen.findByRole("table");
    expect(file).toBeDisabled();
    for (const typedPath of typedPaths) {
      await user.click(screen.getByText("Path"));
      expect(
        screen.queryByPlaceholderText("/path/to/data.csv"),
        `Cannot enter ${typedPath} while the upload is running`,
      ).toBeNull();
    }

    server.active = null;
    replaceContents({ path: null, config: {} });
    server.columnsFail = true;
    await jobDone();
    await settle();
    expect(page.locked).toBe(true);
    release();
    await waitFor(() => expect(page.locked).toBe(false), { timeout: 4000 });
    await settle();
    expect(await pathInput(user)).toHaveValue("");
    expect(screen.queryAllByText(/50 rows/)).toHaveLength(0);
    expect(screen.queryAllByRole("table")).toHaveLength(0);
    expect(screen.getByRole("combobox", { name: /target/i })).toBeDisabled();
    expect(server.sent).toEqual([{ call: "upload" }]);
  }

  it("a failed upload clears the unedited path after the workspace was cleared", async () => {
    await uploadThenReset([]);
  }, 10_000);

  it("a failed upload blocks typed text and opens an empty path after reset", async () => {
    await uploadThenReset(["/typed.csv"]);
  }, 10_000);

  it("a failed upload blocks re-entry of the upload path before reset", async () => {
    await uploadThenReset(["/typed.csv", "/new.csv"]);
  }, 10_000);

  it("a failed upload blocks re-entry of the earlier loaded path before reset", async () => {
    await uploadThenReset(["/data.csv"], true);
  }, 10_000);

  it("a successful path load clears the loaded path after the workspace was cleared", async () => {
    server.active = PAUSED;
    openPage();
    await shown();
    await settle();
    const user = userEvent.setup();
    const path = await pathInput(user);
    expect(path).toHaveValue("/data.csv");
    fireEvent.change(path, { target: { value: "/mine.csv" } });
    await user.click(screen.getByRole("button", { name: "Load" }));
    await waitFor(() => expect(mockToast.success).toHaveBeenCalledTimes(1));
    expect(path).toHaveValue("/mine.csv");
    expect(screen.getAllByRole("table")).toHaveLength(1);

    server.active = null;
    replaceContents({ path: null, config: {} });
    await jobDone();
    await unlocked();
    await settle();
    expect(await pathInput(user)).toHaveValue("");
    expect(screen.queryAllByText(/50 rows/)).toHaveLength(0);
    expect(screen.queryAllByRole("table")).toHaveLength(0);
    expect(screen.getByRole("combobox", { name: /target/i })).toBeDisabled();
    expect(server.sent).toEqual([{ call: "load", body: "/mine.csv" }]);
  });

  it("a read crossed by a refused load leaves nothing after a reset", async () => {
    server.active = PAUSED;
    const release = hold("columns");
    openPage();
    await screen.findByText(/50 rows/);
    const path = await pathInput(userEvent.setup());
    server.active = RUNNING;
    fireEvent.change(path, { target: { value: "/other.csv" } });
    await userEvent.click(screen.getByRole("button", { name: "Load" }));
    await settle();
    expect(server.sent).toEqual([{ call: "load", body: "/other.csv" }]);
    server.active = null;
    replaceContents({ path: null, config: {} });
    release();
    await jobDone();
    await waitFor(() => expect(page.locked).toBe(false), { timeout: 4000 });
    await settle();
    expect(screen.queryAllByText(/50 rows/)).toHaveLength(0);
    expect(screen.getByRole("combobox", { name: /target/i })).toBeDisabled();
    expect(server.sent).toHaveLength(1);
  });

  it("shows other data that no config names", async () => {
    server.active = RUNNING;
    openPage();
    await shown();
    await settle();
    replaceContents({ path: "/new.csv" });
    server.config = {};
    server.active = null;
    await jobDone();
    await unlocked();
    await settle();
    expect(screen.getByRole("combobox", { name: /target/i })).toBeEnabled();
    expect(await pathInput(userEvent.setup())).toHaveValue("/new.csv");
    expect(server.sent).toEqual([]);
  });

  it("takes over a config saved while its data was being read", async () => {
    server.active = RUNNING;
    openPage();
    await shown();
    await settle();
    const theirs = (exclude: string[]) => ({
      ...copy(CONFIG),
      data: { path: "/b.csv", target: "y" },
      features: { exclude, categorical: ["b"] },
    });
    const release = hold("columns");
    replaceContents({ path: "/b.csv" });
    server.config = theirs(["c"]);
    server.active = null;
    await jobDone();
    await settle();
    server.config = theirs(["a"]);
    await jobDone();
    await settle();
    release();
    await unlocked();
    await settle();
    expect(server.sent).toEqual([]);

    fireEvent.change(folds(), { target: { value: "4" } });
    fireEvent.blur(folds());
    await waitFor(() => expect(server.sent).toHaveLength(1));
    expect(server.sent[0].body).toMatchObject({
      features: { exclude: ["a"] },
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

  it.each([
    { stored: "numbers", cutoffs: [3], values: ["3", "1", "2"] },
    {
      stored: "values beyond the listed ones",
      cutoffs: ["p150"],
      values: ["p1", "p2", "__other__"],
    },
  ])("keeps stored cutoffs that are $stored", async ({ cutoffs, values }) => {
    const blocks = { col: "period", cutoffs, mode: "sliding", train_window: 2 };
    server.values = values;
    server.config = {
      ...copy(CONFIG),
      split: {
        method: "blocked_group_kfold",
        blocks,
        groups: { col: "a", n_splits: 3, stratify: false },
      },
    };
    openPage();
    await unlocked();
    await screen.findByTestId(`cutoff-${values[0]}`);
    await settle();
    expect(server.sent).toEqual([]);

    const editor = within(screen.getByTestId("blocked-group-kfold-editor"));
    const splits = editor.getByPlaceholderText("5");
    fireEvent.change(splits, { target: { value: "4" } });
    fireEvent.blur(splits);
    await waitFor(() => expect(server.sent).toHaveLength(1));
    expect(server.sent[0].body).toMatchObject({
      split: { blocks, groups: { n_splits: 4 } },
    });
  });

  it.each([
    { before: "no config", config: {} },
    {
      before: "the config of the same data",
      config: { ...copy(CONFIG), data: { path: "/mine.csv", target: "y" } },
    },
  ])(
    "takes over other data after a first manual load ($before)",
    async (way) => {
      server.hasData = false;
      server.config = copy(way.config);
      openPage();
      await unlocked();
      const user = userEvent.setup();
      const path = await pathInput(user);
      fireEvent.change(path, { target: { value: "/mine.csv" } });
      await user.click(screen.getByRole("button", { name: "Load" }));
      await settle();
      server.active = RUNNING;
      await jobDone();
      await waitFor(() => expect(folds()).toBeDisabled());

      // Once that job has ended, another tab loads and saves its own data.
      server.sent = [];
      replaceContents({ path: "/theirs.csv" });
      server.columns = ["y", "theirs_only"];
      server.config = {
        ...copy(CONFIG),
        data: { path: "/theirs.csv", target: "y" },
        features: { exclude: [], categorical: [] },
      };
      server.active = null;
      await jobDone();
      await waitFor(() => expect(folds()).toBeEnabled());
      expect(await pathInput(user)).toHaveValue("/theirs.csv");
      expect(screen.getAllByText("theirs_only").length).toBeGreaterThan(0);
      await settle();
      expect(server.sent).toEqual([]);

      fireEvent.change(folds(), { target: { value: "4" } });
      fireEvent.blur(folds());
      await waitFor(() => expect(server.sent).toHaveLength(1));
      expect(server.sent[0].body).toMatchObject({
        data: { path: "/theirs.csv", target: "y" },
        split: { n_splits: 4 },
      });
    },
  );

  it("stays locked while the data cannot be read, and tries again", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    server.active = RUNNING;
    server.columnsFail = true;
    openPage();
    await shown();
    server.active = null;
    await jobDone();
    await settle();
    expect(folds()).toBeDisabled();
    expect(server.sent).toEqual([]);

    server.columnsFail = false;
    await waitFor(() => expect(folds()).toBeEnabled(), { timeout: 5000 });
    await settle();
    expect(screen.getAllByText("period").length).toBeGreaterThan(0);
    expect(server.sent).toEqual([]);
  });

  it("lets other data be loaded when the server cannot show its own", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    server.columnsFail = true;
    openPage();
    const user = userEvent.setup();
    const path = await pathInput(user);
    await waitFor(() => expect(path).toBeEnabled());
    expect(path).toHaveValue("/data.csv");
    // Typed text survives the next attempts.
    fireEvent.change(path, { target: { value: "/other.csv" } });
    await new Promise((resolve) => setTimeout(resolve, 2500));
    expect(path).toHaveValue("/other.csv");
    expect(folds()).toBeDisabled();
    expect(server.sent).toEqual([]);

    server.columnsFail = false;
    await user.click(screen.getByRole("button", { name: "Load" }));
    // The next attempt of the unlock, within 2 s.
    await waitFor(() => expect(page.locked).toBe(false), { timeout: 4000 });
    await settle();
    expect(path).toHaveValue("/other.csv");
    // The selection is the one of the config, as after a reload.
    expect(server.sent).toEqual([{ call: "load", body: "/other.csv" }]);
  }, 10_000);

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

  it("a launch that waits for an edit gives both up for another tab's job", async () => {
    openPage();
    await unlocked();
    await settle();
    const release = hold("GET /config");
    fireEvent.change(folds(), { target: { value: "8" } });
    fireEvent.blur(folds());
    fireEvent.keyDown(document.body, { key: "Enter", ctrlKey: true });
    server.active = RUNNING;
    await jobDone(); // the page hears of the other job
    await screen.findByTestId("running-info-bar");
    release();
    await settle();
    expect(server.sent).toEqual([]);
    expect(folds()).toBeDisabled();
  });

  it("a launch that waited gives both up before the other job is rendered", async () => {
    openPage();
    await unlocked();
    await settle();
    const release = hold("GET /config");
    fireEvent.change(folds(), { target: { value: "8" } });
    fireEvent.blur(folds());
    fireEvent.keyDown(document.body, { key: "Enter", ctrlKey: true });
    // The other job ran and ended; the answer that names it comes late. The
    // edit goes on as soon as that answer is there, before the page renders.
    server.active = RUNNING;
    const rendered = page.results;
    const seen = vi.fn();
    const stop = queryClient.getQueryCache().subscribe(({ query }) => {
      const status = query.state.data as { active_job?: unknown } | undefined;
      if (!status?.active_job) return;
      stop();
      seen(page.results === rendered);
      server.active = null;
      server.config = {
        ...copy(CONFIG),
        features: { exclude: ["a"], categorical: ["b"] },
      };
      release();
    });
    await jobDone();
    await settle();
    expect(seen).toHaveBeenCalledTimes(1);
    expect(seen).toHaveBeenCalledWith(true);
    await unlocked();
    await settle();
    expect(server.sent).toEqual([]);

    fireEvent.change(folds(), { target: { value: "4" } });
    fireEvent.blur(folds());
    await waitFor(() => expect(server.sent).toHaveLength(1));
    expect(server.sent[0].body).toMatchObject({
      features: { exclude: ["a"] },
      split: { n_splits: 4 },
    });
  });

  it("a launch begun before the other job is rendered is not sent", async () => {
    openPage();
    await unlocked();
    await settle();
    const release = hold("GET /config");
    fireEvent.change(folds(), { target: { value: "8" } });
    fireEvent.blur(folds());
    server.active = RUNNING;
    const rendered = page.results;
    const seen = vi.fn();
    const stop = queryClient.getQueryCache().subscribe(({ query }) => {
      const status = query.state.data as { active_job?: unknown } | undefined;
      if (!status?.active_job) return;
      stop();
      seen(page.results === rendered);
      document.body.dispatchEvent(
        new KeyboardEvent("keydown", {
          key: "Enter",
          ctrlKey: true,
          bubbles: true,
        }),
      );
      server.active = null;
      release();
    });
    await jobDone();
    await settle();
    expect(server.sent).toEqual([]);
    await jobDone();
    await unlocked();
    await settle();
    expect(seen).toHaveBeenCalledTimes(1);
    expect(seen).toHaveBeenCalledWith(true);
    expect(server.sent).toEqual([]);
  });

  it("a launch that waited gives both up also when the other job has ended", async () => {
    openPage();
    await unlocked();
    await settle();
    const release = hold("GET /config");
    fireEvent.change(folds(), { target: { value: "8" } });
    fireEvent.blur(folds());
    fireEvent.keyDown(document.body, { key: "Enter", ctrlKey: true });
    // Another tab saves another setting and starts a job, which ends.
    server.config = { ...copy(CONFIG), evaluation: { metrics: ["logloss"] } };
    server.active = RUNNING;
    await jobDone();
    await screen.findByTestId("running-info-bar");
    server.active = null;
    await jobDone();
    await settle();
    release();
    await unlocked();
    await settle();
    expect(server.sent).toEqual([]);
    expect(folds()).toHaveValue("5");

    fireEvent.change(folds(), { target: { value: "4" } });
    fireEvent.blur(folds());
    await waitFor(() => expect(server.sent).toHaveLength(1));
    expect(server.sent[0].body).toMatchObject({
      split: { n_splits: 4 },
      evaluation: { metrics: ["logloss"] },
    });
  });

  it.each([
    {
      what: "the model metric",
      config: { model: { name: "lgbm", params: { objective: "binary" } } },
      done: { model: { params: { metric: ["auc"] } } },
    },
    {
      what: "the evaluation metrics",
      config: { evaluation: { metrics: [] } },
      done: { evaluation: { metrics: ["auc", "logloss"] } },
    },
    {
      what: "the inner split of the Tune",
      config: {},
      tab: "Tune",
      done: { model: { params: { inner_valid: "holdout" } } },
    },
  ])("does not report a refused completion of $what", async (way) => {
    server.config = { ...copy(CONFIG), ...way.config };
    server.rival = !way.tab;
    openPage();
    if (way.tab) {
      await unlocked();
      await settle();
      server.rival = true;
      await userEvent.click(screen.getByRole("tab", { name: way.tab }));
    }
    await screen.findByTestId("running-info-bar");
    await settle();
    expect(server.sent).toHaveLength(1);
    expect(mockToast.info).toHaveBeenCalledTimes(0);
    expect(mockToast.error).toHaveBeenCalledTimes(0);

    server.active = null;
    await jobDone();
    await unlocked();
    await settle();
    expect(server.sent).toHaveLength(2);
    expect(server.config).toMatchObject(way.done);
    expect(mockToast.info).toHaveBeenCalledTimes(0);
  });

  it.each(["mouse", "keyboard"])(
    "a file picked by %s after the lock began changes nothing",
    async (by) => {
      openPage();
      await unlocked();
      const user = userEvent.setup();
      await pathInput(user);
      await user.click(screen.getByRole("button", { name: "Browse" }));
      const file = await screen.findByRole("button", { name: /other\.csv/ });
      server.active = RUNNING;
      await jobDone();
      await screen.findByTestId("running-info-bar");
      if (by === "mouse") {
        fireEvent.click(file);
      } else {
        file.focus();
        await user.keyboard("{Enter}");
      }
      await settle();
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(screen.getByPlaceholderText("/path/to/data.csv")).toHaveValue(
        "/data.csv",
      );

      server.active = null;
      await jobDone();
      await unlocked();
      expect(screen.queryByRole("dialog")).toBeNull();
      fireEvent.change(folds(), { target: { value: "4" } });
      fireEvent.blur(folds());
      await waitFor(() => expect(server.sent).toHaveLength(1));
      expect(server.sent[0].body).toMatchObject({
        data: { path: "/data.csv", target: "y" },
      });
    },
  );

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

const editFolds = async (value: string) => {
  fireEvent.change(folds(), { target: { value } });
  fireEvent.blur(folds());
  await settle();
};
const puts = () =>
  server.sent.flatMap(({ call, body }) =>
    call === "PUT /config" ? [body as Record<string, never>] : [],
  );

describe("the data on the page and the config that is saved", () => {
  it.each([
    ["refused", RUNNING],
    ["only typed", PAUSED],
  ])("a path that was %s is not saved", async (_, holder) => {
    server.active = holder === PAUSED ? PAUSED : null;
    openPage();
    await shown();
    if (holder === RUNNING) await unlocked();
    await settle();
    const user = userEvent.setup();
    const path = await pathInput(user);
    server.active = holder; // from another tab
    fireEvent.change(path, { target: { value: "/b.csv" } });
    if (holder === RUNNING) {
      await user.click(screen.getByRole("button", { name: "Load" }));
      await waitFor(() => expect(folds()).toBeDisabled());
    }
    server.active = null;
    await jobDone();
    await unlocked();
    await settle();
    expect(path).toHaveValue("/data.csv");
    await editFolds("4");
    expect(puts()).toHaveLength(1);
    expect(puts()[0]).toMatchObject({ data: { path: "/data.csv" } });
  });

  it("a load the page could not show at first keeps its own path", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    server.columnsFail = true;
    openPage();
    const user = userEvent.setup();
    const path = await pathInput(user);
    await waitFor(() => expect(path).toBeEnabled());
    fireEvent.change(path, { target: { value: "/other.csv" } });
    await user.click(screen.getByRole("button", { name: "Load" }));
    await settle();
    server.columnsFail = false;
    server.columns = ["a", "b", "period", "y", "other_only"];
    await waitFor(() => expect(page.locked).toBe(false), { timeout: 6000 });
    await settle();
    expect(await pathInput(user)).toHaveValue("/other.csv");
    expect(screen.getAllByText("other_only").length).toBeGreaterThan(0);
    await editFolds("4");
    expect(puts()).toHaveLength(1);
    expect(puts()[0]).toMatchObject({ data: { path: "/other.csv" } });
  }, 10_000);

  it("a late answer about older data changes nothing", async () => {
    server.active = RUNNING;
    server.columns = ["a", "b", "period", "y", "mine_only"];
    const release = hold("columns");
    openPage();
    await settle();
    server.active = null;
    server.columns = ["a", "b", "period", "y", "theirs_only"];
    replaceContents({ path: "/theirs.csv" });
    server.config = {
      ...copy(CONFIG),
      data: { path: "/theirs.csv", target: "y" },
    };
    hold("columns")(); // later answers are not kept back
    await jobDone();
    await unlocked();
    await settle();
    release();
    await settle();
    expect(await pathInput(userEvent.setup())).toHaveValue("/theirs.csv");
    expect(screen.queryAllByText("mine_only")).toHaveLength(0);
    await editFolds("4");
    expect(puts()).toHaveLength(1);
    expect(puts()[0]).toMatchObject({ data: { path: "/theirs.csv" } });
  });

  it("a load that ends after the unlock is named in the field", async () => {
    server.active = PAUSED;
    openPage();
    await shown();
    await settle();
    const user = userEvent.setup();
    const path = await pathInput(user);
    const release = hold("load");
    fireEvent.change(path, { target: { value: "/mine.csv" } });
    await user.click(screen.getByRole("button", { name: "Load" }));
    server.active = null;
    await jobDone();
    expect(path).toBeDisabled();
    release();
    await unlocked();
    await waitFor(() => expect(path).toBeEnabled());
    expect(path).toHaveValue("/mine.csv");
  });

  it("the path of an imported config is not taken for other data", async () => {
    openPage();
    await unlocked();
    await settle();
    server.imported = {
      ...copy(CONFIG),
      data: { path: "/x.csv", target: "y" },
    };
    const inputs = document.querySelectorAll('input[type="file"]');
    for (const input of inputs) {
      fireEvent.change(input, {
        target: { files: [new File(["a: 1"], "c.yaml")] },
      });
    }
    await settle();
    expect(server.config).toMatchObject({ data: { path: "/x.csv" } });
    server.active = RUNNING;
    await jobDone();
    await waitFor(() => expect(folds()).toBeDisabled());
    server.active = null;
    await jobDone();
    await unlocked();
    await settle();
    expect(await pathInput(userEvent.setup())).toHaveValue("/data.csv");
  });

  it("a blocked split keeps its number of splits over a lock", async () => {
    server.config = {
      ...copy(CONFIG),
      split: {
        method: "blocked_group_kfold",
        blocks: { col: "period", cutoffs: ["p3"], mode: "expanding" },
        groups: { col: "a", n_splits: 4 },
      },
    };
    server.active = RUNNING;
    openPage();
    await screen.findByTestId("cutoff-p3");
    server.active = null;
    await jobDone();
    await unlocked();
    await settle();
    expect(server.sent).toEqual([]);
    await userEvent.click(screen.getByText(/^sliding$/i));
    await settle();
    expect(puts()).toHaveLength(1);
    expect(puts()[0]).toMatchObject({
      split: { blocks: { mode: "sliding" }, groups: { n_splits: 4 } },
    });
  });

  it("other data of another tab is shown without a new config too", async () => {
    server.active = RUNNING;
    openPage();
    await shown();
    await settle();
    replaceContents({ path: "/theirs.csv" });
    server.columns = ["a", "b", "period", "y", "theirs_only"];
    server.active = null;
    await jobDone();
    await unlocked();
    await settle();
    expect(screen.getAllByText("theirs_only").length).toBeGreaterThan(0);
    expect(server.sent).toEqual([]);
  });

  it("a preset for another block column keeps its cutoffs", async () => {
    const blocks = (col: string, cutoffs: string[]) => ({
      method: "blocked_group_kfold",
      blocks: { col, cutoffs, mode: "expanding" },
      groups: { col: "a", n_splits: 3 },
    });
    server.config = {
      ...copy(CONFIG),
      split: blocks("period", ["old2", "old3"]),
    };
    localStorage.setItem(
      "lizystudio-config-presets",
      JSON.stringify([
        {
          name: "mine",
          createdAt: "x",
          config: { ...CONFIG, split: blocks("b", ["p1", "p3"]) },
        },
      ]),
    );
    openPage();
    await unlocked();
    await settle();
    const user = userEvent.setup();
    await user.click(screen.getByText(/^k-?fold$/i));
    await settle();
    await user.click(screen.getByRole("button", { name: /load preset/i }));
    await user.click(await screen.findByRole("menuitem", { name: /mine/ }));
    await settle();
    await settle();
    expect(server.config.split).toMatchObject({
      blocks: { col: "b", cutoffs: ["p1", "p3"] },
    });
  });
});

describe("refusals", () => {
  it("a launch does not follow the refusal of its own edit", async () => {
    openPage();
    await unlocked();
    await settle();
    server.active = RUNNING; // from another tab
    const release = hold("status");
    fireEvent.change(folds(), { target: { value: "8" } });
    fireEvent.blur(folds());
    fireEvent.keyDown(document.body, { key: "Enter", ctrlKey: true });
    await settle();
    expect(server.sent.map(({ call }) => call)).toEqual(["PUT /config"]);
    release();
    await settle();
    expect(mockToast.info).toHaveBeenCalledTimes(1);
  });

  it("an edit refused in the next lock is reported again", async () => {
    openPage();
    await unlocked();
    await settle();
    server.active = RUNNING;
    await editFolds("8");
    expect(mockToast.info).toHaveBeenCalledTimes(1);
    server.active = null;
    await jobDone();
    await unlocked();
    await settle();

    const release = hold("GET /config");
    fireEvent.change(folds(), { target: { value: "9" } });
    fireEvent.blur(folds());
    server.active = RUNNING;
    await jobDone();
    await screen.findByTestId("running-info-bar");
    release();
    await settle();
    // 2 calls: one for each refused edit
    expect(mockToast.info).toHaveBeenCalledTimes(2);
  });
});
