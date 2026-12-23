/**
 * P-0129: the Workspace lock follows the server's `active_job`.
 *
 * Every status request is answered by hand, so the order of requests,
 * launches and answers is the test's. Timers are fake: the poll is counted.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { WorkspaceStatus } from "@/api/workspace";
import { LOCK_POLL_MS, useWorkspaceLock } from "./useWorkspaceLock";

type Holder = WorkspaceStatus["active_job"];

const { requests } = vi.hoisted(() => ({
  requests: [] as Array<{
    answer: (holder: Holder) => Promise<void>;
    fail: () => Promise<void>;
  }>,
}));

const flush = () =>
  act(async () => void (await vi.advanceTimersByTimeAsync(0)));

vi.mock("@/api/workspace", () => ({
  fetchWorkspaceStatus: () =>
    new Promise((resolve, reject) => {
      requests.push({
        answer: async (holder) => {
          resolve({ has_data: true, active_job: holder });
          await flush();
        },
        fail: async () => {
          reject(new Error("offline"));
          await flush();
        },
      });
    }),
}));

const RUNNING: Holder = { job_id: "j1", status: "running" };
const PAUSED: Holder = { job_id: "j1", status: "paused" };

let queryClient: QueryClient;
let commits: number;
let prepare: () => Promise<() => void>;
/** `configLocked` of every render, in order. */
let seen: boolean[];

function openLock() {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  return renderHook(
    () => {
      const lock = useWorkspaceLock(() => prepare());
      seen.push(lock.state.configLocked);
      return lock;
    },
    { wrapper },
  ).result;
}

const wait = (ms: number) =>
  act(async () => void (await vi.advanceTimersByTimeAsync(ms)));

beforeEach(() => {
  vi.useFakeTimers();
  requests.length = 0;
  seen = [];
  commits = 0;
  prepare = async () => () => {
    commits += 1;
  };
  queryClient = new QueryClient();
});

