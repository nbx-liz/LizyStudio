import { useQueryClient } from "@tanstack/react-query";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { isWorkspaceReplaced } from "@/api/errors";
import {
  lastStatusRequest,
  STATUS_POLL_MS,
  statusRequestOf,
  useWorkspaceStatus,
} from "@/api/queries";
import { queryKeys } from "@/api/queryKeys";
import type { WorkspaceStatus } from "@/api/workspace";
import { trackWorkspaceWork } from "@/lib/workspace-work";
import type { WorkspaceLockState } from "./workspaceLockContext";

/** Status poll period while locked, and retry period of a failed unlock. */
export const LOCK_POLL_MS = STATUS_POLL_MS;

const sameDataRef = (a?: WorkspaceStatus, b?: WorkspaceStatus) =>
  JSON.stringify(a?.data_ref ?? null) === JSON.stringify(b?.data_ref ?? null);

interface Floor {
  /** Only an answer to a status request sent after this one counts. */
  request: number;
  /** The floor was set by a launch the server accepted. */
  launched: boolean;
}

export interface WorkspaceReturn {
  event: string;
  time: number;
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
  prepareUnlock: (status: WorkspaceStatus) => Promise<(() => void) | undefined>,
  observeStatus?: (status: WorkspaceStatus) => void,
  alignmentFloor = 0,
  sharedLastReturn?: { current: WorkspaceReturn | null },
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
  const returnFloor = useRef<number | null>(null);
  const leftSinceReturn = useRef(false);
  const localLastReturn = useRef<WorkspaceReturn | null>(null);
  const lastReturn = sharedLastReturn ?? localLastReturn;
  /** Counts every sign of another job; the job may have ended since. */
  const rivalsRef = useRef(0);
  const receiveStatus = useCallback(
    (answer: WorkspaceStatus) => {
      observeStatus?.(answer);
      if ((answer.active_job ?? null) === null) return;
      rivalsRef.current += 1;
      lockedRef.current = true;
    },
    [observeStatus],
  );
  const {
    data: status,
    isSuccess,
    isFetchedAfterMount,
    refetch,
  } = useWorkspaceStatus({
    refetchInterval: (query) =>
      isHeld(query.state.data) || !aligned ? LOCK_POLL_MS : false,
    insists: () => lockedRef.current,
    returnFloor,
    onAnswer: receiveStatus,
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
  /** `rivalsRef` at the start of the launch being prepared. */
  const preparingRef = useRef<number | null>(null);

  const mounted = useRef(false);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const recheck = useCallback(() => {
    if (!mounted.current) return;
    // A pending return can already tell us that the Workspace changed.
    void refetch({ cancelRefetch: returnFloor.current === null });
  }, [refetch]);

  // The handover compares only answers to requests sent after this floor.
  const askAfterNow = useCallback(() => {
    const request = lastStatusRequest();
    if (mounted.current) {
      // A return can ask for a newer answer during this check.
      leftSinceReturn.current = true;
      returnFloor.current = request;
      void refetch();
    }
    return request;
  }, [refetch]);

  useEffect(() => {
    const checkReturn = ({ type }: Event) => {
      if (!mounted.current) return;
      const time = performance.now();
      const previous = lastReturn.current;
      if (previous && previous.event !== type && time - previous.time < 1000) {
        lastReturn.current = null;
        return;
      }
      // Focus and visibility can both ask while the same query is pending.
      const alreadyAsking = returnFloor.current !== null;
      if (alreadyAsking && !leftSinceReturn.current) return;
      lastReturn.current = { event: type, time };
      leftSinceReturn.current = false;
      returnFloor.current = lastStatusRequest();
      void refetch({ cancelRefetch: !alreadyAsking });
    };
    const onLeave = () => {
      leftSinceReturn.current = true;
      lastReturn.current = null;
    };
    const onVisibilityChange = (event: Event) => {
      if (document.visibilityState === "hidden") onLeave();
      else checkReturn(event);
    };
    window.addEventListener("focus", checkReturn);
    window.addEventListener("blur", onLeave);
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      window.removeEventListener("focus", checkReturn);
      window.removeEventListener("blur", onLeave);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [lastReturn, refetch]);

  const holdUntilNextAnswer = useCallback(
    (launched: boolean) => {
      if (!mounted.current) return;
      lockedRef.current = true;
      setFloor({ request: lastStatusRequest(), launched });
      void refetch();
    },
    [refetch],
  );

  const onRefused = useCallback(() => {
    rivalsRef.current += 1;
    holdUntilNextAnswer(false);
  }, [holdUntilNextAnswer]);

  const trackLaunch = useCallback(
    (launch: Promise<unknown>) => {
      trackWorkspaceWork(launch);
      lockedRef.current = true;
      setLaunches((n) => n + 1);
      const settle = (accepted: boolean, reopening = false) => {
        if (!mounted.current) return;
        setLaunches((n) => n - 1);
        if (!reopening) holdUntilNextAnswer(accepted);
      };
      launch.then(
        () => settle(true),
        (err) => settle(false, isWorkspaceReplaced(err)),
      );
    },
    [holdUntilNextAnswer],
  );

  /**
   * Start a launch that first waits for the page's own writes. New input is
   * off at once, but writes already begun may still land until `send` runs.
   * If the page hears of another job meanwhile, by a status or by the refusal
   * of such a write, neither goes out, also when that job has ended: the
   * config they were made for may have changed.
   */
  const launch = useCallback(
    <P, T>(
      prepare: () => Promise<P>,
      send: (prepared: P) => Promise<T>,
    ): Promise<T> => {
      const refusal = "Another job is using the workspace";
      if (lockedRef.current) return Promise.reject(new Error(refusal));
      const run = async () => {
        const rivals = rivalsRef.current;
        preparingRef.current = rivals;
        let prepared: P;
        try {
          prepared = await prepare();
        } finally {
          preparingRef.current = null;
        }
        if (rivalsRef.current !== rivals) {
          throw new Error(refusal);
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
    () => lockedRef.current && preparingRef.current !== rivalsRef.current,
    [],
  );

  const prepareUnlockRef = useRef(prepareUnlock);
  prepareUnlockRef.current = prepareUnlock;
  const queryClient = useQueryClient();
  // A data handover can make the current answer too old to align with.
  const canAlign =
    alignmentFloor === 0 ||
    (status !== undefined && statusRequestOf(status) > alignmentFloor);
  useEffect(() => {
    if (held) {
      setAligned(false);
      setFailed(false);
      return;
    }
    if (aligned || !canAlign) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // From the cache: the last answer may not have been rendered yet.
    const latest = () =>
      queryClient.getQueryData<WorkspaceStatus>(queryKeys.workspaceStatus());
    const attempt = async () => {
      try {
        const answer = latest();
        if (
          answer === undefined ||
          (alignmentFloor > 0 && statusRequestOf(answer) <= alignmentFloor)
        ) {
          return;
        }
        const commit = await prepareUnlockRef.current(answer);
        if (cancelled || !commit) return;
        const now = latest();
        if ((now?.active_job ?? null) !== null) {
          // The next render ends this attempt, unless that job is gone by then.
          timer = setTimeout(attempt, 0);
          return;
        }
        // Other data turned up meanwhile. Start over only now: a read left
        // behind would land after the unlock.
        if (!sameDataRef(now, answer)) return void attempt();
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
  }, [held, aligned, alignmentFloor, canAlign, queryClient]);

  const unread = !held && !aligned && failed;
  const state = useMemo<
    Omit<
      WorkspaceLockState,
      "launch" | "replacing" | "replaceConfig" | "showConfig" | "configNumber"
    >
  >(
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
    askAfterNow,
  };
}
