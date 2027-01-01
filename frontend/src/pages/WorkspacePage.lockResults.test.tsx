/**
 * P-0129: the Workspace lock with the real Results panel beside the real Data
 * and Model panels, so every control is the one the user sees.
 *
 * Nothing here looks into the lock itself: a control is found first, and only
 * then tried, so a missing control fails the test instead of passing it.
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
import { waitForWorkspace } from "@/test/helpers";
import {
  CONFIG,
  hold,
  PAUSED,
  RUNNING,
  resetServer,
  server,
} from "@/test/workspaceServer";
import { WorkspacePage } from "./WorkspacePage";

const { mockToast } = vi.hoisted(() => ({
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
vi.mock("@/api/jobs", async () => {
  return (await import("@/test/workspaceServer")).jobsApi;
});
vi.mock("@/api/websocket", () => ({ connectJobProgress: () => () => {} }));
vi.mock("@/components/workspace/PlotSection", () => ({
  PlotSection: () => null,
}));
vi.mock("@/components/workspace/PlotlyChart", () => ({
  PlotlyChart: () => null,
}));
vi.mock("@/components/ui/resizable", () => ({
  ResizablePanelGroup: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  ResizablePanel: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  ResizableHandle: () => null,
}));

type User = ReturnType<typeof userEvent.setup>;

let queryClient: QueryClient;

const openPage = (url = "/") =>
  render(
    <QueryClientProvider client={queryClient}>
      <TooltipProvider>
        <MemoryRouter initialEntries={[url]}>
          <WorkspacePage />
        </MemoryRouter>
      </TooltipProvider>
    </QueryClientProvider>,
  );

const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 60));
  });
const button = (name: string | RegExp) => screen.getByRole("button", { name });
/** An open dialog hides the page from roles, not from the eye. */
const folds = () =>
  screen.getByRole("textbox", { name: "Folds", hidden: true });
const retune = () => button("Re-tune with additional trials");
const resume = () => button("Resume tuning from checkpoint");
/** Coming back to the window asks for the status again. */
const comeBack = () =>
  act(async () => {
    document.dispatchEvent(new Event("visibilitychange", { bubbles: true }));
  });

/** Mouse and keyboard; both reach a control only when it is enabled. */
async function tryControl(user: User, control: HTMLElement) {
  await user.click(control);
  control.focus();
  await user.keyboard("{Enter} ");
}

/** Every control inside the form is off, so its values cannot be changed. */
function expectFormOff() {
  const form = screen.getByTestId("config-form-area");
  expect(form).toBeDisabled();
  const controls = form.querySelectorAll("input, button[role], select");
  expect(controls.length).toBeGreaterThan(0);
  for (const control of controls) expect(control).toBeDisabled();
}

beforeEach(() => {
  vi.clearAllMocks();
  resetServer();
  localStorage.setItem(
    "lizystudio-config-presets",
    JSON.stringify([
      {
        name: "mine",
        config: { ...CONFIG, split: { method: "kfold", n_splits: 3 } },
        createdAt: "2026-01-01T00:00:00Z",
      },
    ]),
  );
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
  localStorage.clear();
});

