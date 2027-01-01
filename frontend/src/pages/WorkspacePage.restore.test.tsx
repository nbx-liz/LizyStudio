/**
 * P-0127 (#617): which job a reopened Workspace restores.
 *
 * Only the answer of a `/workspace/status` request started for the current
 * mount may restore a job. The cached status, and an answer to a request of
 * the previous mount, can still name the job before the running one. The
 * tests drive the real query cache across mounts; every answer is given by
 * hand, so its order is fixed.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { forwardRef, StrictMode, useImperativeHandle } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { WorkspaceStatus } from "@/api/workspace";
import { TooltipProvider } from "@/components/ui/tooltip";
import { useWorkspaceLockState } from "@/hooks/workspaceLockContext";
import { waitForWorkspace } from "@/test/helpers";
import { WorkspacePage } from "./WorkspacePage";

interface StatusRequest {
  answer: (jobId: string | null) => Promise<void>;
  fail: () => Promise<void>;
}

const { mockRunFit, page, statusRequests } = vi.hoisted(() => ({
  mockRunFit: vi.fn(),
  statusRequests: [] as StatusRequest[],
  page: {
    selected: [] as Array<string | null>,
    hydrations: 0,
    locked: true,
    model: {} as Record<string, unknown>,
    results: {} as Record<string, unknown>,
  },
}));

function statusOf(jobId: string | null): WorkspaceStatus {
  return {
    contents_id: "contents-1",
    refit_running: false,
    has_data: true,
    has_config: true,
    has_result: true,
    data_ref: { path: "/p.csv", filename: "data.csv", shape: [10, 2] },
    current_job_id: jobId,
    active_job: null,
    files_root: "/home/rem",
  };
}

vi.mock("@/api/workspace", () => ({
  fetchConfig: () =>
    Promise.resolve({ task: "binary", data: { path: "/p.csv", target: "y" } }),
  fetchUiSchema: () => Promise.resolve(null),
  fetchWorkspaceStatus: () =>
    new Promise((resolve, reject) => {
      statusRequests.push({
        answer: (jobId) => act(async () => resolve(statusOf(jobId))),
        fail: () => act(async () => reject(new Error("status failed"))),
      });
    }),
  runFit: mockRunFit,
  runTune: vi.fn(),
  updateConfig: vi.fn(),
}));

vi.mock("sonner", () => ({ toast: { error: vi.fn(), warning: vi.fn() } }));

vi.mock("@/components/ui/resizable", () => ({
  ResizablePanelGroup: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  ResizablePanel: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  ResizableHandle: () => null,
}));

vi.mock("@/components/workspace/DataPanel", () => ({
  DataPanel: forwardRef((_props: object, ref: React.Ref<object>) => {
    useImperativeHandle(ref, () => ({
      getSubmitConfig: async () => ({}),
      hydrateFromServer: async () => {
        page.hydrations += 1;
      },
      alignWithServer: () => {},
      showsData: () => true,
      clearData: () => true,
    }));
    return null;
  }),
}));
vi.mock("@/components/workspace/ModelPanel", () => ({
  ModelPanel: (props: Record<string, unknown>) => {
    page.model = props;
    page.locked = useWorkspaceLockState().configLocked;
    return null;
  },
}));
vi.mock("@/components/workspace/ResultsPanel", () => ({
  ResultsPanel: (props: Record<string, unknown>) => {
    page.results = props;
    page.selected.push(props.jobId as string | null);
    return null;
  },
}));

let queryClient: QueryClient;

/** Mount the page on the app's shared cache; returns its unmount. */
function openPage({ strict = false } = {}): () => void {
  page.selected = [];
  page.hydrations = 0;
  const tree = (
    <QueryClientProvider client={queryClient}>
      <TooltipProvider>
        <MemoryRouter>
          <WorkspacePage />
        </MemoryRouter>
      </TooltipProvider>
    </QueryClientProvider>
  );
  return render(strict ? <StrictMode>{tree}</StrictMode> : tree).unmount;
}

/** Leave the status naming `job_old` in the cache, as an earlier visit does. */
async function visitWithOldJob(): Promise<void> {
  const close = openPage();
  await statusRequests[0].answer("job_old");
  await waitFor(() => expect(page.selected.at(-1)).toBe("job_old"));
  expect(statusRequests).toHaveLength(2); // opening, then lock
  close();
}

