import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  lastStatusRequest,
  STATUS_POLL_MS,
  statusRequestOf,
  useWorkspaceStatus,
} from "@/api/queries";
import type { WorkspaceStatus } from "@/api/workspace";
import type { WorkspaceLockState } from "./workspaceLockContext";

/** Status poll period while locked, and retry period of a failed unlock. */
export const LOCK_POLL_MS = STATUS_POLL_MS;

interface Floor {
  /** Only an answer to a status request sent after this one counts. */
  request: number;
  /** The floor was set by a launch the server accepted. */
  launched: boolean;
}

/**
 * P-0129: the Workspace lock as the server sees it.
 *
 * Locked while a job holds the workspace (`active_job`), and while the page
 * cannot know: until a status sent after this mount, after the answer to a
 * launch, or after a `WORKSPACE_LOCKED` refusal. "After" is the order the
 * requests were sent in, so an answer already on its way cannot unlock.
 *
 * Once the server is free, `prepareUnlock` brings the page back in line with
 * the server's config. The lock ends in the same commit as the function it
 * returns; a failure is retried and keeps the lock, except for loading data.
 */
export function useWorkspaceLock(
  prepareUnlock: (status: WorkspaceStatus) => Promise<() => void>,
) {
  const [floor, setFloor] = useState<Floor>(() => ({
    request: lastStatusRequest(),
    launched: false,
  }));
  const [launches, setLaunches] = useState(0);
  const [aligned, setAligned] = useState(false);
  const [failed, setFailed] = useState(false);

  const isHeld = (answer: WorkspaceStatus | undefined): boolean =>
    launches > 0 ||
    answer === undefined ||
    statusRequestOf(answer) <= floor.request ||
    (answer.active_job ?? null) !== null;

  // Read by event handlers and by the write funnel between renders.
  const lockedRef = useRef(true);
  const {
    data: status,
    isSuccess,
    isFetchedAfterMount,
    refetch,
  } = useWorkspaceStatus({
    refetchInterval: (query) =>
      isHeld(query.state.data) || !aligned ? LOCK_POLL_MS : false,
    insists: () => lockedRef.current,
  });

  const held = isHeld(status);
  const answered =
    status !== undefined && statusRequestOf(status) > floor.request;
  const holder = answered ? (status.active_job ?? null) : null;
  const locked = held || !aligned;
  const paused = launches === 0 && holder?.status === "paused";
  const training =
    launches > 0 ||
    (floor.launched && !answered) ||
    (holder !== null && holder.status !== "paused");

  lockedRef.current = locked;
  /** Counts the locks, so what one of them refused is not mixed with another. */
  const lockNumberRef = useRef(0);
  const refusalsRef = useRef(0);
  const preparingRef = useRef(false);
  const holderRef = useRef(holder);
  holderRef.current = holder;

  const recheck = useCallback(() => {
    void refetch();
  }, [refetch]);

  const holdUntilNextAnswer = useCallback(
    (launched: boolean) => {
      lockedRef.current = true;
      setFloor({ request: lastStatusRequest(), launched });
      void refetch();
    },
    [refetch],
  );

  const onRefused = useCallback(() => {
    refusalsRef.current += 1;
    holdUntilNextAnswer(false);
  }, [holdUntilNextAnswer]);

  const trackLaunch = useCallback(
    (launch: Promise<unknown>) => {
      lockedRef.current = true;
      setLaunches((n) => n + 1);
      const settle = (accepted: boolean) => {
        setLaunches((n) => n - 1);
        holdUntilNextAnswer(accepted);
      };
      launch.then(
        () => settle(true),
        () => settle(false),
      );
    },
    [holdUntilNextAnswer],
  );

  /**
   * Start a launch that first waits for the page's own writes. New input is
   * off at once, but writes already begun may still land until `send` runs.
   * If the page hears of another job meanwhile, by a status or by the refusal
   * of such a write, neither goes out.
   */
  const launch = useCallback(
    <P, T>(
      prepare: () => Promise<P>,
      send: (prepared: P) => Promise<T>,
    ): Promise<T> => {
      const run = async () => {
        preparingRef.current = true;
        const refusals = refusalsRef.current;
        let prepared: P;
        try {
          prepared = await prepare();
        } finally {
          preparingRef.current = false;
        }
        if (holderRef.current !== null || refusalsRef.current !== refusals) {
          throw new Error("Another job is using the workspace");
        }
        return send(prepared);
      };
      const running = run();
      trackLaunch(running);
      return running;
    },
    [trackLaunch],
  );

  const isLocked = useCallback(() => lockedRef.current, []);
  const lockNumber = useCallback(() => lockNumberRef.current, []);
  const refusesWrites = useCallback(
    () =>
      lockedRef.current &&
      !(preparingRef.current && holderRef.current === null),
    [],
  );

  const prepareUnlockRef = useRef(prepareUnlock);
  prepareUnlockRef.current = prepareUnlock;
  const statusRef = useRef(status);
  statusRef.current = status;
  useEffect(() => {
    if (held) {
      setAligned(false);
      setFailed(false);
      return;
    }
    if (aligned) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const attempt = async () => {
      try {
        if (statusRef.current === undefined) return;
        const commit = await prepareUnlockRef.current(statusRef.current);
        if (cancelled) return;
        commit();
        lockNumberRef.current += 1;
        setAligned(true);
      } catch (err) {
        if (cancelled) return;
        console.warn("Workspace unlock failed, retrying:", err);
        setFailed(true);
        timer = setTimeout(attempt, LOCK_POLL_MS);
      }
    };
    void attempt();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [held, aligned]);

  const unread = !held && !aligned && failed;
  const state = useMemo<Omit<WorkspaceLockState, "launch">>(
    () => ({
      configLocked: locked,
      dataLocked: locked && !paused && !unread,
      unread,
      paused,
      onRefused,
    }),
    [locked, paused, unread, onRefused],
  );

  return {
    status,
    /** P-0127: true once this mount's own status request was answered. */
    answeredSinceMount: isSuccess && isFetchedAfterMount,
    state,
    training,
    isLocked,
    refusesWrites,
    lockNumber,
    launch,
    recheck,
  };
}
