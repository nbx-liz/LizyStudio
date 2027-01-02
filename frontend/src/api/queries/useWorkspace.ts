/**
 * Workspace-config family queries. ``useModelPanelData`` already
 * composes these, so inline duplicates in WorkspacePage get the same
 * cache entry.
 */

import {
  type Query,
  type QueryClient,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useEffect } from "react";
import {
  fetchBackends,
  fetchColumns,
  fetchConfig,
  fetchConfigSchema,
  fetchTuningSnapshot,
  fetchUiSchema,
  fetchWorkspaceStatus,
  type TuningSnapshot,
  type WorkspaceStatus,
} from "@/api/workspace";
import { queryKeys } from "../queryKeys";

const INFINITE_STALE_TIME = Number.POSITIVE_INFINITY;

export const workspaceCacheContents = new WeakMap<QueryClient, string>();

const freshLoadReads = new WeakSet<Query["state"]>();

/** Reuse these cache states while observers enable during the load handover. */
export function keepLoadReadsFresh(...states: (Query["state"] | undefined)[]) {
  const reads = states.filter((state) => state !== undefined);
  for (const state of reads) freshLoadReads.add(state);
  return () => {
    for (const state of reads) freshLoadReads.delete(state);
  };
}

const loadReadStaleTime = ({ state }: { state: Query["state"] }) =>
  freshLoadReads.has(state) ? INFINITE_STALE_TIME : 0;

export async function dropWorkspaceCaches(client: QueryClient): Promise<void> {
  workspaceCacheContents.delete(client);
  const queries = [
    queryKeys.config(),
    queryKeys.columns(),
    queryKeys.tuningSnapshot(),
    queryKeys.workspaceStatus(),
  ].map((queryKey) => ({ queryKey }));
  await Promise.all(queries.map((query) => client.cancelQueries(query)));
  for (const query of queries) client.removeQueries(query);
}

export function useConfig(options?: { enabled?: boolean; retry?: boolean }) {
  return useQuery({
    queryKey: queryKeys.config(),
    queryFn: fetchConfig,
    enabled: options?.enabled !== false,
    retry: options?.retry,
    staleTime: loadReadStaleTime,
  });
}

export function useConfigSchema() {
  return useQuery({
    queryKey: queryKeys.configSchema(),
    queryFn: fetchConfigSchema,
    staleTime: INFINITE_STALE_TIME,
  });
}

export function useUiSchema() {
  return useQuery({
    queryKey: queryKeys.uiSchema(),
    queryFn: fetchUiSchema,
    staleTime: INFINITE_STALE_TIME,
  });
}

export function useBackends() {
  return useQuery({
    queryKey: queryKeys.backends(),
    queryFn: fetchBackends,
    staleTime: INFINITE_STALE_TIME,
  });
}

export function useColumns(options?: { enabled?: boolean }) {
  return useQuery({
    queryKey: queryKeys.columns(),
    queryFn: ({ signal }) => fetchColumns(undefined, signal),
    enabled: options?.enabled !== false,
    staleTime: loadReadStaleTime,
  });
}

/**
 * P-0129: the order in which status requests were sent. The lock must not
 * trust an answer to a request sent before the event it waits for, and the
 * arrival time (`dataUpdatedAt`) cannot tell.
 */
let statusRequests = 0;
const requestOfAnswer = new WeakMap<WorkspaceStatus, number>();

/** Period of status requests while locked or waiting for a return's answer. */
export const STATUS_POLL_MS = 2000;
/** Unanswered requests kept open; a browser allows six per server. */
const MAX_OPEN_REQUESTS = 4;
/** Periods an unanswered request is kept, at first. */
const PATIENCE = 15;

/**
 * Ask for the status, and, while `insists()`, again beside it every
 * `STATUS_POLL_MS` until one request is answered. Waiting for a request that
 * hangs would keep the page locked.
 *
 * At the limit the last but one gives way, so the older two have the time a
 * slow answer needs. The second gives way after `PATIENCE` periods, and that
 * time doubles each time: requests that hang make room, and an answer counts
 * however slow it is.
 */
