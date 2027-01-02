import {
  type RefObject,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import type { ConfigWriteFunnel, WriteReason } from "./useConfigWriteFunnel";

/**
 * P-0131: the funnel writes that replace the whole config. The Data Panel
 * takes their answer over; an import does the same outside the funnel.
 */
export const REPLACING_REASONS: ReadonlySet<WriteReason> = new Set<WriteReason>(
  ["preset-load", "undo", "redo", "apply-to-fit"],
);

/**
 * P-0131: run one operation that replaces the whole config.
 *
 * The write counts as pending (`isWritePending`) from the call until the page
 * has rendered what the operation took over, so a launch waiting for it reads
 * the new selection. `replacing` turns the inputs off and holds the automatic
 * corrections back meanwhile. It is not the Workspace lock: a launch stays
 * possible. Callers refuse to start while another write is pending.
 */
export function useConfigReplacement(funnelRef: RefObject<ConfigWriteFunnel>) {
  // A new object each time, so the end renders also when React batches it with
  // the start (a preset that needed no write).
  const [state, setState] = useState({ replacing: false });
  const endedRef = useRef<Array<() => void>>([]);
  const releaseEnded = useCallback(() => {
    for (const release of endedRef.current.splice(0)) release();
  }, []);

  const replaceConfig = useCallback(
    async <T>(
      write: () => Promise<T>,
      afterRender?: () => void,
    ): Promise<T> => {
      const release = funnelRef.current.holdPending?.() ?? (() => {});
      const lifetime = funnelRef.current.lifetime?.();
      setState({ replacing: true });
      try {
        return await write();
      } finally {
        if (lifetime?.aborted) {
          release(); // the page is gone, nothing renders any more
        } else {
          endedRef.current.push(() => {
            if (!lifetime?.aborted) afterRender?.();
            release();
          });
          setState({ replacing: false });
        }
      }
    },
    [funnelRef],
  );

  // A passive effect of the page: the Data Panel's handle and its sync effect
  // are up to date by then.
  useEffect(() => {
    if (!state.replacing) releaseEnded();
  }, [state, releaseEnded]);
  useEffect(() => releaseEnded, [releaseEnded]);

  return { replacing: state.replacing, replaceConfig };
}
