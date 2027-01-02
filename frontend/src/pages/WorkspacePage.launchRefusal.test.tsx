import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/api/client";
import { useWorkspaceLockState } from "@/hooks/workspaceLockContext";
import { renderWithProviders, waitForWorkspace } from "@/test/helpers";
import { validationProblem } from "@/test/problemDetails";
import { WorkspacePage } from "./WorkspacePage";

const { runFit, runTune, toast } = vi.hoisted(() => ({
  runFit: vi.fn(),
  runTune: vi.fn(),
  toast: { error: vi.fn(), success: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));

vi.mock("@/api/workspace", () => ({
  fetchConfig: vi.fn().mockResolvedValue({ model: { name: "lgbm" } }),
  fetchUiSchema: vi.fn().mockResolvedValue(null),
  fetchWorkspaceStatus: vi.fn().mockResolvedValue({
    contents_id: "contents-1",
    refit_running: false,
    has_data: false,
    has_config: false,
    has_result: false,
    data_ref: null,
    current_job_id: null,
    files_root: "/home/rem",
  }),
  runFit,
  runTune,
  updateConfig: vi.fn(),
}));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/components/ui/resizable", () => ({
  ResizablePanelGroup: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  ResizablePanel: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  ResizableHandle: () => null,
}));
vi.mock("@/components/workspace/DataPanel", () => ({ DataPanel: () => null }));
vi.mock("@/components/workspace/ResultsPanel", () => ({
  ResultsPanel: () => null,
}));
vi.mock("@/components/workspace/ModelPanel", () => ({
  ModelPanel: ({
    onFit,
    onTune,
  }: {
    onFit: () => Promise<void>;
    onTune: () => Promise<void>;
  }) => {
    const { configLocked } = useWorkspaceLockState();
    return (
      <>
        <button type="button" disabled={configLocked} onClick={onFit}>
          Fit
        </button>
        <button type="button" disabled={configLocked} onClick={onTune}>
          Tune
        </button>
      </>
    );
  },
}));

const seedMessage =
  "training.seed must be in 0 .. 4294967295. Got -1 (int). Set the seed to a whole number from 0 to 4294967295, then run again.";
const memoryMessage =
  "This training is estimated to need 75.01 GiB of memory, over the budget of 4.00 GiB. Lower Max Depth (Auto Num Leaves derives the number of leaves from it), or raise LIZYSTUDIO_TRAINING_MEMORY_BUDGET_GIB and restart the server.";
const spaceMessage =
  "tuning.optuna.space: Search dim 'learning_rate' uses log distribution but low=0.0 <= 0. Log requires a strictly positive lower bound.";

describe("WorkspacePage launch refusal", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      value: vi.fn().mockImplementation((query: string) => ({
        matches: false,
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    });
  });
  afterEach(cleanup);

  it.each([
    {
      name: "Fit seed",
      label: "Fit",
      error: validationProblem([
        { path: "training.seed", message: seedMessage },
      ]),
      message: seedMessage,
    },
    {
      name: "Fit memory",
      label: "Fit",
      error: validationProblem([
        { path: "model.params.max_depth", message: memoryMessage },
      ]),
      message: memoryMessage,
    },
    {
      name: "Tune space",
      label: "Tune",
      error: validationProblem([
        {
          path: "tuning.optuna.space.learning_rate",
          message: spaceMessage,
          suggested_fix:
            "Either disable log distribution on 'learning_rate', or raise Min above zero (Min=0.0). Log distributions require a strictly positive lower bound.",
        },
      ]),
      message: spaceMessage,
    },
    {
      name: "Fit conflict",
      label: "Fit",
      error: new ApiError(409, {
        type: "about:blank",
        title: "Conflict",
        status: 409,
        detail: "A job is already running: job_running",
        code: "JOB_CONFLICT",
        details: {},
        validation_errors: null,
      }),
      message: "A job is already running: job_running",
    },
    {
      name: "Tune network error",
      label: "Tune",
      error: new Error("Network unavailable"),
      message: "Network unavailable",
    },
  ])(
    "shows the whole message once for $name",
    async ({ label, error, message }) => {
      const run = label === "Fit" ? runFit : runTune;
      run.mockRejectedValueOnce(error);
      renderWithProviders(<WorkspacePage />);
      await waitForWorkspace();
      const button = screen.getByRole("button", { name: label });
      await waitFor(() => expect(button).toBeEnabled());
      fireEvent.click(button);
      await waitFor(() => expect(button).toBeEnabled());
      expect(run).toHaveBeenCalledTimes(1);
      expect(toast.error).toHaveBeenCalledWith(`${label} failed: ${message}`);
      expect(toast.error).toHaveBeenCalledTimes(1);
    },
  );
});