function askUntilAnswered(
  signal: AbortSignal,
  insists: () => boolean,
  {
    accepts,
    retryFailures = () => false,
    takeAnswer = (status) => status,
  }: {
    accepts?: (status: WorkspaceStatus) => boolean;
    retryFailures?: () => boolean;
    takeAnswer?: (status: WorkspaceStatus) => WorkspaceStatus;
  } = {},
): Promise<WorkspaceStatus> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(signal.reason);
      return;
    }
    const open: AbortController[] = [];
    const sentAs = new WeakMap<AbortController, number>();
    let sent = 0;
    let patience = PATIENCE;
    let settled = false;
    const finish = (settle: () => void) => {
      if (settled) return;
      settled = true;
      clearInterval(timer);
      signal.removeEventListener("abort", onAbort);
      settle();
      for (const request of open) request.abort();
    };
    const onAbort = () => finish(() => reject(signal.reason));
    const ask = () => {
      const controller = new AbortController();
      sent += 1;
      sentAs.set(controller, sent);
      open.push(controller);
      if (open.length > MAX_OPEN_REQUESTS) {
        const waited = sent - (sentAs.get(open[1]) ?? sent);
        const expired = waited >= patience;
        if (expired) patience *= 2;
        open.splice(expired ? 1 : 2, 1)[0].abort();
      }
      statusRequests += 1;
      const request = statusRequests;
      fetchWorkspaceStatus({ signal: controller.signal }).then(
        (status) => {
          const index = open.indexOf(controller);
          if (settled || index === -1) return;
          const answer = { ...status };
          requestOfAnswer.set(answer, request);
          if (accepts && !accepts(answer)) {
            open.splice(index, 1);
            return;
          }
          finish(() => resolve(takeAnswer(answer)));
        },
        (err) => {
          const index = open.indexOf(controller);
          if (index === -1) return; // given up above
          open.splice(index, 1);
          if (open.length === 0 && !retryFailures()) finish(() => reject(err));
        },
      );
    };
    const timer = setInterval(() => {
      if (insists()) ask();
    }, STATUS_POLL_MS);
    signal.addEventListener("abort", onAbort);
    ask();
  });
}

/** Keep asking through failures until an acceptable status answers. */
export function readWorkspaceStatus(
  signal: AbortSignal,
  accepts: (status: WorkspaceStatus) => boolean = () => true,
): Promise<WorkspaceStatus> {
  return askUntilAnswered(signal, () => true, {
    accepts,
    retryFailures: () => true,
  });
}

/** Number of the last status request sent. */
export function lastStatusRequest(): number {
  return statusRequests;
}

/** Number of the request that `answer` answered; 0 when unknown. */
export function statusRequestOf(answer: WorkspaceStatus): number {
  return requestOfAnswer.get(answer) ?? 0;
}

/**
 * Issue #363: WorkspacePage uses this on mount to discover whether
 * the server already holds data + config from a previous session, so
 * the UI can rehydrate instead of forcing the user to re-enter the
 * CSV path on every reload.
 *
 * P-0127: every mount sends a request of its own, whose answer the page can
 * tell from an older one by ``isSuccess && isFetchedAfterMount``. Reading
 * ``signal`` is what makes that hold: TanStack Query then cancels the
 * request when the page unmounts, so the next mount cannot share it or
 * receive its answer. This relies on the page being the only observer of
 * this query.
 *
 * P-0129: ``refetchInterval`` polls only while the page is locked. Coming back
 * to the window always asks again, unlike the app-wide default.
 */
export function useWorkspaceStatus(options?: {
  refetchInterval?: (query: Query<WorkspaceStatus>) => number | false;
  /** Whether to ask again beside an unanswered request. */
  insists?: () => boolean;
  /** A return waits for a request sent after this floor. */
  returnFloor?: { current: number | null };
  /** Called with each answer at once, before the page renders it. */
  onAnswer?: (status: WorkspaceStatus) => void;
}) {
  const client = useQueryClient();
  const queryKey = queryKeys.workspaceStatus();
  const returnFloor = options?.returnFloor;
  const waitingForReturn = () => returnFloor?.current != null;
  return useQuery({
    queryKey,
    queryFn: ({ signal }) =>
      askUntilAnswered(
        signal,
        () => waitingForReturn() || options?.insists?.() === true,
        {
          accepts: (answer) =>
            statusRequestOf(answer) > (returnFloor?.current ?? 0),
          retryFailures: waitingForReturn,
          takeAnswer: (answer) => {
            if (returnFloor) returnFloor.current = null;
            const cached = client.getQueryData<WorkspaceStatus>(queryKey);
            if (cached && statusRequestOf(cached) > statusRequestOf(answer)) {
              return cached;
            }
            options?.onAnswer?.(answer);
            return answer;
          },
        },
      ),
    // The local server can answer while the browser reports offline.
    networkMode: "always",
    // Every answer keeps its own object, which carries its request number.
    structuralSharing: false,
    refetchInterval: options?.refetchInterval,
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
    retry: false,
  });
}

