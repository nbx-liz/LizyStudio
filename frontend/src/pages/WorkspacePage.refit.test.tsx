import { QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/api/client";
import { dropWorkspaceCaches } from "@/api/queries/useWorkspace";
import { queryKeys } from "@/api/queryKeys";
import { loadJobIntoWorkspace } from "@/api/workspace";
import { RefitActionButton } from "@/components/jobs/RefitActionButton";
import { TooltipProvider } from "@/components/ui/tooltip";
import { LOCKED_MESSAGE } from "@/hooks/surfaceWriteFailure";
import {
  trackWorkspaceWork,
  whenWorkspaceWorkEnds,
} from "@/lib/workspace-work";
import { WorkspacePage } from "@/pages/WorkspacePage";
import {
  N_SPLITS_ERROR,
  validationProblem,
  workspaceLockedProblem,
} from "@/test/problemDetails";
import { page } from "@/test/replacementMocks";
import {
  BASE,
  BOTH,
  button,
  folds,
  freshPageForEachTest,
  perform,
  puts,
  queryClient,
  sent,
  setFolds,
  settle,
} from "@/test/replacementPage";
import { copy, hold, replaceContents, server } from "@/test/workspaceServer";

vi.mock("sonner", async () =>
  (await import("@/test/replacementMocks")).toastMock(),
);
vi.mock("@/api/workspace", async () => ({
  ...(await import("@/test/replacementMocks")).workspaceMock(),
  loadJobIntoWorkspace: vi.fn(),
}));
vi.mock(
  "@/api/files",
  async () => (await import("@/test/workspaceServer")).filesApi,
);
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

const JOB_ID = "refit-job";
const mockRefit = vi.mocked(loadJobIntoWorkspace);
const notEmpty = () =>
  new ApiError(409, {
    type: "about:blank",
    title: "Conflict",
    status: 409,
    detail: "The Workspace already has data or config.",
    code: "WORKSPACE_NOT_EMPTY",
  });

freshPageForEachTest();
beforeEach(() => {
  mockRefit.mockReset().mockImplementation(async () => loadJob());
});

const releases: Array<() => void> = [];
function holdWork(call: string) {
  const release = hold(call);
  releases.push(release);
  return release;
}

afterEach(async () => {
  await act(async () => {
    for (const release of releases.splice(0)) release();
    await whenWorkspaceWorkEnds();
  });
});

function loadJob(data: "loaded" | "loaded_changed" = "loaded") {
  const contents_id = replaceContents({ path: "/data.csv", config: BOTH });
  return {
    config: server.config,
    contents_id,
    data,
    validation_errors: [],
  };
}

function openRoute(path: "/" | "/jobs" = "/jobs") {
  return render(
    <QueryClientProvider client={queryClient()}>
      <TooltipProvider>
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route
              path="/"
              element={
                <>
                  <Link to="/jobs">Jobs</Link>
                  <WorkspacePage />
                </>
              }
            />
            <Route
              path="/jobs"
              element={
                <>
                  <h1>Jobs</h1>
                  <Link to="/elsewhere">Leave Jobs</Link>
                  <Link to="/">Workspace</Link>
                  <RefitActionButton jobId={JOB_ID} jobNumber={12} />
                </>
              }
            />
            <Route path="/elsewhere" element={<h1>Elsewhere</h1>} />
          </Routes>
        </MemoryRouter>
      </TooltipProvider>
    </QueryClientProvider>,
  );
}

async function openWorkspace() {
  server.config = copy(BASE);
  openRoute("/");
  await waitFor(() => expect(page.locked).toBe(false));
  await settle();
  server.sent = [];
}

const refitButton = () => button(/^Re-fit$/);
const confirmation = () =>
  screen.findByRole("dialog", { name: "Replace the Workspace?" });
const opened = () => screen.findByRole("tab", { name: "Fit" });
const goToJobs = () =>
  fireEvent.click(screen.getByRole("link", { name: "Jobs" }));

describe("Re-fit from Jobs (P-0142)", () => {
  it.each([1, 2])("sends one request after %i press(es)", async (clicks) => {
    server.hasData = false;
    server.config = {};
    openRoute();
    const refit = refitButton();
    await act(async () => {
      for (let i = 0; i < clicks; i += 1) fireEvent.click(refit);
    });

    expect(
      mockRefit,
      "P-0142: Re-fit sends one request with replace false",
    ).toHaveBeenCalledTimes(1);
    expect(mockRefit).toHaveBeenCalledWith(JOB_ID, false);
    expect(await opened()).toBeVisible();
  });

  it("can cancel replacement without sending again", async () => {
    mockRefit.mockRejectedValueOnce(notEmpty());
    openRoute();
    fireEvent.click(refitButton());
    const dialog = await confirmation();
    expect(dialog).toHaveTextContent(/Job #12\. Undo cannot bring them back/);
    expect(dialog).toHaveTextContent("The Tune tab settings stay.");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

    expect(mockRefit).toHaveBeenCalledTimes(1);
    expect(mockRefit).toHaveBeenCalledWith(JOB_ID, false);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(refitButton()).toBeEnabled();
  });

  it("sends replace true once after two quick confirmations", async () => {
    mockRefit.mockRejectedValueOnce(notEmpty());
    openRoute();
    fireEvent.click(refitButton());
    const replace = within(await confirmation()).getByRole("button", {
      name: "Replace",
    });
    await act(async () => {
      fireEvent.click(replace);
      fireEvent.click(replace);
    });

    expect(mockRefit).toHaveBeenCalledTimes(2);
    expect(mockRefit).toHaveBeenNthCalledWith(1, JOB_ID, false);
    expect(mockRefit).toHaveBeenNthCalledWith(2, JOB_ID, true);
    expect(await opened()).toBeVisible();
  });

  it("can Re-fit again after a refused Replace", async () => {
    mockRefit
      .mockRejectedValueOnce(notEmpty())
      .mockRejectedValueOnce(validationProblem());
    openRoute();
    fireEvent.click(refitButton());
    const replace = within(await confirmation()).getByRole("button", {
      name: "Replace",
    });
    await act(async () => {
      fireEvent.click(replace);
    });

    expect(mockRefit).toHaveBeenCalledTimes(2);
    expect(mockRefit).toHaveBeenNthCalledWith(1, JOB_ID, false);
    expect(mockRefit).toHaveBeenNthCalledWith(2, JOB_ID, true);
    expect(screen.getByRole("heading", { name: "Jobs" })).toBeVisible();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(toast.error).toHaveBeenCalledTimes(1);
    expect(toast.error).toHaveBeenCalledWith(
      `Re-fit failed: ${N_SPLITS_ERROR.message}`,
    );
    expect(refitButton()).toBeEnabled();

    fireEvent.click(refitButton());
    expect(await opened()).toBeVisible();
    expect(mockRefit).toHaveBeenCalledTimes(3);
    expect(mockRefit).toHaveBeenNthCalledWith(3, JOB_ID, false);
  });

  it("warns once when the job's file has changed", async () => {
    mockRefit.mockImplementationOnce(async () => loadJob("loaded_changed"));
    openRoute();
    fireEvent.click(refitButton());
    expect(await opened()).toBeVisible();
    expect(mockRefit).toHaveBeenCalledTimes(1);
    expect(toast.warning).toHaveBeenCalledTimes(1);
    expect(toast.warning).toHaveBeenCalledWith(
      "The data has changed since this job ran.",
    );
  });

  it.each([
    ["lock", workspaceLockedProblem(), LOCKED_MESSAGE],
    [
      "validation",
      validationProblem(),
      `Re-fit failed: ${N_SPLITS_ERROR.message}`,
    ],
    ["network", new Error("offline"), "Re-fit failed: offline"],
  ] as const)("stays on Jobs after a %s failure", async (kind, error, msg) => {
    mockRefit.mockRejectedValueOnce(error);
    openRoute();
    await act(async () => {
      fireEvent.click(refitButton());
    });

    expect(mockRefit).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("heading", { name: "Jobs" })).toBeVisible();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(refitButton()).toBeEnabled();
    const expectedToast = kind === "lock" ? toast.info : toast.error;
    const otherToast = kind === "lock" ? toast.error : toast.info;
    expect(expectedToast).toHaveBeenCalledTimes(1);
    expect(expectedToast).toHaveBeenCalledWith(msg);
    expect(otherToast).toHaveBeenCalledTimes(0);
    expect(toast.warning).toHaveBeenCalledTimes(0);
  });

  it("reports a failed request after leaving Jobs", async () => {
    let rejectRequest: (reason: Error) => void = () => {};
    mockRefit.mockReturnValueOnce(
      new Promise((_, reject) => {
        rejectRequest = reject;
      }),
    );
    openRoute();
    fireEvent.click(refitButton());
    await waitFor(() => expect(mockRefit).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("link", { name: "Leave Jobs" }));
    await act(async () => rejectRequest(new Error("offline")));

    expect(toast.error).toHaveBeenCalledTimes(1);
    expect(toast.error).toHaveBeenCalledWith("Re-fit failed: offline");
    expect(screen.getByRole("heading", { name: "Elsewhere" })).toBeVisible();
  });

  it.each([
    ["succeeds", false],
    ["fails", true],
  ] as const)(
    "drops the Workspace caches after leaving Jobs when Re-fit %s",
    async (_outcome, fails) => {
      let release = () => {};
      const held = new Promise<void>((resolve) => {
        release = resolve;
      });
      mockRefit.mockImplementationOnce(async () => {
        await held;
        if (fails) throw new Error("offline");
        return loadJob();
      });
      openRoute();
      const client = queryClient();
      const keys = [
        queryKeys.config(),
        queryKeys.columns(),
        queryKeys.tuningSnapshot(),
        queryKeys.workspaceStatus(),
      ];
      for (const key of keys) client.setQueryData(key, { old: true });

      try {
        fireEvent.click(refitButton());
        await waitFor(() => expect(mockRefit).toHaveBeenCalledTimes(1));
        fireEvent.click(screen.getByRole("link", { name: "Leave Jobs" }));
      } finally {
        await act(async () => release());
      }

      const retained = keys.filter(
        (key) => client.getQueryData(key) !== undefined,
      );
      expect(retained).toEqual([]);
      expect(screen.getByRole("heading", { name: "Elsewhere" })).toBeVisible();
    },
  );

  it.each([
    ["succeeds", false, "3"],
    ["fails", true, "5"],
  ] as const)(
    "waits when the user opens the Workspace and Re-fit %s",
    async (_outcome, fails, expectedFolds) => {
      let release = () => {};
      const held = new Promise<void>((resolve) => {
        release = resolve;
      });
      mockRefit.mockImplementationOnce(async () => {
        await held;
        if (fails) throw new Error("offline");
        return loadJob();
      });
      await openWorkspace();
      goToJobs();
      fireEvent.click(refitButton());
      try {
        await waitFor(() => expect(mockRefit).toHaveBeenCalledTimes(1));
        fireEvent.click(screen.getByRole("link", { name: "Workspace" }));
        await settle();
        expect(
          screen.queryAllByRole("tab", { name: "Fit" }).length,
          "P-0142: the Workspace waits for a sent Re-fit",
        ).toBe(0);
        const status = screen.getByRole("status");
        expect(status).toHaveTextContent(
          "Loading the job into the Workspace...",
        );
        expect(status).toBeVisible();
      } finally {
        await act(async () => release());
      }

      expect(await opened()).toBeVisible();
      await waitFor(() => expect(folds()).toHaveValue(expectedFolds));
      await settle();
      expect(puts()).toHaveLength(0);
      expect(toast.error).toHaveBeenCalledTimes(fails ? 1 : 0);
      if (fails) {
        expect(toast.error).toHaveBeenCalledWith("Re-fit failed: offline");
      }
    },
  );

  it.each([
    ["config", queryKeys.config()],
    ["columns", queryKeys.columns()],
    ["tuningSnapshot", queryKeys.tuningSnapshot()],
    ["workspaceStatus", queryKeys.workspaceStatus()],
  ] as const)("drops the cached %s", async (_name, key) => {
    const client = queryClient();
    client.setQueryData(key, { old: true });
    await dropWorkspaceCaches(client);
    expect(client.getQueryData(key)).toBeUndefined();
  });
});

describe("Re-fit waits for the departed Workspace (P-0142)", () => {
  it("also waits for newly tracked work that ends in a rejection", async () => {
    let finish = () => {};
    trackWorkspaceWork(
      new Promise<void>((resolve) => {
        finish = resolve;
      }),
    );
    const ended = vi.fn();
    const waiting = whenWorkspaceWorkEnds().then(ended);
    let fail = () => {};
    trackWorkspaceWork(
      new Promise<void>((_, reject) => {
        fail = () => reject(new Error("offline"));
      }),
    );

    try {
      finish();
      await settle();
      expect(ended).toHaveBeenCalledTimes(0);
    } finally {
      fail();
      await waiting;
    }
    expect(ended).toHaveBeenCalledTimes(1);
  });

  it("waits for both PUTs before opening the job's config", async () => {
    await openWorkspace();
    const releaseFirst = holdWork("PUT /config");
    await setFolds("8");
    expect(puts()).toHaveLength(1);
    await setFolds("9");
    expect(puts()).toHaveLength(1);
    const releaseSecond = holdWork("PUT /config");

    goToJobs();
    fireEvent.click(refitButton());
    await settle();
    expect(mockRefit).toHaveBeenCalledTimes(0);
    await act(async () => releaseFirst());
    await waitFor(() => expect(puts()).toHaveLength(2));
    expect(puts()[1]).toMatchObject({ split: { n_splits: 9 } });
    expect(mockRefit).toHaveBeenCalledTimes(0);
    await act(async () => releaseSecond());

    await opened();
    await waitFor(() => expect(folds()).toHaveValue("3"));
    expect(mockRefit).toHaveBeenCalledTimes(1);
    expect(mockRefit).toHaveBeenCalledWith(JOB_ID, false);
    expect(server.config.split).toEqual(BOTH.split);
  });

  it.each([false, true])(
    "waits for import (left Jobs before its answer: %s)",
    async (leaveJobs) => {
      await openWorkspace();
      page.file = { ...copy(BASE), split: { ...BASE.split, n_splits: 8 } };
      const release = holdWork("import");
      await perform("Import");
      await waitFor(() => expect(sent("import")).toHaveLength(1));

      goToJobs();
      fireEvent.click(refitButton());
      await settle();
      expect(mockRefit).toHaveBeenCalledTimes(0);
      if (leaveJobs) {
        fireEvent.click(screen.getByRole("link", { name: "Leave Jobs" }));
      }
      await act(async () => release());

      if (leaveJobs) {
        expect(mockRefit).toHaveBeenCalledTimes(0);
        expect(
          screen.getByRole("heading", { name: "Elsewhere" }),
        ).toBeVisible();
      } else {
        expect(await opened()).toBeVisible();
        expect(mockRefit).toHaveBeenCalledTimes(1);
      }
    },
  );

  it.each(["GET /config", "fit"])("waits for Fit during %s", async (call) => {
    await openWorkspace();
    const reads = server.configReads;
    const release = holdWork(call);
    mockRefit.mockImplementationOnce(async () => {
      if (server.active) throw workspaceLockedProblem(server.active.job_id);
      return loadJob();
    });
    fireEvent.click(button(/^Fit$/));
    await waitFor(() =>
      call === "fit"
        ? expect(sent("fit")).toHaveLength(1)
        : expect(server.configReads).toBeGreaterThan(reads),
    );
    expect(sent("fit")).toHaveLength(call === "fit" ? 1 : 0);

    goToJobs();
    fireEvent.click(refitButton());
    await settle();
    expect(mockRefit).toHaveBeenCalledTimes(0);
    await act(async () => release());

    await waitFor(() => expect(refitButton()).toBeEnabled());
    expect(sent("fit")).toHaveLength(1);
    expect(mockRefit).toHaveBeenCalledTimes(1);
    expect(toast.info).toHaveBeenCalledTimes(1);
    expect(toast.info).toHaveBeenCalledWith(LOCKED_MESSAGE);
    expect(screen.getByRole("heading", { name: "Jobs" })).toBeVisible();
  });
});
