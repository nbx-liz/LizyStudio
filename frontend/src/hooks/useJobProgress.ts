/**
 * WebSocket progress subscription + terminal-state fallback detection.
 *
 * Collapses the near-duplicate ``useEffect`` blocks that ResultsPanel
 * and JobDetail each owned:
 *   - subscribe to ``connectJobProgress`` when the job is running /
 *     pending (ResultsPanel also subscribed while the job was still
 *     undefined so a fast-completing re-tune child never lost events)
 *   - clear the in-memory ``progress`` state when a terminal message
 *     arrives
 *   - polling fallback: when the job status transitions to terminal
 *     via ``useJob``'s refetchInterval (the WebSocket may have missed
 *     the final message), fire the ``onTerminal`` callback and reset
 *     progress
 *
 * Before B-2, ResultsPanel considered ``prev === undefined`` to be a
 * valid "first observation of a terminal job" edge case (user clicks
 * on a re-tune child that already finished). JobDetail required
 * ``prev === "running"`` strictly, so that edge case silently no-oped.
 * This hook standardises on the more permissive detection.
 */

import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { queryKeys } from "@/api/queryKeys";
import type { JobDetail, ProgressMessage } from "@/api/types";
import { connectJobProgress } from "@/api/websocket";

export interface UseJobProgressParams {
  jobId: string | null;
  job: JobDetail | undefined;
  /** Called whenever a terminal state is reached (via WS or polling). */
  onTerminal?: () => void;
  /** When true, accumulate progress ``message`` strings into a log. */
  trackFoldLog?: boolean;
  /** Optional surface for WS ``error`` messages (e.g. toast). */
  onWsError?: (message: string) => void;
}

export interface UseJobProgress {
  progress: ProgressMessage | null;
  foldLog: string[];
  /**
   * P-0117 D4: distinct warning messages received over the WebSocket for
   * the selected job. Live only: the message is not replayed, so a late
   * subscriber reads ``job.warnings`` instead (see ``mergeJobWarnings``).
   */
  liveWarnings: string[];
  /** Manually clear the transient progress state (used by cancel). */
  clearProgress: () => void;
  /** Notify once for the selected job's terminal state. */
  fireTerminal: () => void;
}

export function isTerminalJobStatus(status: string | undefined): boolean {
  return (
    status === "completed" || status === "failed" || status === "cancelled"
  );
}