describe("the controls of a locked page", () => {
  describe.each([
    { lock: "a running job", active: RUNNING, status: "ok" as const },
    { lock: "a paused Tune", active: PAUSED, status: "ok" as const },
    {
      lock: "a first status that never arrives",
      active: null,
      status: "never" as const,
    },
  ])("$lock", ({ active, status }) => {
    beforeEach(() => {
      server.active = active;
      server.status = status;
    });

    it.each([
      { job: "job_tuned", launches: [retune, () => button(/Apply to Fit/)] },
      { job: "job_failed", launches: [resume] },
    ])("$job: the launches and writes are off", async ({ job, launches }) => {
      const user = userEvent.setup();
      openPage(`/?job_id=${job}`);
      if (status === "never") {
        expect(server.statusReads).toBe(1);
        expect(screen.getByRole("status")).toHaveTextContent(
          "Loading the Workspace...",
        );
        expect(screen.queryAllByRole("region")).toHaveLength(0);
        expect(screen.queryAllByRole("button")).toHaveLength(0);
        expect(screen.queryByTestId("config-form-area")).toBeNull();
        expect(screen.queryByRole("dialog")).toBeNull();
        expect(screen.queryByRole("menuitem")).toBeNull();
        await user.keyboard("{Control>}{Enter}{/Control}");
        await user.keyboard("{Control>}{Shift>}{Enter}{/Shift}{/Control}");
        await settle();
        expect(server.configReads).toBe(0);
        expect(server.sent).toEqual([]);
        expect(mockToast.error).toHaveBeenCalledTimes(0);
        expect(mockToast.info).toHaveBeenCalledTimes(0);
        return;
      }
      await waitForWorkspace();
      await waitFor(() => expect(launches[0]()).toBeVisible());
      await screen.findByTestId("config-form-area");
      await settle();

      for (const find of launches) {
        expect(find()).toBeDisabled();
        await tryControl(user, find());
      }
      expect(screen.queryByRole("dialog")).toBeNull();
      for (const name of ["Load preset", "Undo", "Redo", /Import YAML/]) {
        expect(button(name)).toBeDisabled();
        await tryControl(user, button(name));
      }
      expect(screen.queryByRole("menuitem")).toBeNull();

      for (const tab of ["Tune", "Fit"]) {
        await user.click(screen.getByRole("tab", { name: tab }));
        const start = button(active === RUNNING ? "Running..." : tab);
        expect(start).toBeDisabled();
        await tryControl(user, start);
        expectFormOff();
      }
      await user.keyboard("{Control>}{Enter}{/Control}");
      await user.keyboard("{Control>}{Shift>}{Enter}{/Shift}{/Control}");
      await settle();
      expect(server.sent).toEqual([]);
      expect(mockToast.error).toHaveBeenCalledTimes(0);
      expect(mockToast.info).toHaveBeenCalledTimes(0);
    });
  });

  it("the Data panel is off too", async () => {
    server.active = RUNNING;
    const user = userEvent.setup();
    openPage();
    await waitForWorkspace();
    await screen.findByTestId("running-info-bar");
    await settle();
    await user.click(screen.getByText("Path"));
    const source = screen.getByPlaceholderText("/path/to/data.csv");
    for (const control of [
      source,
      folds(),
      button("Browse"),
      button("Load"),
      ...screen.getAllByRole("combobox"),
    ]) {
      expect(control).toBeDisabled();
      await tryControl(user, control);
    }
    await settle();
    expect(server.sent).toEqual([]);
  });

  it("what only reads stays usable", async () => {
    server.active = RUNNING;
    const user = userEvent.setup();
    const open = vi.spyOn(window, "open").mockImplementation(() => null);
    openPage("/?job_id=job_tuned");
    await waitForWorkspace();
    await screen.findByTestId("running-info-bar");

    // The results of the older job.
    expect(await screen.findByText("auc: 0.8765")).toBeVisible();
    expect(screen.getByText("learning_rate")).toBeVisible();

    await user.click(button(/Export YAML/));
    await user.click(button(/Export Code/));
    // 2 calls: the config and the job's code
    expect(open).toHaveBeenCalledTimes(2);
    open.mockRestore();

    await user.click(button(/Raw Config/));
    const raw = await screen.findByRole("dialog");
    expect(raw).toHaveTextContent("n_splits: 5");
    await user.keyboard("{Escape}");

    await user.click(button(/Save Preset/));
    const dialog = within(await screen.findByRole("dialog"));
    await user.type(dialog.getByRole("textbox"), "theirs");
    await user.click(dialog.getByRole("button", { name: /^save/i }));
    expect(localStorage.getItem("lizystudio-config-presets")).toContain(
      "theirs",
    );

    // Another job of the lineage.
    await user.click(button(/job_failed/));
    expect(await screen.findByText("boom")).toBeVisible();
    expect(folds()).toBeDisabled();
    expect(server.sent).toEqual([]);
  });
});

describe("a failed cancel", () => {
  it("does not unlock; the end of the job does", async () => {
    server.cancelFails = true;
    const user = userEvent.setup();
    openPage();
    await waitForWorkspace();
    await waitFor(() => expect(folds()).toBeEnabled());
    await settle();
    await user.keyboard("{Control>}{Enter}{/Control}");
    await waitFor(() => expect(server.active?.job_id).toBe("job_mine"));
    await user.click(await screen.findByRole("button", { name: /^Cancel$/ }));
    expect(folds()).toBeDisabled();

    await user.click(
      await screen.findByRole("button", { name: /Yes, Cancel/ }),
    );
    await waitFor(() => expect(server.cancels).toBe(1));
    await settle();
    expect(server.active?.job_id).toBe("job_mine");
    expect(folds()).toBeDisabled();
    expect(screen.getByTestId("running-info-bar")).toBeVisible();
    expect(mockToast.error).toHaveBeenCalledTimes(1);

    server.active = null;
    server.jobs.job_mine.status = "completed";
    await comeBack();
    await waitFor(() => expect(folds()).toBeEnabled());
    expect(server.sent.map(({ call }) => call)).toEqual(["fit"]);
  });
});

