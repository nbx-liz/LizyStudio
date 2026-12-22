import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useJobLifecycle } from "./useJobLifecycle";

vi.mock("@/api/jobs", () => ({
  fetchJob: vi.fn(),
  cancelJob: vi.fn().mockResolvedValue(undefined),
}));

vi.mock("@/api/websocket", () => ({
  connectJobProgress: vi.fn(() => () => {}),
}));

import { cancelJob, fetchJob } from "@/api/jobs";
import { queryKeys } from "@/api/queryKeys";
import type { JobDetail } from "@/api/types";
import { connectJobProgress } from "@/api/websocket";

function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return createElement(QueryClientProvider, { client: qc }, children);
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(fetchJob, { partial: true }).mockResolvedValue({
    job_id: "j1",
    status: "running",
  });
});

describe("useJobLifecycle — terminal guard across selection and refetch", () => {
  function renderSelection(onTerminal: () => void, gcTime = 0) {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime } },
    });
    const selectionWrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client }, children);
    return {
      client,
      ...renderHook(({ jobId }) => useJobLifecycle({ jobId, onTerminal }), {
        wrapper: selectionWrapper,
        initialProps: { jobId: "A" },
      }),
    };
  }

  function deferCancel(error?: Error) {
    let finishCancel = () => {};
    vi.mocked(cancelJob).mockReturnValueOnce(
      new Promise((resolve, reject) => {
        finishCancel = () => {
          if (error) {
            reject(error);
          } else {
            resolve({ status: "cancelled" });
          }
        };
      }),
    );
    return finishCancel;
  }

  it("shares the guard when A is reselected before its cancel resolves", async () => {
    const onTerminal = vi.fn();
    const finishCancel = deferCancel();
    let statusA: JobDetail["status"] = "running";
    vi.mocked(fetchJob, { partial: true }).mockImplementation(
      async (jobId) => ({
        job_id: jobId,
        status: jobId === "A" ? statusA : "running",
      }),
    );
    const { result, rerender } = renderSelection(onTerminal);
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    const cancellation = result.current.cancel();
    rerender({ jobId: "B" });
    await waitFor(() => expect(result.current.job?.job_id).toBe("B"));
    statusA = "cancelled";
    rerender({ jobId: "A" });
    await waitFor(() => expect(result.current.job?.status).toBe("cancelled"));
    expect(onTerminal).toHaveBeenCalledTimes(1);

    await act(async () => {
      finishCancel();
      await cancellation;
    });
    expect(onTerminal).toHaveBeenCalledTimes(1);
  });

  it("does not notify again when a rejected cancel refetch fails after WebSocket completion", async () => {
    const onTerminal = vi.fn();
    vi.mocked(fetchJob, { partial: true }).mockResolvedValue({
      job_id: "A",
      status: "running",
    });
    const { client, result } = renderSelection(onTerminal);
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    vi.mocked(fetchJob).mockRejectedValue(new Error("fetch failed"));
    const socket = vi.mocked(connectJobProgress).mock.lastCall?.[1];
    await act(async () => {
      socket?.onCompleted?.({
        type: "completed",
        job_id: "A",
        message: "done",
      });
    });
    await waitFor(() =>
      expect(client.getQueryState(["job", "A"])?.status).toBe("error"),
    );
    expect(onTerminal).toHaveBeenCalledTimes(1);

    vi.mocked(cancelJob).mockRejectedValueOnce(new Error("cancel failed"));
    await act(async () => {
      await result.current.cancel();
    });
    expect(result.current.job?.status).toBe("running");
    expect(onTerminal).toHaveBeenCalledTimes(1);
  });

  it("releases the UI when cancel and refetch fail before any terminal notification", async () => {
    const onTerminal = vi.fn();
    vi.mocked(fetchJob, { partial: true }).mockResolvedValue({
      job_id: "A",
      status: "running",
    });
    const { client, result } = renderSelection(onTerminal);
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    vi.mocked(fetchJob).mockRejectedValue(new Error("fetch failed"));
    vi.mocked(cancelJob).mockRejectedValueOnce(new Error("cancel failed"));
    await act(async () => {
      await result.current.cancel();
    });
    await waitFor(() =>
      expect(client.getQueryState(["job", "A"])?.status).toBe("error"),
    );
    expect(onTerminal).toHaveBeenCalledTimes(1);
  });

  it("reports once when a lost cancel response and a failed refetch follow a cached cancellation", async () => {
    const onTerminal = vi.fn();
    const rejectCancel = deferCancel(new Error("cancel response lost"));
    vi.mocked(fetchJob, { partial: true }).mockResolvedValue({
      job_id: "A",
      status: "running",
    });
    const { client, result } = renderSelection(onTerminal);
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    const cancellation = result.current.cancel();
    await act(async () => {
      vi.mocked(fetchJob).mockRejectedValue(new Error("fetch failed"));
      client.setQueryData(queryKeys.job("A"), {
        job_id: "A",
        status: "cancelled",
      });
      rejectCancel();
      await cancellation;
    });

    await waitFor(() => expect(result.current.job?.status).toBe("cancelled"));
    expect(client.getQueryState(queryKeys.job("A"))?.status).toBe("error");
    expect(onTerminal).toHaveBeenCalledTimes(1);
  });

  it("reports once when another job is selected while a lost cancel's refetch is in flight", async () => {
    const onTerminal = vi.fn();
    const rejectCancel = deferCancel(new Error("cancel response lost"));
    let statusA: JobDetail["status"] = "running";
    const fetchJobMock = vi.mocked(fetchJob, { partial: true });
    fetchJobMock.mockImplementation(async (jobId) => ({
      job_id: jobId,
      status: jobId === "A" ? statusA : "running",
    }));
    const { client, result, rerender } = renderSelection(onTerminal, 60_000);
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    const cancellation = result.current.cancel();
    let finishRefetch = () => {};
    fetchJobMock.mockImplementationOnce(
      (jobId) =>
        new Promise((resolve) => {
          finishRefetch = () => resolve({ job_id: jobId, status: statusA });
        }),
    );
    await act(async () => {
      rejectCancel();
    });
    await waitFor(() =>
      expect(client.getQueryState(queryKeys.job("A"))?.fetchStatus).toBe(
        "fetching",
      ),
    );

    rerender({ jobId: "B" });
    await waitFor(() => expect(result.current.job?.job_id).toBe("B"));
    await act(async () => {
      statusA = "cancelled";
      finishRefetch();
      await cancellation;
    });
    expect(client.getQueryData<JobDetail>(queryKeys.job("A"))?.status).toBe(
      "cancelled",
    );

    rerender({ jobId: "A" });
    await waitFor(() => expect(result.current.job?.status).toBe("cancelled"));
    expect(onTerminal).toHaveBeenCalledTimes(1);
  });

  it("reports once when another job is selected before a cancel response is lost", async () => {
    const onTerminal = vi.fn();
    const rejectCancel = deferCancel(new Error("cancel response lost"));
    let statusA: JobDetail["status"] = "running";
    vi.mocked(fetchJob, { partial: true }).mockImplementation(
      async (jobId) => ({
        job_id: jobId,
        status: jobId === "A" ? statusA : "running",
      }),
    );
    const { result, rerender } = renderSelection(onTerminal, 60_000);
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    const cancellation = result.current.cancel();
    rerender({ jobId: "B" });
    await waitFor(() => expect(result.current.job?.job_id).toBe("B"));
    await act(async () => {
      statusA = "cancelled";
      rejectCancel();
      await cancellation;
    });

    rerender({ jobId: "A" });
    await waitFor(() => expect(result.current.job?.status).toBe("cancelled"));
    expect(onTerminal).toHaveBeenCalledTimes(1);
  });

  it("does not notify again when reselecting a finished job", async () => {
    const onTerminal = vi.fn();
    vi.mocked(fetchJob, { partial: true }).mockImplementation(
      async (jobId) => ({
        job_id: jobId,
        status: jobId === "A" ? "completed" : "running",
      }),
    );
    const { result, rerender } = renderSelection(onTerminal);
    await waitFor(() => expect(result.current.job?.status).toBe("completed"));
    expect(onTerminal).toHaveBeenCalledTimes(1);

    rerender({ jobId: "B" });
    await waitFor(() => expect(result.current.job?.job_id).toBe("B"));
    rerender({ jobId: "A" });
    await waitFor(() => expect(result.current.job?.status).toBe("completed"));

    // Finished job IDs stay terminal and report once per hook instance (issuecomment-7500598268).
    expect(onTerminal).toHaveBeenCalledTimes(1);
  });

  it("keeps A's fired guard while its cancel is pending across reselection", async () => {
    const onTerminal = vi.fn();
    const finishCancel = deferCancel();
    let statusA: JobDetail["status"] = "running";
    vi.mocked(fetchJob, { partial: true }).mockImplementation(
      async (jobId) => ({
        job_id: jobId,
        status: jobId === "A" ? statusA : "running",
      }),
    );
    const { client, result, rerender } = renderSelection(onTerminal);
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    const cancellation = result.current.cancel();
    statusA = "cancelled";
    await act(async () => {
      await client.invalidateQueries({ queryKey: ["job", "A"] });
    });
    await waitFor(() => expect(result.current.job?.status).toBe("cancelled"));
    expect(onTerminal).toHaveBeenCalledTimes(1);

    rerender({ jobId: "B" });
    await waitFor(() => expect(result.current.job?.job_id).toBe("B"));
    rerender({ jobId: "A" });
    await waitFor(() => expect(result.current.job?.status).toBe("cancelled"));

    await act(async () => {
      finishCancel();
      await cancellation;
    });
    expect(onTerminal).toHaveBeenCalledTimes(1);
  });

  it("keeps an acknowledged cancel reported through reselection and settlement", async () => {
    const onTerminal = vi.fn();
    vi.mocked(cancelJob).mockResolvedValueOnce({ status: "cancelled" });
    vi.mocked(fetchJob, { partial: true }).mockImplementation(
      async (jobId) => ({ job_id: jobId, status: "running" }),
    );
    const { result, rerender } = renderSelection(onTerminal);
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    await act(async () => {
      await result.current.cancel();
    });
    expect(result.current.job?.status).toBe("running");
    expect(onTerminal).toHaveBeenCalledTimes(1);

    rerender({ jobId: "B" });
    await waitFor(() => expect(result.current.job?.job_id).toBe("B"));
    rerender({ jobId: "A" });
    await waitFor(() => expect(result.current.job?.job_id).toBe("A"));

    vi.mocked(fetchJob, { partial: true }).mockResolvedValue({
      job_id: "A",
      status: "cancelled",
    });
    await act(async () => {
      await result.current.refetchJob();
    });
    await waitFor(() => expect(result.current.job?.status).toBe("cancelled"));
    expect(onTerminal).toHaveBeenCalledTimes(1);
  });

  it("ignores the selected job's terminal status when another job's cancel rejects", async () => {
    const onTerminal = vi.fn();
    const rejectFirstCancel = deferCancel(new Error("first cancel failed"));
    const rejectSecondCancel = deferCancel(new Error("second cancel failed"));
    let statusA: JobDetail["status"] = "running";
    vi.mocked(fetchJob, { partial: true }).mockImplementation(
      async (jobId) => ({
        job_id: jobId,
        status: jobId === "A" ? statusA : "completed",
      }),
    );
    const { result, rerender } = renderSelection(onTerminal);
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    const firstCancel = result.current.cancel();
    const secondCancel = result.current.cancel();
    rerender({ jobId: "B" });
    await waitFor(() => expect(result.current.job?.status).toBe("completed"));
    expect(onTerminal).toHaveBeenCalledTimes(1);
    await act(async () => {
      rejectFirstCancel();
      await firstCancel;
    });

    rerender({ jobId: "A" });
    await waitFor(() => expect(result.current.job?.status).toBe("running"));
    statusA = "completed";
    await act(async () => {
      await result.current.refetchJob();
    });
    await waitFor(() => expect(result.current.job?.status).toBe("completed"));
    await act(async () => {
      rejectSecondCancel();
      await secondCancel;
    });

    // B's first terminal observation, A's #237 UI release, and A's real completion.
    expect(onTerminal).toHaveBeenCalledTimes(3);
  });

  it("reports once when two cancels resolve after reselecting the job", async () => {
    const onTerminal = vi.fn();
    const finishFirstCancel = deferCancel();
    const finishSecondCancel = deferCancel();
    vi.mocked(fetchJob, { partial: true }).mockImplementation(
      async (jobId) => ({ job_id: jobId, status: "running" }),
    );
    const { result, rerender } = renderSelection(onTerminal);
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    const firstCancel = result.current.cancel();
    const secondCancel = result.current.cancel();
    rerender({ jobId: "B" });
    await waitFor(() => expect(result.current.job?.job_id).toBe("B"));
    rerender({ jobId: "A" });
    await waitFor(() => expect(result.current.job?.job_id).toBe("A"));

    await act(async () => {
      finishFirstCancel();
      await firstCancel;
    });
    expect(onTerminal).toHaveBeenCalledTimes(1);
    await act(async () => {
      finishSecondCancel();
      await secondCancel;
    });

    vi.mocked(fetchJob, { partial: true }).mockResolvedValue({
      job_id: "A",
      status: "cancelled",
    });
    await act(async () => {
      await result.current.refetchJob();
    });
    await waitFor(() => expect(result.current.job?.status).toBe("cancelled"));
    expect(onTerminal).toHaveBeenCalledTimes(1);
  });

  it("reports once when an acknowledged cancel settles without reselection", async () => {
    const onTerminal = vi.fn();
    vi.mocked(cancelJob).mockResolvedValueOnce({ status: "cancelled" });
    vi.mocked(fetchJob, { partial: true }).mockResolvedValue({
      job_id: "A",
      status: "running",
    });
    const { result } = renderSelection(onTerminal);
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    await act(async () => {
      await result.current.cancel();
    });
    expect(result.current.job?.status).toBe("running");
    expect(onTerminal).toHaveBeenCalledTimes(1);

    vi.mocked(fetchJob, { partial: true }).mockResolvedValue({
      job_id: "A",
      status: "cancelled",
    });
    await act(async () => {
      await result.current.refetchJob();
    });
    await waitFor(() => expect(result.current.job?.status).toBe("cancelled"));
    expect(onTerminal).toHaveBeenCalledTimes(1);
  });
});

