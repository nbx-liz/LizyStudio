import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useSearchParams } from "react-router-dom";

/**
 * Hook for the shared `?job_id=<id>` URL-param workflow used by both
 * WorkspacePage and InferencePage (docs/coupling-analysis.md B-8).
 *
 * Responsibilities:
 * - Normalize `searchParams.get("job_id")` so an explicitly empty
 *   `?job_id=` value reads back as `null` rather than `""`.
 * - Hydrate an internal state slot from the URL on mount.
 * - Re-sync state when the URL param changes after mount — important
 *   because the initializer only fires once, and external links / Jobs
 *   page navigation can push a new param without remounting the page.
 * - Keep a job the caller set without rewriting the URL (P-0129): the
 *   value the URL had then is ignored until the URL changes.
 * - Let callers `filter` URL candidates (e.g. InferencePage only
 *   accepts a job_id once the job appears in the completed list).
 * - Let callers provide a `fallbackJobId` (P-0102 v3-24a): when the URL
 *   carries no param, fall back to a server-derived id (typically
 *   `workspaceStatus.current_job_id`) so a browser reload re-attaches
 *   the Workspace to the previously-running job. Consumed at most once
 *   per mount; the URL remains the source of truth otherwise.
 * - Expose `setJobId(next, { writeUrl })` so the caller can update
 *   local state AND optionally push the new value back to
 *   `setSearchParams` in one call.
 */

const PARAM_KEY = "job_id";

export interface UseJobIdParamOptions {
  /**
   * Optional validator. When provided, URL-sourced candidate ids are
   * only copied into state when this returns true. Inference uses it
   * to require that the id already appears in the completed-jobs list.
   */
  filter?: (jobId: string) => boolean;
  /**
   * Optional server-derived fallback id (P-0102 v3-24a). Consumed only
   * when the URL carries no `?job_id=` param AND no local override has
   * been applied yet. Hydrated at most once per mount so a later
   * `setJobId(null)` does not re-pull the fallback. `filter` applies to
   * the fallback the same way it applies to the URL value.
   */
  fallbackJobId?: string | null;
}

export interface UseJobIdParamResult {
  jobId: string | null;
  /** Select the returned job if this launch still has priority. */
  pressLaunch: () => (jobId: string) => void;
  /**
   * Update the job id. Pass `{ writeUrl: true }` to also push the new
   * value through `setSearchParams` (or clear the param if `next` is
   * `null`); otherwise only the local state slot is touched, matching
   * Workspace's "URL is read-only" convention.
   */
  setJobId: (next: string | null, opts?: { writeUrl?: boolean }) => void;
}

function readParam(params: URLSearchParams): string | null {
  // `""` collapses to null so consumers never have to check both.
  return params.get(PARAM_KEY) || null;
}

export function useJobIdParam(
  options: UseJobIdParamOptions = {},
): UseJobIdParamResult {
  const { filter, fallbackJobId = null } = options;
  const [searchParams, setSearchParams] = useSearchParams();
  const [jobId, setJobIdState] = useState<string | null>(() =>
    readParam(searchParams),
  );

  // INV-reload-3 (P-0102): the fallback is consumed at most once per
  // mount. After the user explicitly clears the id (setJobId(null)) or
  // a fresh fit/tune writes a new value, a later workspaceStatus
  // refetch must not re-hydrate from the now-stale fallback.
  const fallbackConsumedRef = useRef(false);

  // P-0129: the URL value the caller's own pick replaced. `undefined` when
  // the URL decides.
  const urlParam = readParam(searchParams);
  const urlParamRef = useRef(urlParam);
  const selections = useRef(0);
  useLayoutEffect(() => {
    if (urlParamRef.current !== urlParam) selections.current += 1;
    urlParamRef.current = urlParam;
  }, [urlParam]);
  const replacedParamRef = useRef<string | null | undefined>(undefined);

  // Re-sync state when the URL param changes after mount (e.g. user
  // clicks a "view in Workspace" link while already on the page).
  // `filter` is read directly — storing it in a ref would complicate
  // the API without benefit, and callers already memoize it via
  // `useCallback` when needed.
  useEffect(() => {
    if (replacedParamRef.current !== undefined) {
      if (replacedParamRef.current === urlParam) return;
      replacedParamRef.current = undefined;
    }
    const candidate = urlParam;
    if (candidate !== null) {
      if (filter && !filter(candidate)) return;
      setJobIdState(candidate);
      return;
    }
    // URL is empty — try the fallback once. The fallback is async
    // (workspaceStatus arrives after mount), so we keep re-running
    // until either the URL takes over or the fallback fires.
    if (fallbackConsumedRef.current) return;
    if (!fallbackJobId) return;
    if (filter && !filter(fallbackJobId)) return;
    fallbackConsumedRef.current = true;
    setJobIdState(fallbackJobId);
  }, [urlParam, filter, fallbackJobId]);

  const selectLocal = useCallback((next: string | null) => {
    fallbackConsumedRef.current = true;
    setJobIdState(next);
    replacedParamRef.current = next === null ? undefined : urlParamRef.current;
  }, []);

  const presses = useRef(0);
  const selectedPress = useRef(0);
  const pressLaunch = useCallback(() => {
    const press = ++presses.current;
    const selection = selections.current;
    return (jobId: string) => {
      if (selection !== selections.current || press <= selectedPress.current) {
        return;
      }
      selectedPress.current = press;
      selectLocal(jobId);
    };
  }, [selectLocal]);

  const setJobId = useCallback(
    (next: string | null, opts?: { writeUrl?: boolean }) => {
      // Lock the fallback latch on any explicit user write so a later
      // workspaceStatus refetch cannot re-hydrate after the user
      // intentionally cleared or replaced the id.
      selections.current += 1;
      selectLocal(next);
      if (opts?.writeUrl) {
        replacedParamRef.current = undefined;
        setSearchParams(
          (prev) => {
            const sp = new URLSearchParams(prev);
            if (next === null) {
              sp.delete(PARAM_KEY);
            } else {
              sp.set(PARAM_KEY, next);
            }
            return sp;
          },
          { replace: false },
        );
      }
    },
    [selectLocal, setSearchParams],
  );

  return { jobId, setJobId, pressLaunch };
}
