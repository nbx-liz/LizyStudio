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
    signal: AbortSignal;
  }>,
}));

const flush = () =>
  act(async () => void (await vi.advanceTimersByTimeAsync(0)));

vi.mock("@/api/workspace", () => ({
  fetchWorkspaceStatus: ({ signal }: { signal: AbortSignal }) =>
    new Promise((resolve, reject) => {
      requests.push({
        signal,
        answer: async (holder) => {
          resolve({
            contents_id: "contents-1",
            refit_running: false,
            has_data: true,
            active_job: holder,
          });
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

  it("asks every 2 s beside an unanswered request, and takes any answer", async () => {
    const lock = openLock();
    for (let sent = 1; sent <= 3; sent += 1) {
      expect(requests).toHaveLength(sent);
      await wait(LOCK_POLL_MS);
    }
    // Slow, not lost: the first request is still open after three periods.
    expect(requests).toHaveLength(4);
    expect(lock.current.state.configLocked).toBe(true);
    await requests[0].answer(null);
    expect(lock.current.state.configLocked).toBe(false);
    expect(requests.map(({ signal }) => signal.aborted)).toEqual([
      true,
      true,
      true,
      true,
    ]);
    await wait(LOCK_POLL_MS * 5);
    expect(requests).toHaveLength(4);
  });

  it.each([7500, 45_000])(
    "a request that hangs does not keep out answers that take %i ms",
    async (latency) => {
      const lock = openLock();
      let answered = 1; // the first request is never answered
      let elapsed = 0;
      while (lock.current.state.configLocked && elapsed < latency * 4) {
        await wait(500);
        elapsed += 500;
        // Request n was sent n periods after the first.
        while (answered * LOCK_POLL_MS + latency <= elapsed) {
          const request = requests[answered];
          answered += 1;
          if (!request.signal.aborted) await request.answer(null);
        }
      }
      expect(lock.current.state.configLocked).toBe(false);
      const sent = requests.length;
      // One every 2 s until then, never more than four open, and none after.
      expect(sent).toBe(Math.floor(elapsed / LOCK_POLL_MS) + 1);
      expect(requests.every(({ signal }) => signal.aborted)).toBe(true);
      await wait(LOCK_POLL_MS * 5);
      expect(requests).toHaveLength(sent);
    },
  );

  it("requests that hang together do not hold up a server that recovers", async () => {
    const lock = openLock();
    await wait(LOCK_POLL_MS * 3); // the first three hang
    await wait(3000);
    expect(requests[3].signal.aborted).toBe(false);
    await requests[3].answer(null);
    expect(lock.current.state.configLocked).toBe(false);
  });

  it("keeps the oldest two and the newest two of the unanswered requests", async () => {
    const lock = openLock();
    await wait(LOCK_POLL_MS * 9);
    expect(requests).toHaveLength(10);
    const open = requests.filter(({ signal }) => !signal.aborted);
    expect(open).toEqual([...requests.slice(0, 2), ...requests.slice(-2)]);
    // A failure beside open requests changes nothing.
    await requests[9].fail();
    expect(lock.current.state.configLocked).toBe(true);
    // However slow, the first answer counts.
    await requests[0].answer(null);
    expect(lock.current.state.configLocked).toBe(false);
  });

  it("asks no more after the unlock beside a request left unanswered", async () => {
    let ready: (commit: () => void) => void = () => {};
    prepare = () =>
      new Promise((resolve) => {
        ready = resolve;
      });
    const lock = openLock();
    await requests[0].answer(null);
    await wait(LOCK_POLL_MS);
    expect(requests).toHaveLength(2);
    await act(async () => ready(() => {}));
    expect(lock.current.state.configLocked).toBe(false);
    await wait(LOCK_POLL_MS * 5);
    expect(requests).toHaveLength(2);

    // The window comes back, and that request hangs too.
    act(() => lock.current.recheck());
    expect(requests).toHaveLength(3);
    await wait(LOCK_POLL_MS * 5);
    expect(requests).toHaveLength(3);
  });

  it("asks every 2 s until the page is in line, then no more", async () => {
    let ready: (commit: () => void) => void = () => {};
    let attempts = 0;
    prepare = () => {
      attempts += 1;
      return new Promise((resolve) => {
        ready = resolve;
      });
    };
    const lock = openLock();
    await requests[0].answer(null);
    for (let sent = 1; sent <= 3; sent += 1) {
      expect(requests).toHaveLength(sent);
      expect(lock.current.state.configLocked).toBe(true);
      await wait(LOCK_POLL_MS);
      await requests[sent].answer(null);
    }
    expect(attempts).toBe(1);
    await act(async () => ready(() => {}));
    expect(lock.current.state.configLocked).toBe(false);
    await wait(LOCK_POLL_MS * 5);
    expect(requests).toHaveLength(4);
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

  it("a launch that hears of another job meanwhile is not sent", async () => {
    const lock = openLock();
    await requests[0].answer(null);
    let prepared: () => void = () => {};
    const send = vi.fn(async () => {});
    let failure: unknown;
    act(() => {
      lock.current
        .launch(
          () =>
            new Promise<void>((resolve) => {
              prepared = resolve;
            }),
          send,
        )
        .catch((err: unknown) => {
          failure = err;
        });
    });
    expect(lock.current.refusesWrites()).toBe(false);
    act(() => lock.current.recheck());
    await requests[1].answer(PAUSED);
    expect(lock.current.refusesWrites()).toBe(true);
    await act(async () => prepared());
    expect(send).toHaveBeenCalledTimes(0);
    expect(failure).toEqual(new Error("Another job is using the workspace"));
    expect(lock.current.state.configLocked).toBe(true);
  });

  it("a launch that heard of a job is not sent when that job has ended", async () => {
    const lock = openLock();
    await requests[0].answer(null);
    let prepared: () => void = () => {};
    const send = vi.fn(async () => {});
    let outcome = "";
    act(() => {
      lock.current
        .launch(
          () =>
            new Promise<void>((resolve) => {
              prepared = resolve;
            }),
          send,
        )
        .catch((err: Error) => {
          outcome = err.message;
        });
    });
    expect(lock.current.refusesWrites()).toBe(false);
    act(() => lock.current.recheck());
    await requests[1].answer(RUNNING);
    act(() => lock.current.recheck());
    await requests[2].answer(null);
    expect(lock.current.refusesWrites()).toBe(true);
    await act(async () => prepared());
    await flush();
    expect(send).toHaveBeenCalledTimes(0);
    expect(outcome).toBe("Another job is using the workspace");
    expect(lock.current.state.configLocked).toBe(true);
    await requests[requests.length - 1].answer(null);
    expect(lock.current.state.configLocked).toBe(false);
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

  it("does not unlock on data that the last answer no longer names", async () => {
    const commit = vi.fn();
    const ready: Array<() => void> = [];
    prepare = () =>
      new Promise((resolve) => {
        ready.push(() => resolve(commit));
      });
    openLock();
    await requests[0].answer(null);
    const [key] = queryClient.getQueryCache().getAll();
    // The answer is in the cache, but not yet on the page.
    await act(async () => {
      ready[0]();
      queryClient.setQueryData(key.queryKey, {
        ...(key.state.data as object),
        data_ref: { path: "/c.csv", filename: "c.csv", shape: [1, 1] },
      });
    });
    expect(ready).toHaveLength(2);
    expect(commit).toHaveBeenCalledTimes(0);
    await act(async () => ready[1]());
    expect(commit).toHaveBeenCalledTimes(1);
  });

  it("does not unlock on an answer that a new job overtook unseen", async () => {
    const commit = vi.fn();
    const ready: Array<() => void> = [];
    prepare = () =>
      new Promise((resolve) => {
        ready.push(() => resolve(commit));
      });
    openLock();
    await requests[0].answer(null);
    const [key] = queryClient.getQueryCache().getAll();
    // The answer is in the cache, but not yet on the page.
    await act(async () => {
      ready[0]();
      queryClient.setQueryData(key.queryKey, {
        ...(key.state.data as object),
        active_job: RUNNING,
      });
    });
    expect(commit).toHaveBeenCalledTimes(0);
    await wait(LOCK_POLL_MS);
    expect(commit).toHaveBeenCalledTimes(0);
    await requests[requests.length - 1].answer(null);
    await act(async () => ready[ready.length - 1]());
    expect(commit).toHaveBeenCalledTimes(1);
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