describe("useJobLifecycle", () => {
  it("returns the job from useJob", async () => {
    const { result } = renderHook(() => useJobLifecycle({ jobId: "j1" }), {
      wrapper,
    });
    await waitFor(() => expect(result.current.job?.job_id).toBe("j1"));
  });

  it("cancel action calls cancelJob + fires onTerminal", async () => {
    const onTerminal = vi.fn();
    const { result } = renderHook(
      () => useJobLifecycle({ jobId: "j1", onTerminal }),
      { wrapper },
    );
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    await act(async () => {
      await result.current.cancel();
    });

    expect(cancelJob).toHaveBeenCalledWith("j1");
    expect(onTerminal).toHaveBeenCalledTimes(1);
  });

  it("notifies once when the cancel refetch observes cancelled", async () => {
    const onTerminal = vi.fn();
    vi.mocked(cancelJob).mockImplementationOnce(async () => {
      vi.mocked(fetchJob, { partial: true }).mockResolvedValue({
        job_id: "j1",
        status: "cancelled",
      });
      return { status: "cancelled" };
    });

    const { result } = renderHook(
      () => useJobLifecycle({ jobId: "j1", onTerminal }),
      { wrapper },
    );
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    await act(async () => {
      await result.current.cancel();
    });

    await waitFor(() => expect(result.current.job?.status).toBe("cancelled"));
    expect(onTerminal).toHaveBeenCalledTimes(1);
  });

  it("notifies once when polling observes cancelled before cancel resolves", async () => {
    const onTerminal = vi.fn();
    let finishCancel = () => {};
    vi.mocked(cancelJob).mockReturnValueOnce(
      new Promise((resolve) => {
        finishCancel = () => resolve({ status: "cancelled" });
      }),
    );

    const { result } = renderHook(
      () => useJobLifecycle({ jobId: "j1", onTerminal }),
      { wrapper },
    );
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    const cancellation = result.current.cancel();
    vi.mocked(fetchJob, { partial: true }).mockResolvedValue({
      job_id: "j1",
      status: "cancelled",
    });
    await act(async () => {
      await result.current.refetchJob();
    });
    await waitFor(() => expect(result.current.job?.status).toBe("cancelled"));
    expect(onTerminal).toHaveBeenCalledTimes(1);

    await act(async () => {
      finishCancel();
      await cancellation;
    });

    expect(onTerminal).toHaveBeenCalledTimes(1);
  });

  it("cancel is a no-op when jobId is null", async () => {
    const { result } = renderHook(() => useJobLifecycle({ jobId: null }), {
      wrapper,
    });
    await act(async () => {
      await result.current.cancel();
    });
    expect(cancelJob).not.toHaveBeenCalled();
  });

  it("does not fetch when jobId is null", async () => {
    renderHook(() => useJobLifecycle({ jobId: null }), { wrapper });
    await new Promise((r) => setTimeout(r, 30));
    expect(fetchJob).not.toHaveBeenCalled();
  });

  // --------------------------------------------------------------------
  // Issue #237 — cancel failure must still release the UI
  // --------------------------------------------------------------------
  it("cancel rejection still clears progress + fires onTerminal (Issue #237)", async () => {
    const onTerminal = vi.fn();
    (cancelJob as ReturnType<typeof vi.fn>).mockRejectedValueOnce(
      new Error("500 Internal Server Error"),
    );

    const { result } = renderHook(
      () => useJobLifecycle({ jobId: "j1", onTerminal }),
      { wrapper },
    );
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    await act(async () => {
      await result.current.cancel();
    });

    // API was attempted.
    expect(cancelJob).toHaveBeenCalledWith("j1");
    // Even though the server errored, the UI must NOT stay in
    // "Cancelling..." — the parent's running flag is released via
    // onTerminal and the transient progress is cleared.
    expect(onTerminal).toHaveBeenCalledTimes(1);
    expect(result.current.progress).toBeNull();
    expect(result.current.job?.status).toBe("running");
  });

  it("notifies when the same job completes after a rejected cancel", async () => {
    const onTerminal = vi.fn();
    vi.mocked(cancelJob).mockRejectedValueOnce(new Error("500"));

    const { result } = renderHook(
      () => useJobLifecycle({ jobId: "j1", onTerminal }),
      { wrapper },
    );
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    await act(async () => {
      await result.current.cancel();
    });
    expect(result.current.job?.status).toBe("running");
    expect(onTerminal).toHaveBeenCalledTimes(1);

    vi.mocked(fetchJob, { partial: true }).mockResolvedValue({
      job_id: "j1",
      status: "completed",
    });
    await act(async () => {
      await result.current.refetchJob();
    });
    await waitFor(() => expect(result.current.job?.status).toBe("completed"));

    // The first call releases the UI (#237), and the second reports completion.
    expect(onTerminal).toHaveBeenCalledTimes(2);
  });

  // --------------------------------------------------------------------
  // Issue #238 — callback stability across renders
  // --------------------------------------------------------------------
  it("cancel reference stays stable across pure re-renders (Issue #238)", async () => {
    const { result, rerender } = renderHook(
      () => useJobLifecycle({ jobId: "j1" }),
      { wrapper },
    );
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    const cancelA = result.current.cancel;
    rerender();
    const cancelB = result.current.cancel;
    rerender();
    const cancelC = result.current.cancel;

    // React.memo on downstream Button components relies on reference
    // equality. A fresh ``cancel`` each render defeats memoisation.
    expect(cancelA).toBe(cancelB);
    expect(cancelB).toBe(cancelC);
  });

  it("clearProgress reference stays stable across pure re-renders", async () => {
    const { result, rerender } = renderHook(
      () => useJobLifecycle({ jobId: "j1" }),
      { wrapper },
    );
    await waitFor(() => expect(result.current.job?.status).toBe("running"));

    const clearA = result.current.clearProgress;
    rerender();
    const clearB = result.current.clearProgress;

    expect(clearA).toBe(clearB);
  });

  // --------------------------------------------------------------------
  // Post-#339 budget assertion — cancel must invalidate exactly twice
  // --------------------------------------------------------------------
  it("cancel invalidates exactly the job + jobs queries (no extras)", async () => {
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: 0 } },
    });
    const invalidateSpy = vi.spyOn(qc, "invalidateQueries");
    const customWrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client: qc }, children);

    const { result } = renderHook(() => useJobLifecycle({ jobId: "j1" }), {
      wrapper: customWrapper,
    });
    await waitFor(() => expect(result.current.job?.status).toBe("running"));
    invalidateSpy.mockClear();

    await act(async () => {
      await result.current.cancel();
    });

    // Two invalidates from the cancel finally-block: job(jobId) + jobs().
    // Any extra invalidate signals an unintended cascade (e.g. a future
    // change adding a third invalidateQueries call without auditing the
    // count) and would fail this guard immediately.
    expect(invalidateSpy).toHaveBeenCalledTimes(2);
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ["job", "j1"] });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ["jobs"] });
  });

  it("cancel rejection still invalidates exactly twice (Issue #237 + budget)", async () => {
    (cancelJob as ReturnType<typeof vi.fn>).mockRejectedValueOnce(
      new Error("500"),
    );
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: 0 } },
    });
    const invalidateSpy = vi.spyOn(qc, "invalidateQueries");
    const customWrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client: qc }, children);

    const { result } = renderHook(() => useJobLifecycle({ jobId: "j1" }), {
      wrapper: customWrapper,
    });
    await waitFor(() => expect(result.current.job?.status).toBe("running"));
    invalidateSpy.mockClear();

    await act(async () => {
      await result.current.cancel();
    });

    // Even on cancel API failure the finally-block still fires both
    // invalidates exactly once each — matches the Issue #237 contract
    // (UI must not stay stuck in "Cancelling...") with no double-fire.
    expect(invalidateSpy).toHaveBeenCalledTimes(2);
  });
});