/** The Data Panel hydrates once after the opening answers. */
async function expectHydratedOnce(): Promise<void> {
  await waitFor(() => expect(page.hydrations).toBe(1));
}

describe("WorkspacePage job restoration (P-0127)", () => {
  beforeEach(() => {
    statusRequests.length = 0;
    mockRunFit.mockReset();
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } },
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

  function expectWaiting() {
    expect(screen.getByRole("status")).toHaveTextContent(
      "Loading the Workspace...",
    );
    expect(screen.queryByRole("region", { name: "Data region" })).toBeNull();
    expect(page.selected).toEqual([]);
    expect(page.hydrations).toBe(0);
  }

  it("waits for its own request, then restores the job it names", async () => {
    await visitWithOldJob();

    openPage();
    expectWaiting();
    expect(statusRequests).toHaveLength(3);

    await statusRequests[2].answer("job_new");
    await waitFor(() => expect(page.selected.at(-1)).toBe("job_new"));
    expect(new Set(page.selected)).toEqual(new Set([null, "job_new"]));
    await expectHydratedOnce();
    expect(statusRequests).toHaveLength(4);
  });

  it("retries a failed opening and restores the job the retry names", async () => {
    await visitWithOldJob();

    openPage();
    await statusRequests[2].fail();
    expectWaiting();
    expect(statusRequests).toHaveLength(3);
    await waitFor(() => expect(statusRequests).toHaveLength(4), {
      timeout: 3500,
    });
    await statusRequests[3].answer("job_new");
    await waitFor(() => expect(page.selected.at(-1)).toBe("job_new"));
    expect(new Set(page.selected)).toEqual(new Set([null, "job_new"]));
    await expectHydratedOnce();
  });

  it("restores nothing when the answer names no job", async () => {
    await visitWithOldJob();

    openPage();
    await statusRequests[2].answer(null);
    await expectHydratedOnce();

    expect(new Set(page.selected)).toEqual(new Set([null]));
    expect(page.hydrations).toBe(1);
  });

  it.each([
    { cache: "a cached status", cached: true },
    { cache: "an empty cache", cached: false },
  ])(
    "ignores a late answer to the previous mount's request ($cache)",
    async ({ cached }) => {
      if (cached) await visitWithOldJob();
      const closePrevious = openPage();
      const late = statusRequests[statusRequests.length - 1];
      closePrevious();

      openPage();
      const started = statusRequests.length;
      await late.answer("job_old");
      expect(statusRequests).toHaveLength(started);
      expect(started).toBe(cached ? 4 : 2);
      expectWaiting();

      await statusRequests[started - 1].answer("job_new");
      await waitFor(() => expect(page.selected.at(-1)).toBe("job_new"));
      expect(new Set(page.selected)).toEqual(new Set([null, "job_new"]));
      await expectHydratedOnce();
    },
  );

  it("keeps a job started on the page while its request is pending", async () => {
    await visitWithOldJob();
    mockRunFit.mockResolvedValue({ job_id: "job_started" });

    openPage();
    await statusRequests[2].answer(null);
    await waitForWorkspace();
    await statusRequests[3].answer(null);
    await waitFor(() => expect(page.locked).toBe(false));
    await act(async () => (page.model.onFit as () => Promise<void>)());
    expect(page.selected.at(-1)).toBe("job_started");
    await statusRequests[4].answer("job_other");
    // The run ends.
    act(() => (page.results.onJobDone as () => void)());

    expect(new Set(page.selected)).toEqual(new Set([null, "job_started"]));
    expect(mockRunFit).toHaveBeenCalledTimes(1);
    expect(mockRunFit).toHaveBeenCalledWith({}, "contents-1");
  });

  it("restores its job under StrictMode's double mount", async () => {
    await visitWithOldJob();

    openPage({ strict: true });
    // The earlier opening and lock, then both StrictMode openings.
    expect(statusRequests).toHaveLength(4);
    await statusRequests[2].answer("job_old");
    expectWaiting();

    await statusRequests[3].answer("job_new");
    await waitFor(() => expect(page.selected.at(-1)).toBe("job_new"));
    expect(new Set(page.selected)).toEqual(new Set([null, "job_new"]));
  });
});