export function useJobProgress({
  jobId,
  job,
  onTerminal,
  trackFoldLog = false,
  onWsError,
}: UseJobProgressParams): UseJobProgress {
  const queryClient = useQueryClient();
  const [progress, setProgress] = useState<ProgressMessage | null>(null);
  const [foldLog, setFoldLog] = useState<string[]>([]);
  const [liveWarnings, setLiveWarnings] = useState<string[]>([]);

  // Per-job guard so we never fire ``onTerminal`` twice for the same job
  // when BOTH the WebSocket ``completed`` message AND the polling-
  // fallback effect observe the terminal transition (which happens on
  // every successful cancel / completion because ``onCompleted``
  // invalidates the job query, which then flips ``job.status`` and
  // triggers the polling effect with ``prev === "running"``).
  // A pending cancel retains its job's guard if the selection changes.
  const terminalGuard = useMemo(() => ({ jobId, fired: false }), [jobId]);
  const fireTerminal = useCallback(() => {
    if (terminalGuard.jobId === null || terminalGuard.fired) return;
    terminalGuard.fired = true;
    onTerminal?.();
  }, [onTerminal, terminalGuard]);

  // ------------------------------------------------------------------
  // WebSocket subscription
  // ------------------------------------------------------------------
  // Issue #339: once a terminal message has been observed for ``jobId``
  // we MUST NOT re-subscribe — the server's PR #329 replay would deliver
  // the cached terminal again and invalidateQueries below would fire a
  // second time per re-render cascade caused by unstable parent
  // callbacks (notify / handleJobDone / onTerminal). The
  // terminal notification guard is shared with polling and cancellation.
  // ``terminalInvalidatedRef`` separately guards
  // ``invalidateQueries`` so a duplicate WS terminal (live + replay race
  // for a still-running ``job?.status`` window) never fires the cache
  // refresh twice.
  const terminalInvalidatedRef = useRef<string | null>(null);

  useEffect(() => {
    if (!jobId) return;
    // Optimistically subscribe even while the job is still undefined
    // (child job just selected, first fetch has not resolved yet) —
    // without this a fast-completing re-tune child could drop its
    // events. If we already know the job is terminal, skip.
    if (isTerminalJobStatus(job?.status)) return;
    // Issue #339: skip if we have already observed terminal for this
    // jobId in this hook instance, even when the parent re-render
    // cascade flips ``fireTerminal`` / ``onWsError`` references.
    if (terminalGuard.fired) return;

    const invalidateOnce = () => {
      if (terminalInvalidatedRef.current === jobId) return;
      terminalInvalidatedRef.current = jobId;
      queryClient.invalidateQueries({ queryKey: queryKeys.job(jobId) });
      queryClient.invalidateQueries({ queryKey: queryKeys.jobs() });
    };

    const disconnect = connectJobProgress(jobId, {
      onProgress: (msg) => {
        setProgress(msg);
        if (trackFoldLog && msg.message) {
          setFoldLog((prev) => {
            const last = prev[prev.length - 1];
            if (last === msg.message) return prev;
            return [...prev, msg.message as string];
          });
        }
      },
      onCompleted: () => {
        setProgress(null);
        if (trackFoldLog) setFoldLog([]);
        invalidateOnce();
        fireTerminal();
      },
      onError: (msg) => {
        setProgress(null);
        if (trackFoldLog) setFoldLog([]);
        onWsError?.(msg.message);
        invalidateOnce();
        fireTerminal();
      },
      onWarning: (msg) => {
        // P-0117 D4: append only a message not already held (absorbs a
        // reconnect re-delivery). Not cleared on paused or terminal.
        setLiveWarnings((prev) =>
          prev.includes(msg.message) ? prev : [...prev, msg.message],
        );
      },
      onPaused: () => {
        // P-0099 v3-20e: paused is non-terminal — invalidate the
        // cached job state so the UI flips to the Resume / Cancel
        // affordances, but do NOT call fireTerminal: the WebSocket
        // stays open and the user can /unpause back to running on
        // the same connection.
        setProgress(null);
        if (trackFoldLog) setFoldLog([]);
        // Reset invalidation guard so a subsequent /unpause -> running
        // -> completed cycle still fires the terminal invalidation
        // exactly once for the new run.
        terminalInvalidatedRef.current = null;
        queryClient.invalidateQueries({ queryKey: queryKeys.job(jobId) });
        queryClient.invalidateQueries({ queryKey: queryKeys.jobs() });
      },
    });

    return () => disconnect();
  }, [
    jobId,
    job?.status,
    queryClient,
    trackFoldLog,
    fireTerminal,
    onWsError,
    terminalGuard,
  ]);

  // ------------------------------------------------------------------
  // Polling fallback — watch for status transitions into a terminal
  // state that the WebSocket may have missed.
  // ------------------------------------------------------------------
  const prevStatusRef = useRef<string | undefined>(undefined);
  const prevJobIdRef = useRef<string | null>(null);
  useEffect(() => {
    // Begin tracking status from scratch when the selected job id changes.
    if (prevJobIdRef.current !== jobId) {
      prevJobIdRef.current = jobId;
      prevStatusRef.current = undefined;
      terminalInvalidatedRef.current = null;
      setLiveWarnings((held) => (held.length === 0 ? held : []));
    }
    const prev = prevStatusRef.current;
    prevStatusRef.current = job?.status;
    if (!isTerminalJobStatus(job?.status)) return;
    // Fire when transitioning TO a terminal state from a non-terminal
    // one, OR when this is the first observation of a job that is
    // already terminal (the child-selection edge case — a fast re-tune
    // child may finish before the frontend subscribes).
    if (prev === undefined || prev === "running" || prev === "pending") {
      setProgress(null);
      if (trackFoldLog) setFoldLog([]);
      fireTerminal();
    }
  }, [jobId, job?.status, fireTerminal, trackFoldLog]);

  // Memoised so useJobLifecycle's cancel callback keeps a stable
  // reference across renders — see Issue #238.
  const clearProgress = useCallback(() => {
    setProgress(null);
    if (trackFoldLog) setFoldLog([]);
  }, [trackFoldLog]);

  return {
    progress,
    foldLog,
    liveWarnings,
    clearProgress,
    fireTerminal,
  };
}