describe("Re-tune and Resume", () => {
  const ways = [
    { job: "job_tuned", open: retune, start: "Start Re-tune", call: "re-tune" },
    { job: "job_failed", open: resume, start: "Start Resume", call: "resume" },
  ];

  it.each(ways)(
    "$call sends the edit made just before it first",
    async (way) => {
      const user = userEvent.setup();
      openPage(`/?job_id=${way.job}`);
      await waitForWorkspace();
      await waitFor(() => expect(way.open()).toBeEnabled());
      await settle();

      const release = hold("GET /config");
      fireEvent.change(folds(), { target: { value: "8" } });
      fireEvent.blur(folds());
      await user.click(way.open());
      await user.click(await screen.findByRole("button", { name: way.start }));
      // An open dialog hides the page from roles, not from the eye.
      const field = screen.getByRole("textbox", {
        name: "Folds",
        hidden: true,
      });
      expect(field).toBeDisabled();
      expect(server.sent).toEqual([]);

      const unlockedOnce = vi.fn();
      const observer = new MutationObserver(() => {
        if (!field.matches(":disabled")) unlockedOnce();
      });
      observer.observe(document.body, { subtree: true, attributes: true });
      release();
      await waitFor(() => expect(server.sent).toHaveLength(2));
      await screen.findByTestId("running-info-bar");
      await settle();
      observer.disconnect();

      expect(server.sent.map(({ call }) => call)).toEqual([
        "PUT /config",
        way.call,
      ]);
      expect(server.sent[0].body).toMatchObject({ split: { n_splits: 8 } });
      if (way.call === "resume") expect(server.sent[1].body).toEqual({});
      expect(field).toBeDisabled();
      expect(unlockedOnce).toHaveBeenCalledTimes(0);
      expect(mockToast.info).toHaveBeenCalledTimes(0);
      expect(mockToast.error).toHaveBeenCalledTimes(0);
    },
  );

  it("resumes a failed child without a trial-count input", async () => {
    server.jobs.job_failed.parent_job_id = "job_tuned";
    const user = userEvent.setup();
    openPage("/?job_id=job_failed");
    await waitForWorkspace();
    await waitFor(() => expect(resume()).toBeEnabled());
    await user.click(resume());
    expect(screen.getByRole("dialog").querySelector("input")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Start Resume" }));
    await screen.findByTestId("running-info-bar");
    await settle();
    expect(server.sent).toEqual([{ call: "resume", body: {} }]);
  });

  it("shows the Resume refusal from the server", async () => {
    const message =
      "The job keeps no study of its own. Start from the original job.";
    server.resumeError = message;
    const user = userEvent.setup();
    openPage("/?job_id=job_failed");
    await waitForWorkspace();
    await waitFor(() => expect(resume()).toBeEnabled());
    await user.click(resume());
    await user.click(screen.getByRole("button", { name: "Start Resume" }));
    await waitFor(() => expect(mockToast.error).toHaveBeenCalledTimes(1));
    expect(mockToast.error).toHaveBeenCalledWith(`Resume failed: ${message}`);
    expect(server.sent).toEqual([{ call: "resume", body: {} }]);
  });

  it.each(ways)(
    "$call confirmed after the lock began sends nothing",
    async (way) => {
      const user = userEvent.setup();
      openPage(`/?job_id=${way.job}`);
      await waitForWorkspace();
      await waitFor(() => expect(way.open()).toBeEnabled());
      await user.click(way.open());
      const start = await screen.findByRole("button", { name: way.start });
      server.active = RUNNING;
      await comeBack();
      await waitFor(() => expect(start).toBeDisabled());
      await tryControl(user, start);
      await settle();
      expect(server.sent).toEqual([]);
    },
  );
});

describe("a menu left open", () => {
  it("a preset cannot be loaded once the lock began", async () => {
    const user = userEvent.setup();
    openPage();
    await waitForWorkspace();
    await waitFor(() => expect(button("Load preset")).toBeEnabled());
    await user.click(button("Load preset"));
    const preset = await screen.findByRole("menuitem", { name: "mine" });
    server.active = RUNNING;
    await comeBack();
    await screen.findByTestId("running-info-bar");
    fireEvent.click(preset);
    await settle();
    expect(server.sent).toEqual([]);
  });

  it("a target cannot be picked once the lock began", async () => {
    const user = userEvent.setup();
    openPage();
    await waitForWorkspace();
    await waitFor(() => expect(folds()).toBeEnabled());
    await settle();
    await user.click(screen.getAllByRole("combobox")[0]);
    const option = await screen.findByRole("option", { name: /period/ });
    server.active = RUNNING;
    await comeBack();
    await screen.findByTestId("running-info-bar");
    fireEvent.click(option);
    await settle();
    expect(server.sent).toEqual([]);
    expect(screen.getAllByRole("combobox")[0]).toHaveTextContent("y");
  });
});