afterEach(() => {
  cleanup();
  queryClient.clear();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("useWorkspaceLock", () => {
  it("is locked until the first answer, then asks no more", async () => {
    const lock = openLock();
    expect(lock.current.state).toMatchObject({
      configLocked: true,
      dataLocked: true,
      paused: false,
    });
    expect(lock.current.training).toBe(false);

    await requests[0].answer(null);
    expect(lock.current.state.configLocked).toBe(false);
    expect(lock.current.isLocked()).toBe(false);
    expect(commits).toBe(1);

    await wait(LOCK_POLL_MS * 5);
    expect(requests).toHaveLength(1);
  });

  it("does not trust the cached answer of an earlier visit", async () => {
    const first = renderHook(() => useWorkspaceLock(() => prepare()), {
      wrapper: ({ children }) => (
        <QueryClientProvider client={queryClient}>
          {children}
        </QueryClientProvider>
      ),
    });
    await requests[0].answer(null);
    first.unmount();

    const lock = openLock();
    await flush();
    expect(lock.current.status?.active_job).toBeNull();
    expect(lock.current.state.configLocked).toBe(true);
    await requests[1].answer(RUNNING);
    expect(lock.current.state.configLocked).toBe(true);
    expect(seen).not.toContain(false);
  });

  it("asks every 2 s while a job holds the workspace, also after a failure", async () => {
    const lock = openLock();
    await requests[0].answer(RUNNING);
    expect(lock.current.training).toBe(true);

    await wait(LOCK_POLL_MS);
    expect(requests).toHaveLength(2);
    await requests[1].fail();
    expect(lock.current.state.configLocked).toBe(true);
    await wait(LOCK_POLL_MS);
    expect(requests).toHaveLength(3);
    await requests[2].fail();
    await wait(LOCK_POLL_MS);
    expect(requests).toHaveLength(4);

    await requests[3].answer(null);
    expect(lock.current.state.configLocked).toBe(false);
    expect(lock.current.training).toBe(false);
    await wait(LOCK_POLL_MS * 5);
    expect(requests).toHaveLength(4);
  });

  it("keeps asking when the first request fails", async () => {
    const lock = openLock();
    await requests[0].fail();
    await wait(LOCK_POLL_MS);
    expect(requests).toHaveLength(2);
    expect(lock.current.state.configLocked).toBe(true);
    await requests[1].answer(null);
    expect(lock.current.state.configLocked).toBe(false);
  });

  it("admits data, but no config, under a paused Tune", async () => {
    const lock = openLock();
    await requests[0].answer(PAUSED);
    expect(lock.current.state).toMatchObject({
      configLocked: true,
      dataLocked: false,
      paused: true,
    });
    expect(lock.current.training).toBe(false);
  });

  it("holds from the click to an answer asked for after the launch", async () => {
    const lock = openLock();
    await requests[0].answer(null);
    seen = [];

    // Asked before the launch, answered after it: it cannot know the job.
    act(() => lock.current.recheck());
    expect(requests).toHaveLength(2);

    let accept: (v: { job_id: string }) => void = () => {};
    let launched: Promise<unknown> = Promise.resolve();
    act(() => {
      launched = lock.current.launch(
        async () => "config",
        () =>
          new Promise<{ job_id: string }>((resolve) => {
            accept = resolve;
          }),
      );
    });
    expect(lock.current.isLocked()).toBe(true);
    expect(lock.current.training).toBe(true);
    await requests[1].answer(null);
    expect(lock.current.state.configLocked).toBe(true);

    await act(async () => {
      accept({ job_id: "j1" });
      await launched;
    });
    await flush();
    const afterLaunch = requests.length;
    expect(lock.current.training).toBe(true);
    await requests[afterLaunch - 1].answer(RUNNING);
    expect(lock.current.state.configLocked).toBe(true);
    // The render at the click may still be the unlocked one; none after it.
    expect(seen.slice(seen.indexOf(true))).not.toContain(false);

    await wait(LOCK_POLL_MS);
    await requests[requests.length - 1].answer(null);
    expect(lock.current.state.configLocked).toBe(false);
  });

  it("a launch refused by the server ends the lock with the next answer", async () => {
    const lock = openLock();
    await requests[0].answer(null);
    let refused: unknown;
    await act(async () => {
      await lock.current
        .launch(
          async () => null,
          () => Promise.reject(new Error("422")),
        )
        .catch((err: unknown) => {
          refused = err;
        });
    });
    expect(refused).toEqual(new Error("422"));
    expect(lock.current.state.configLocked).toBe(true);
    expect(lock.current.training).toBe(false);
    await requests[requests.length - 1].answer(null);
    expect(lock.current.state.configLocked).toBe(false);
  });

  it("lets writes begun before the click pass, and new ones only then", async () => {
    const lock = openLock();
    await requests[0].answer(null);
    let prepared: () => void = () => {};
    let refusedDuringSend: boolean | null = null;
    let launched: Promise<unknown> = Promise.resolve();
    act(() => {
      launched = lock.current.launch(
        () =>
          new Promise<void>((resolve) => {
            prepared = resolve;
          }),
        async () => {
          refusedDuringSend = lock.current.refusesWrites();
        },
      );
    });
    expect(lock.current.isLocked()).toBe(true);
    expect(lock.current.refusesWrites()).toBe(false);
    await act(async () => {
      prepared();
      await launched;
    });
    expect(refusedDuringSend).toBe(true);
  });

  it("locks after a refusal until an answer asked for after it", async () => {
    const lock = openLock();
    await requests[0].answer(null);
    act(() => lock.current.state.onRefused());
    expect(lock.current.state.configLocked).toBe(true);
    expect(requests).toHaveLength(2);
    await requests[1].answer(null);
    expect(lock.current.state.configLocked).toBe(false);
    expect(commits).toBe(2); // the first answer, and the end of this lock
  });

  it("stays locked and tries again when the page cannot be brought in line", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    let attempts = 0;
    prepare = async () => {
      attempts += 1;
      if (attempts < 3) throw new Error("config unavailable");
      return () => {
        commits += 1;
      };
    };
    const lock = openLock();
    await requests[0].answer(null);
    expect(attempts).toBe(1);
    expect(lock.current.state.configLocked).toBe(true);
    await wait(LOCK_POLL_MS);
    expect(attempts).toBe(2);
    expect(lock.current.state.configLocked).toBe(true);
    await wait(LOCK_POLL_MS);
    expect(attempts).toBe(3);
    expect(commits).toBe(1);
    expect(lock.current.state.configLocked).toBe(false);
  });

  it("drops an unlock that a new job overtook", async () => {
    let ready: (commit: () => void) => void = () => {};
    prepare = () =>
      new Promise((resolve) => {
        ready = resolve;
      });
    const lock = openLock();
    await requests[0].answer(null);
    act(() => lock.current.recheck());
    await requests[1].answer(RUNNING);
    await act(async () =>
      ready(() => {
        commits += 1;
      }),
    );
    expect(commits).toBe(0);
    expect(lock.current.state.configLocked).toBe(true);
    expect(seen).not.toContain(false);
  });
});
