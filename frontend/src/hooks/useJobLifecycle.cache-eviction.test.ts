import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { expect, it, vi } from "vitest";
import { fetchJob } from "@/api/jobs";
import { connectJobProgress } from "@/api/websocket";
import { useJobLifecycle } from "./useJobLifecycle";

vi.mock("react", async (orig) => {
  const actual = await orig<typeof import("react")>();
  return { ...actual, default: actual, useMemo: (f: () => unknown) => f() };
});

vi.mock("@/api/jobs", () => ({ fetchJob: vi.fn(), cancelJob: vi.fn() }));
vi.mock("@/api/websocket", () => ({
  connectJobProgress: vi.fn(() => () => {}),
}));

it("does not renotify or reconnect after React discards its memo cache", async () => {
  const onTerminal = vi.fn();
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);
  vi.mocked(fetchJob, { partial: true }).mockResolvedValue({
    job_id: "A",
    status: "running",
  });
  const { result, rerender } = renderHook(
    () => useJobLifecycle({ jobId: "A", onTerminal }),
    { wrapper },
  );
  await waitFor(() => expect(result.current.job?.status).toBe("running"));

  const socket = vi.mocked(connectJobProgress).mock.lastCall?.[1];
  await act(async () => {
    socket?.onCompleted?.({ type: "completed", job_id: "A", message: "done" });
  });
  await waitFor(() =>
    expect(client.getQueryState(["job", "A"])?.fetchStatus).toBe("idle"),
  );
  expect(onTerminal).toHaveBeenCalledTimes(1);
  expect(result.current.job?.status).toBe("running");

  rerender();
  vi.mocked(fetchJob, { partial: true }).mockResolvedValue({
    job_id: "A",
    status: "completed",
  });
  await act(async () => {
    await client.invalidateQueries({ queryKey: ["job", "A"] });
  });
  await waitFor(() => expect(result.current.job?.status).toBe("completed"));

  expect.soft(onTerminal).toHaveBeenCalledTimes(1);
  // The initial subscription and the running-status subscription are expected.
  expect(connectJobProgress).toHaveBeenCalledTimes(2);
});
