import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useJobLifecycle } from "./useJobLifecycle";

vi.mock("@/api/jobs", () => ({
  fetchJob: vi.fn().mockResolvedValue({
    job_id: "j1",
    status: "running",
  }),
  cancelJob: vi.fn().mockResolvedValue(undefined),
}));

vi.mock("@/api/websocket", () => ({
  connectJobProgress: vi.fn(() => () => {}),
}));

import { cancelJob, fetchJob } from "@/api/jobs";
import { connectJobProgress } from "@/api/websocket";

function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return createElement(QueryClientProvider, { client: qc }, children);
}

beforeEach(() => {
  vi.clearAllMocks();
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

  // --------------------------------------------------------------------
  // Issue #616 — one cancel reports the terminal state once
  // --------------------------------------------------------------------
  describe("onTerminal count around a cancel (Issue #616)", () => {
    const fetchMock = fetchJob as ReturnType<typeof vi.fn>;
    const cancelMock = cancelJob as ReturnType<typeof vi.fn>;
    const socketMock = connectJobProgress as ReturnType<typeof vi.fn>;
    let status: string;

    beforeEach(() => {
      status = "running";
      fetchMock.mockImplementation(async () => ({ job_id: "j1", status }));
    });

    afterEach(() => {
      fetchMock.mockResolvedValue({ job_id: "j1", status: "running" });
      cancelMock.mockResolvedValue(undefined);
    });

    async function mountRunning() {
      const onTerminal = vi.fn();
      const { result } = renderHook(
        () => useJobLifecycle({ jobId: "j1", onTerminal }),
        { wrapper },
      );
      await waitFor(() => expect(result.current.job?.status).toBe("running"));
      return { result, onTerminal };
    }

    /** Cancel, then wait until the hook has rendered *seen*. */
    async function cancelAndSettle(
      result: { current: ReturnType<typeof useJobLifecycle> },
      seen: string,
    ) {
      await act(async () => {
        await result.current.cancel();
      });
      await waitFor(() => expect(result.current.job?.status).toBe(seen));
    }

    it("fires once when the refetch shows the cancelled job", async () => {
      const { result, onTerminal } = await mountRunning();
      cancelMock.mockImplementationOnce(async () => {
        status = "cancelled";
      });

      await cancelAndSettle(result, "cancelled");

      expect(onTerminal).toHaveBeenCalledTimes(1);
    });

    it("fires once when the job reaches cancelled after the refetch", async () => {
      const { result, onTerminal } = await mountRunning();

      await cancelAndSettle(result, "running");
      expect(onTerminal).toHaveBeenCalledTimes(1);

      status = "cancelled";
      await act(async () => {
        await result.current.refetchJob();
      });
      await waitFor(() => expect(result.current.job?.status).toBe("cancelled"));

      expect(onTerminal).toHaveBeenCalledTimes(1);
    });

    it("keeps the WebSocket for a job that still runs after an accepted cancel", async () => {
      const calls: string[] = [];
      // One client for all renders: the shared wrapper makes a new one each time.
      const qc = new QueryClient({
        defaultOptions: { queries: { retry: false, gcTime: 0 } },
      });
      const { result, rerender } = renderHook(
        // A new callback each render, as an unmemoised parent passes it.
        () =>
          useJobLifecycle({ jobId: "j1", onTerminal: () => calls.push("end") }),
        {
          wrapper: ({ children }: { children: ReactNode }) =>
            createElement(QueryClientProvider, { client: qc }, children),
        },
      );
      await waitFor(() => expect(result.current.job?.status).toBe("running"));
      await cancelAndSettle(result, "running");
      expect(calls).toEqual(["end"]);

      socketMock.mockClear();
      rerender();

      // 1 call: the subscription follows the new callback.
      expect(socketMock).toHaveBeenCalledTimes(1);
      status = "cancelled";
      await act(async () => {
        socketMock.mock.calls[0][1].onError({
          type: "error",
          message: "cancelled",
        });
      });
      // The terminal message still refreshes the job, and is not reported again.
      await waitFor(() => expect(result.current.job?.status).toBe("cancelled"));
      expect(calls).toEqual(["end"]);
    });

    it("fires once when the WebSocket reports the end during the cancel", async () => {
      const { result, onTerminal } = await mountRunning();
      const handlers = socketMock.mock.calls.at(-1)?.[1];
      cancelMock.mockImplementationOnce(async () => {
        status = "cancelled";
        handlers.onError({ type: "error", message: "cancelled" });
      });

      await cancelAndSettle(result, "cancelled");

      expect(onTerminal).toHaveBeenCalledTimes(1);
    });

    it("fires once when the cancel response is lost but the job was cancelled", async () => {
      const { result, onTerminal } = await mountRunning();
      cancelMock.mockImplementationOnce(async () => {
        status = "cancelled";
        throw new Error("network error");
      });

      await cancelAndSettle(result, "cancelled");

      expect(onTerminal).toHaveBeenCalledTimes(1);
    });

    it.each(["poll", "websocket"])(
      "fires once when the cancel response is lost and the job is cancelled later (%s)",
      async (observer) => {
        const { result, onTerminal } = await mountRunning();
        cancelMock.mockRejectedValueOnce(new Error("network error"));

        await cancelAndSettle(result, "running");
        // The release of the running flag (Issue #237).
        expect(onTerminal).toHaveBeenCalledTimes(1);

        status = "cancelled";
        await act(async () => {
          if (observer === "poll") {
            await result.current.refetchJob();
          } else {
            socketMock.mock.calls.at(-1)?.[1].onError({
              type: "error",
              code: "JOB_CANCELLED",
              message: "Job cancelled",
            });
          }
        });
        await waitFor(() =>
          expect(result.current.job?.status).toBe("cancelled"),
        );

        expect(onTerminal).toHaveBeenCalledTimes(1);
      },
    );

    // Every order of the cancel response, the refetch and the WebSocket.
    const orders = ["accepted", "lost"].flatMap((response) =>
      ["running", "cancelled", "error"].flatMap((refetch) =>
        ["before response", "during refetch", "after cancel", "never"].map(
          (socket) => ({ response, refetch, socket }),
        ),
      ),
    );
    it.each(orders)(
      "fires once for a cancelled job: response $response, refetch $refetch, WebSocket $socket",
      async ({ response, refetch, socket }) => {
        const { result, onTerminal } = await mountRunning();
        // The subscription that is live now, or the last one once it is closed
        // (a message already queued when the hook disconnected).
        const sendCancelled = () =>
          socketMock.mock.calls.at(-1)?.[1].onError({
            type: "error",
            code: "JOB_CANCELLED",
            message: "Job cancelled",
          });
        let onRefetch = socket === "during refetch" ? sendCancelled : undefined;
        cancelMock.mockImplementationOnce(async () => {
          if (socket === "before response") sendCancelled();
          if (response === "lost") throw new Error("network error");
        });
        fetchMock.mockImplementation(async () => {
          await Promise.resolve();
          const send = onRefetch;
          onRefetch = undefined;
          send?.();
          if (refetch === "error") throw new Error("network error");
          return { job_id: "j1", status: refetch };
        });

        await act(async () => {
          await result.current.cancel();
        });
        if (socket === "after cancel") act(sendCancelled);
        fetchMock.mockResolvedValue({ job_id: "j1", status: "cancelled" });
        await act(async () => {
          await result.current.refetchJob();
        });
        await waitFor(() =>
          expect(result.current.job?.status).toBe("cancelled"),
        );

        expect(onTerminal).toHaveBeenCalledTimes(1);
      },
    );

    it("fires once when the job completes while a rejected cancel is settling", async () => {
      const { result, onTerminal } = await mountRunning();
      cancelMock.mockRejectedValueOnce(new Error("500"));
      let sent = false;
      fetchMock.mockImplementation(async () => {
        await Promise.resolve();
        if (!sent) {
          sent = true;
          socketMock.mock.calls.at(-1)?.[1].onCompleted({ type: "completed" });
        }
        return { job_id: "j1", status: "running" };
      });

      await act(async () => {
        await result.current.cancel();
      });
      // The completion has released the parent, so the cancel adds no call.
      expect(onTerminal).toHaveBeenCalledTimes(1);

      status = "completed";
      fetchMock.mockResolvedValue({ job_id: "j1", status });
      await act(async () => {
        await result.current.refetchJob();
      });
      await waitFor(() => expect(result.current.job?.status).toBe("completed"));

      expect(onTerminal).toHaveBeenCalledTimes(1);
    });

    it("still reports the real end after a rejected cancel", async () => {
      const { result, onTerminal } = await mountRunning();
      cancelMock.mockRejectedValueOnce(new Error("500"));

      await cancelAndSettle(result, "running");
      // The release of the running flag (Issue #237).
      expect(onTerminal).toHaveBeenCalledTimes(1);

      status = "completed";
      await act(async () => {
        await result.current.refetchJob();
      });
      await waitFor(() => expect(result.current.job?.status).toBe("completed"));

      // 2 calls: the release above + the job's own completion.
      expect(onTerminal).toHaveBeenCalledTimes(2);
    });
  });
});