/** The snapshot, and the task of the config it was read for. */
type CachedTuningSnapshot = TuningSnapshot & { task: unknown };

export const cachedTask = (client: QueryClient) =>
  client.getQueryData<Record<string, unknown>>(queryKeys.config())?.task;

/**
 * P-0109 PR-6c: Tune-tab snapshot subscription.
 *
 * Exposes the backend's intent / effective / defaults triple in one
 * payload so the Tune tab can:
 *
 *   1. Read ``tuning_defaults.evaluation_metrics`` as the canonical
 *      fallback for the Optimization / Additional Metrics widgets —
 *      replaces the frontend-only ``TASK_DEFAULT_METRICS`` constant
 *      that was deferred from PR-5.
 *   2. Render the per-row "modified" badge on SearchSpaceRow from
 *      ``tuning_effective.user_set_paths`` — entries the user
 *      explicitly touched (catalog defaults stay un-badged).
 *
 * Disabled until a task is set: a fresh workspace returns empty
 * defaults, and forcing the query to run before the user picks a task
 * pollutes the cache with a transient empty result that ``setQueryData``
 * would need to clobber. Pass ``enabled: !!task`` from the caller.
 */
export function useTuningSnapshot(options?: {
  enabled?: boolean;
  /** The task of the config the caller shows. */
  configTask?: unknown;
}) {
  const configTask = options?.configTask;
  const client = useQueryClient();
  const query = useQuery({
    queryKey: queryKeys.tuningSnapshot(),
    queryFn: async ({ signal }): Promise<CachedTuningSnapshot> => {
      const task = cachedTask(client);
      const snapshot = await fetchTuningSnapshot({ signal });
      // Of a task that changed meanwhile it is not known which one was read.
      const known = task === cachedTask(client);
      return { ...snapshot, task: known ? task : undefined };
    },
    enabled: options?.enabled !== false,
  });
  // P-0131: whatever tells the page of another task, a snapshot that was not
  // read for it is read again.
  const { data } = query;
  useEffect(() => {
    if (configTask !== cachedTask(client)) return; // not rendered yet
    if (data && data.task !== configTask) {
      void client.resetQueries({ queryKey: queryKeys.tuningSnapshot() });
    }
  }, [client, data, configTask]);
  return query;
}

/**
 * P-0131: `config` came after one of the task `taskBefore`, so read the
 * snapshot again; a read on its way ends. The defaults depend on the task only
 * and stay for the same one, with the new config's own space keys as the marked
 * ones, even if the new read fails. For another task nothing of it stays: a
 * read during the write may have told of either task.
 */
export function renewTuningSnapshot(
  client: QueryClient,
  config: Record<string, unknown>,
  taskBefore: unknown,
) {
  const queryKey = queryKeys.tuningSnapshot();
  void client.cancelQueries({ queryKey });
  const before = client.getQueryData<CachedTuningSnapshot>(queryKey);
  const same = before?.task === config.task && taskBefore === config.task;
  if (!before || !same) {
    void client.resetQueries({ queryKey });
    return;
  }
  const { optuna } = (config.tuning ?? {}) as {
    optuna?: { space?: Record<string, unknown> };
  };
  client.setQueryData<CachedTuningSnapshot>(queryKey, {
    ...before,
    tuning_effective: {
      ...before.tuning_effective,
      user_set_paths: Object.keys(optuna?.space ?? {}).map(
        (key) => `space.${key}`,
      ),
    },
  });
  void client.invalidateQueries({ queryKey });
}
