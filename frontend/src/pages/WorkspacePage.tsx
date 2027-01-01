import { useQueryClient } from "@tanstack/react-query";
import { BarChart3, Database, SlidersHorizontal } from "lucide-react";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { toast } from "sonner";
import {
  getErrorMessage,
  getValidationErrors,
  isWorkspaceReplaced,
  summarizeValidationErrors,
} from "@/api/errors";
import { statusRequestOf, useConfig, useUiSchema } from "@/api/queries";
import {
  cachedTask,
  keepLoadReadsFresh,
  lastStatusRequest,
  readWorkspaceStatus,
  renewTuningSnapshot,
  workspaceCacheContents,
} from "@/api/queries/useWorkspace";
import { queryKeys } from "@/api/queryKeys";
import {
  fetchColumns,
  fetchConfig,
  fetchTuningSnapshot,
  runFit,
  runTune,
  updateConfig,
  uploadConfig,
  type WorkspaceStatus,
} from "@/api/workspace";
import {
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
} from "@/components/ui/resizable";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  DataPanel,
  type DataPanelHandle,
} from "@/components/workspace/DataPanel";
import { ModelPanel } from "@/components/workspace/ModelPanel";
import { ResultsPanel } from "@/components/workspace/ResultsPanel";
import { answeredConfig, commitWriteAnswer } from "@/hooks/configWriteAnswer";
import { surfaceWriteFailure } from "@/hooks/surfaceWriteFailure";
import { useBackgroundNotification } from "@/hooks/useBackgroundNotification";
import { useBeforeUnloadDirty } from "@/hooks/useBeforeUnloadDirty";
import {
  REPLACING_REASONS,
  useConfigReplacement,
} from "@/hooks/useConfigReplacement";
import { useConfigWriteFunnel } from "@/hooks/useConfigWriteFunnel";
import { ConfigWriteFunnelProvider } from "@/hooks/useConfigWriteFunnelContext";
import {
  isWritePending,
  whenWritesSettle,
} from "@/hooks/useConfigWritePending";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { type UseJobIdParamResult, useJobIdParam } from "@/hooks/useJobIdParam";
import { useKeyboardShortcuts } from "@/hooks/useKeyboardShortcuts";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import { useOpenWorkspace } from "@/hooks/useOpenWorkspace";
import { useShownContents } from "@/hooks/useShownContents";
import { useTuneRefusal } from "@/hooks/useTuneRefusal";
import { useWorkspaceLock } from "@/hooks/useWorkspaceLock";
import { WorkspaceLockProvider } from "@/hooks/workspaceLockContext";
import {
  isRefitRunning,
  subscribeRefit,
  trackWorkspaceWork,
} from "@/lib/workspace-work";

// Issue #178: swap the Workspace to a bottom-tab layout when the
// viewport is narrower than Tailwind's `md` breakpoint. The three
// ResizablePanels collapse to unusable widths at 375 px; a one-panel-
// at-a-time tab view is the only layout that remains usable on a
// phone-sized viewport without redesigning each panel individually.
const MOBILE_QUERY = "(max-width: 767px)";

type MobileTab = "data" | "model" | "results";

const dataPathOf = (config: Record<string, unknown> | undefined) =>
  ((config?.data as Record<string, unknown> | undefined)?.path as
    | string
    | undefined) ?? null;

export function WorkspacePage() {
  const refitRunning = useSyncExternalStore(subscribeRefit, isRefitRunning);
  if (refitRunning) {
    return (
      <div
        role="status"
        className="flex h-full items-center justify-center p-4 text-sm text-muted-foreground"
      >
        Loading the job into the Workspace...
      </div>
    );
  }
  return <WorkspaceOpening />;
}

function WorkspaceOpening() {
  const { opened, reopen } = useOpenWorkspace();
  const firstStatus = useRef<WorkspaceStatus | null>(null);
  if (opened) firstStatus.current ??= opened.status;
  const selection = useJobIdParam({
    fallbackJobId: firstStatus.current?.current_job_id,
  });
  const key = opened?.key;
  const reopenWorkspace = useCallback(() => {
    if (key !== undefined) reopen(key);
  }, [key, reopen]);

  if (!opened) {
    return (
      <div
        role="status"
        className="flex h-full items-center justify-center p-4 text-sm text-muted-foreground"
      >
        Loading the Workspace...
      </div>
    );
  }

  return (
    <Workspace
      key={statusRequestOf(opened.status)}
      openingStatus={opened.status}
      selection={selection}
      reopen={reopenWorkspace}
    />
  );
}

function Workspace({
  openingStatus,
  selection,
  reopen,
}: {
  openingStatus: WorkspaceStatus;
  selection: UseJobIdParamResult;
  reopen: () => void;
}) {
  const queryClient = useQueryClient();
  const [hasData, setHasData] = useState(false);
  const [task, setTask] = useState<string | null>(null);
  const [modelTab, setModelTab] = useState<"fit" | "tune">("fit");
  const [appliedConfigs, setAppliedConfigs] = useState(0);
  const [mobileTab, setMobileTab] = useState<MobileTab>("data");

  const isMobile = useMediaQuery(MOBILE_QUERY);

  const {
    jobId: currentJobId,
    setJobId: setCurrentJobId,
    selectionCount,
  } = selection;
  const { shown, isMounted, ownsCache, adopt, send } = useShownContents(
    openingStatus.contents_id,
    reopen,
  );
  const [loadingData, setLoadingData] = useState(false);
  const loadInProgress = useRef(false);
  const loadStatusFloor = useRef(0);
  const comparedStatus = useRef(statusRequestOf(openingStatus));
  const checkingLoad = useRef<AbortController | null>(null);
  const releaseLoadReads = useRef<(() => void) | null>(null);
  useLayoutEffect(
    () => () => {
      checkingLoad.current?.abort();
      releaseLoadReads.current?.();
    },
    [],
  );

  const observeStatus = useCallback(
    (status: WorkspaceStatus) => {
      const request = statusRequestOf(status);
      if (
        !isMounted() ||
        loadInProgress.current ||
        request <= Math.max(loadStatusFloor.current, comparedStatus.current)
      ) {
        return;
      }
      comparedStatus.current = request;
      checkingLoad.current?.abort();
      if (status.contents_id !== shown.current) reopen();
    },
    [isMounted, reopen, shown],
  );

  const prepareUnlockRef = useRef<
    (status: WorkspaceStatus) => Promise<(() => void) | undefined>
  >(async () => () => {});
  const lock = useWorkspaceLock(
    useCallback((status) => prepareUnlockRef.current(status), []),
    observeStatus,
    loadStatusFloor.current,
  );
  const workspaceStatus = lock.status ?? openingStatus;
  const running = lock.training;

  useDocumentTitle(running ? "Running..." : null);
  const notify = useBackgroundNotification();

  const { data: uiSchema } = useUiSchema();
  const { data: config } = useConfig({
    enabled: hasData || workspaceStatus.has_data,
    retry: false,
  });
  const {
    entries: tuneRefusal,
    refuse,
    clear: clearTuneRefusal,
  } = useTuneRefusal(config, lock.state.configLocked);

  // P-0092 Q-1 Phase 2: instantiate the write funnel for the entire
  // Workspace tree. ConfigForm's auto-reset effects route through
  // `enqueueWrite` to keep their PUTs ordered behind whichever cv /
  // target / task change triggered them. Cache writes ride the same
  // funnel so the next render of any consumer reads a consistent
  // snapshot. `getCachedConfig` is a getter (not a value) so the
  // funnel always reads the freshest cache entry at flush time, not
  // a stale closure capture from when the hook was registered.
  //
  // P-0092 Q-1 Phase 4: `updateConfig` returns ConfigUpdateResponse
  // (`{config, validation_errors}`) — we must extract `.config` before
  // writing to the cache. Otherwise the next funnel writer reads back
  // the wrapper and PUTs `{config: {...}, validation_errors: [...]}`
  // as the body, which the backend rejects. This was a
  // latent bug from Phase 2 (only useTargetSelection's `replace`
  // ops fired through the funnel pre-Phase-4 and they happened to
  // immediately overwrite the cache via setQueryData on the test
  // path). Phase 4 routes user edits + undo/redo through the funnel,
  // so the wrapper-shaped cache entry now leaks into the next PUT.
  // P-0129: the data path in the server's config, as far as this page knows:
  // read or written here.
  const serverPathRef = useRef<string | null>(null);
  // P-0131: take over a whole config the server holds, without sending
  // anything back: the panels, the page's task and the next launch mean it.
  const [configNumber, setConfigNumber] = useState(0);
  const showConfig = useCallback(
    (config: Record<string, unknown>, source: "answer" | "cached") => {
      if (!ownsCache()) return false;
      if (source === "answer") {
        // An older answer still on its way must not replace this one. The
        // cancel comes first: it puts back the state from before the read.
        void queryClient.cancelQueries({ queryKey: queryKeys.config() });
        const taskBefore = cachedTask(queryClient);
        queryClient.setQueryData(queryKeys.config(), config);
        renewTuningSnapshot(queryClient, config, taskBefore);
      }
      if (!isMounted()) return true;
      clearTuneRefusal();
      setConfigNumber((number) => number + 1);
      serverPathRef.current = dataPathOf(config);
      const panel = dataPanelRef.current;
      if (panel) panel.alignWithServer(config, { keepTypedPath: true });
      // On mobile the Data Panel is not mounted beside the other panels.
      else setTask((config.task as string | undefined) ?? null);
      return true;
    },
    [clearTuneRefusal, isMounted, ownsCache, queryClient],
  );
  // Register the pending queue before the funnel's unmount cleanups run.
  useLayoutEffect(
    () => () => {
      trackWorkspaceWork(whenWritesSettle(writeFunnelRef.current));
    },
    [],
  );
  const queueConfig = useRef(config);
  if (ownsCache()) queueConfig.current = config;
  const writeFunnel = useConfigWriteFunnel({
    getCachedConfig: () =>
      ownsCache()
        ? queryClient.getQueryData<Record<string, unknown>>(queryKeys.config())
        : queueConfig.current,
    putConfig: (body) => send((id) => updateConfig(body, { shown: id })),
    // P-0110: the funnel only calls this on a 2xx, and a 2xx means the
    // backend saved the body. A rejection is a 422 the funnel reports as
    // `ok: false`, and its consumers re-fetch. P-0124: the answer's
    // `config` is the stored view; this is the only cache writer of the
    // funnel path, and a malformed answer leaves the cache untouched.
    onWriteCommitted: (saved, reason) => {
      const answered = answeredConfig(saved);
      if (answered !== null) queueConfig.current = answered;
      if (!ownsCache()) return;
      if (answered !== null && REPLACING_REASONS.has(reason)) {
        showConfig(answered, "answer");
        return;
      }
      const taskBefore = cachedTask(queryClient);
      commitWriteAnswer(queryClient, saved);
      if (answered !== null && answered.task !== taskBefore) {
        renewTuningSnapshot(queryClient, answered, taskBefore);
      }
      serverPathRef.current = dataPathOf(saved?.config);
    },
    isLocked: lock.refusesWrites,
    lockNumber: lock.lockNumber,
    onLocked: lock.state.onRefused,
  });
  const writeFunnelRef = useRef(writeFunnel);
  writeFunnelRef.current = writeFunnel;

  // P-0102 v3-24b: warn the user before reload / tab-close while a
  // config write is still in flight. The funnel batches per-microtask
  // bursts then drains; during the queue + PUT window an unintended
  // reload would lose the queued edit. ``isFlushing`` covers both
  // ``pending.length > 0`` and the in-flight PUT, so it is the
  // canonical "dirty" signal for INV-reload-4. Clean form (queue
  // drained, no in-flight PUT) → no dialog, matching browser
  // best-practice of not warning on read-only navigation.
  useBeforeUnloadDirty(writeFunnel.isFlushing);

  // P-0129: a manual load also counts, so a later unlock does not put the
  // snapshot of an older status over it.
  const hydrationRef = useRef<Promise<void> | null>(null);
  const handleDataChanged = useCallback(() => {
    if (!isMounted() || !ownsCache()) return;
    clearTuneRefusal();
    setHasData(true);
    if (hydrationRef.current === null) {
      hydrationRef.current = Promise.resolve();
      serverPathRef.current = dataPathOf(
        queryClient.getQueryData(queryKeys.config()),
      );
    }
    queryClient.invalidateQueries({ queryKey: queryKeys.config() });
  }, [clearTuneRefusal, isMounted, ownsCache, queryClient]);

  // Issue #363: rehydrate the Data Panel exactly once after a reload
  // when the server reports a persisted snapshot. Subsequent runs are
  // gated by ``hydrationRef`` so this never re-fires (e.g. on cache
  // refetch or when the user later loads a different CSV manually).
  const hydrate = useCallback(
    (status: WorkspaceStatus, config: Record<string, unknown>) => {
      if (hydrationRef.current) return hydrationRef.current;
      const panel = dataPanelRef.current;
      if (!status.has_data || !status.data_ref || !panel) {
        return Promise.resolve();
      }
      const data = config.data as Record<string, unknown> | undefined;
      const path = status.data_ref.path;
      const shape = status.data_ref.shape;
      const hydration = panel
        .hydrateFromServer(
          {
            path,
            shape: [shape[0] ?? 0, shape[1] ?? 0],
            target: (data?.target as string | undefined) ?? null,
            task:
              (config.task as
                | "binary"
                | "multiclass"
                | "regression"
                | undefined) ?? null,
          },
          {
            filename: status.data_ref.filename,
            shape,
            asOf: statusRequestOf(status),
          },
        )
        // The columns, the split and the blocks of the config too, so a
        // later sync cannot replace them with defaults (P-0129).
        .then((outcome) => {
          if (outcome === "failed") {
            throw new Error("the data could not be read");
          }
          if (outcome === "replaced" || !isMounted() || !ownsCache()) return;
          serverPathRef.current = dataPathOf(config);
          // The config may have been replaced since (P-0131).
          panel.alignWithServer(
            queryClient.getQueryData<Record<string, unknown>>(
              queryKeys.config(),
            ) ?? config,
          );
        })
        .catch((err) => {
          // Guard: if hydration fails (e.g. CSV moved on disk), reset
          // the latch so a subsequent successful refetch can retry.
          if (hydrationRef.current === hydration) hydrationRef.current = null;
          throw err;
        });
      hydrationRef.current = hydration;
      return hydration;
    },
    [isMounted, ownsCache, queryClient],
  );
  useEffect(() => {
    if (
      !config ||
      loadInProgress.current ||
      workspaceStatus.contents_id !== shown.current ||
      statusRequestOf(workspaceStatus) <= loadStatusFloor.current
    ) {
      return;
    }
    hydrate(workspaceStatus, config).catch((err) =>
      console.warn("Workspace rehydration failed:", err),
    );
  }, [workspaceStatus, config, hydrate, shown]);

  // P-0129: whatever path the config has when a lock begins, an import of this
  // page included, is not news at the end of it.
  const { configLocked } = lock.state;
  useEffect(() => {
    if (!configLocked) return;
    serverPathRef.current =
      dataPathOf(queryClient.getQueryData(queryKeys.config())) ??
      serverPathRef.current;
  }, [configLocked, queryClient]);

  // P-0129: before the controls come back, take over the server's config.
  // Another tab, or the launch itself, may have changed it.
  prepareUnlockRef.current = async (status) => {
    // An answer to a write from before the lock must not land after this.
    await whenWritesSettle(writeFunnel);
    const stillCurrent = () =>
      isMounted() &&
      ownsCache() &&
      !loadInProgress.current &&
      statusRequestOf(status) > loadStatusFloor.current &&
      status.contents_id === shown.current;
    if (!stillCurrent()) return;
    if (!status.has_data) {
      if (dataPanelRef.current?.clearData(statusRequestOf(status)) === false) {
        throw new Error("the status is older than the data");
      }
      const hadData = hydrationRef.current !== null || serverPathRef.current;
      hydrationRef.current = null;
      serverPathRef.current = null;
      setHasData(false);
      if (hadData) queryClient.removeQueries({ queryKey: queryKeys.config() });
      return () => {};
    }
    const readConfig = async () => {
      await queryClient.cancelQueries({ queryKey: queryKeys.config() });
      if (!stillCurrent()) throw new Error("the status is older than the data");
      return queryClient.fetchQuery({
        queryKey: queryKeys.config(),
        queryFn: ({ signal }) => fetchConfig({ signal }),
        staleTime: 0,
      });
    };
    let fresh = await readConfig();
    for (;;) {
      if (!stillCurrent()) throw new Error("the status is older than the data");
      await hydrate(status, fresh);
      // Reading the data takes time, and another tab may have saved since.
      const now = await readConfig();
      if (JSON.stringify(now) === JSON.stringify(fresh)) break;
      fresh = now;
    }
    const config = fresh;
    return () => {
      if (!stillCurrent()) return;
      serverPathRef.current = dataPathOf(config);
      dataPanelRef.current?.alignWithServer(config);
    };
  };

  const handleTaskChanged = useCallback((t: string | null) => {
    setTask(t);
  }, []);

  // P-0086 (Issue #251): ref that exposes the DataPanel's merged config
  // at click time so Fit/Tune never reads a stale ws.config that lost
  // the race against an in-flight PUT /config. If the ref isn't
  // attached yet (extremely early in mount) we fall back to the legacy
  // body-less POST, which is backward-compatible with the server.
  const dataPanelRef = useRef<DataPanelHandle | null>(null);

  const { isLocked, launch, receiveStatus, recheck } = lock;
  useEffect(() => {
    window.addEventListener("focus", recheck);
    return () => window.removeEventListener("focus", recheck);
  }, [recheck]);

  const { replacing, replaceConfig } = useConfigReplacement(writeFunnelRef);
  const [loadedDataNumber, setLoadedDataNumber] = useState(0);
  const loadedId = useRef<string | null>(null);

  const takeLoadedConfig = useCallback(
    async (id: string) => {
      if (!isMounted() || !ownsCache()) return false;
      const stored = await fetchConfig();
      if (!isMounted() || !ownsCache()) return false;
      const columns = { queryKey: queryKeys.columns() };
      const tuning = { queryKey: queryKeys.tuningSnapshot() };
      // An answer left by another opening of the old contents must not
      // land between installing these caches and rendering the new data.
      workspaceCacheContents.delete(queryClient);
      const canFinish = () =>
        isMounted() && !workspaceCacheContents.has(queryClient);
      await Promise.all([
        queryClient.cancelQueries({ queryKey: queryKeys.config() }),
        queryClient.cancelQueries(columns),
        queryClient.cancelQueries(tuning),
      ]);
      if (!canFinish()) return false;
      queryClient.setQueryData(queryKeys.config(), stored);
      const configRead = queryClient.getQueryState(queryKeys.config());
      await Promise.allSettled([
        queryClient.resetQueries(columns),
        queryClient.resetQueries(tuning),
      ]);
      if (!canFinish()) return false;
      await Promise.allSettled([
        queryClient.getQueryData(columns.queryKey) ??
          queryClient.fetchQuery({
            ...columns,
            queryFn: ({ signal }) => fetchColumns(undefined, signal),
          }),
        queryClient.getQueryData(tuning.queryKey) ??
          queryClient.fetchQuery({
            ...tuning,
            queryFn: async ({ signal }) => ({
              ...(await fetchTuningSnapshot({ signal })),
              task: stored.task,
            }),
          }),
      ]);
      if (!canFinish()) return false;
      releaseLoadReads.current = keepLoadReadsFresh(
        configRead,
        queryClient.getQueryState(columns.queryKey),
      );
      clearTuneRefusal();
      setHasData(true);
      hydrationRef.current = Promise.resolve();
      serverPathRef.current = dataPathOf(stored);
      setLoadedDataNumber((number) => number + 1);
      setConfigNumber((number) => number + 1);
      loadedId.current = id;
      return true;
    },
    [clearTuneRefusal, isMounted, ownsCache, queryClient],
  );

  const loadData = useCallback(
    async (load: () => Promise<void>) => {
      if (loadInProgress.current) return;
      loadInProgress.current = true;
      checkingLoad.current?.abort();
      setLoadingData(true);
      await whenWritesSettle(writeFunnelRef.current);
      if (!isMounted() || !ownsCache()) return;
      await replaceConfig(load, () => {
        // The query observers have enabled with the loaded cache states.
        releaseLoadReads.current?.();
        releaseLoadReads.current = null;
        if (loadedId.current !== null) adopt(loadedId.current);
        loadedId.current = null;
        loadStatusFloor.current = lastStatusRequest();
        loadInProgress.current = false;
        setLoadingData(false);
        const controller = new AbortController();
        checkingLoad.current = controller;
        void readWorkspaceStatus(controller.signal)
          .then((answer) => {
            if (controller.signal.aborted) return;
            receiveStatus(answer);
            const cached = queryClient.getQueryData<WorkspaceStatus>(
              queryKeys.workspaceStatus(),
            );
            if (!cached || statusRequestOf(cached) < statusRequestOf(answer)) {
              queryClient.setQueryData(queryKeys.workspaceStatus(), answer);
            }
          })
          .catch((err) => {
            if (!controller.signal.aborted) {
              console.warn("Workspace status after loading:", err);
            }
          });
      });
    },
    [adopt, isMounted, ownsCache, queryClient, receiveStatus, replaceConfig],
  );

  const importConfig = useCallback(
    (file: File) => send((id) => uploadConfig(file, id)),
    [send],
  );
  const lockState = useMemo(
    () => ({
      ...lock.state,
      launch: <T,>(send: () => Promise<T>) =>
        launch(() => whenWritesSettle(writeFunnelRef.current), send),
      replacing: replacing || loadingData,
      replaceConfig,
      loadingData,
      loadData,
      takeLoadedConfig,
      loadedDataNumber,
      importConfig,
      isMounted,
      showConfig,
      configNumber,
    }),
    [
      lock.state,
      launch,
      replacing,
      replaceConfig,
      loadingData,
      loadData,
      takeLoadedConfig,
      loadedDataNumber,
      importConfig,
      isMounted,
      showConfig,
      configNumber,
    ],
  );
  const startJob = useCallback(
    async (label: "Fit" | "Tune", run: typeof runFit) => {
      if (loadInProgress.current || isLocked()) return;
      clearTuneRefusal();
      const selectionAtPress = selectionCount();
      let sent: Record<string, unknown> | undefined;
      let warning: string | undefined;
      try {
        const { job_id } = await launch(
          async () => {
            await whenWritesSettle(writeFunnelRef.current);
            try {
              return await dataPanelRef.current?.getSubmitConfig();
            } catch (err) {
              warning = getErrorMessage(err);
              return undefined;
            }
          },
          async (config) => {
            sent = config;
            const warn = () => {
              if (warning !== undefined && isMounted()) {
                toast.warning(
                  `Using last saved config for this run — live config unavailable (${warning})`,
                );
              }
            };
            try {
              const answer = await send((id) => run(config, id));
              warn();
              return answer;
            } catch (err) {
              if (!isWorkspaceReplaced(err)) warn();
              throw err;
            }
          },
        );
        if (selectionAtPress === selectionCount()) setCurrentJobId(job_id);
      } catch (err) {
        if (isWorkspaceReplaced(err) || !isMounted()) return;
        const validationErrors = getValidationErrors(err);
        if (label === "Tune" && validationErrors !== null && sent) {
          refuse(validationErrors, sent);
        }
        toast.error(
          `${label} failed: ${
            validationErrors !== null
              ? summarizeValidationErrors(validationErrors)
              : getErrorMessage(err)
          }`,
        );
      }
    },
    [
      clearTuneRefusal,
      isLocked,
      isMounted,
      launch,
      refuse,
      selectionCount,
      send,
      setCurrentJobId,
    ],
  );
  const handleFit = useCallback(() => startJob("Fit", runFit), [startJob]);
  const handleTune = useCallback(() => startJob("Tune", runTune), [startJob]);

  // P-0092 Q-1 Phase 6 (cleanup): the last writer to migrate. Apply-to-Fit
  // copies the best Tune params into the Fit config in one atomic write.
  // Routing through the funnel here means it serialises behind any in-flight
  // cv-change / config-form-edit / target-select / auto-reset PUT instead
  // of cross-stomping them. The funnel's onWriteCommitted owns the cache
  // write, so the explicit invalidateQueries that the legacy path needed
  // is no longer required — the saved snapshot is reflected in the cache
  // synchronously after the PUT lands. We still call it on failure so the
  // UI re-syncs to whatever the backend kept.
  const handleApplyToFit = useCallback(
    async (fullConfig: Record<string, unknown>) => {
      if (loadInProgress.current || isWritePending(writeFunnel)) return;
      const result = await replaceConfig(async () => {
        const answer = await writeFunnel.enqueueWrite({
          kind: "replace",
          config: fullConfig,
          reason: "apply-to-fit",
        });
        if (answer.ok) {
          setModelTab("fit");
          setAppliedConfigs((count) => count + 1);
        }
        return answer;
      });
      if (!result.ok) {
        if (result.error === "aborted") return;
        // BLUEPRINT §6.3: a 409 WORKSPACE_LOCKED is the quiet info toast
        // every other config writer shows.
        if (result.error === "locked") {
          surfaceWriteFailure(result);
          queryClient.invalidateQueries({ queryKey: queryKeys.config() });
          return;
        }
        // P-0110: a validation rejection is a 422 Problem Details error.
        const validationErrors = getValidationErrors(result.details);
        toast.error(
          validationErrors !== null
            ? `Failed to apply tune config: ${summarizeValidationErrors(validationErrors)}`
            : "Failed to apply tune config",
        );
        queryClient.invalidateQueries({ queryKey: queryKeys.config() });
        return;
      }
      toast.success("Best params applied to Fit tab. Click Fit to run.");
    },
    [queryClient, writeFunnel, replaceConfig],
  );

  // HIGH-3: stable handler references so ResultsPanel's effect does not
  // tear down and re-subscribe its WebSocket every WorkspacePage render.
  // P-0129: the shown job need not be the one that holds the lock, so its
  // end only asks the server again.
  const handleJobDone = useCallback(() => {
    recheck();
    notify("LizyStudio", "Job completed");
  }, [notify, recheck]);

  const handleJobStarted = useCallback(
    (childJobId: string) => {
      // H-0062: Re-tune / Resume created a new child job — switch
      // the workspace selection so the user sees its progress.
      setCurrentJobId(childJobId);
      // Issue #178: on mobile, the Results panel is on a separate tab —
      // move focus to it when a child job starts so the user sees the
      // progress view immediately instead of staying on Data/Model.
      setMobileTab("results");
    },
    [setCurrentJobId],
  );

  const shortcuts = useMemo(
    () => [
      { key: "Enter", ctrl: true, action: () => handleFit() },
      { key: "Enter", ctrl: true, shift: true, action: () => handleTune() },
    ],
    [handleFit, handleTune],
  );
  useKeyboardShortcuts(shortcuts);

  if (isMobile) {
    return (
      <ConfigWriteFunnelProvider funnel={writeFunnel}>
        <WorkspaceLockProvider lock={lockState}>
          <Tabs
            value={mobileTab}
            onValueChange={(v) => setMobileTab(v as MobileTab)}
            className="flex h-full flex-col gap-0"
          >
            <TabsContent
              value="data"
              className="flex-1 overflow-auto focus-visible:outline-none"
            >
              <DataPanel
                ref={dataPanelRef}
                onDataChanged={handleDataChanged}
                onTaskChanged={handleTaskChanged}
                uiSchema={uiSchema}
                running={running}
              />
            </TabsContent>
            <TabsContent
              value="model"
              className="flex-1 overflow-auto focus-visible:outline-none"
            >
              <ModelPanel
                hasData={hasData}
                task={task}
                onFit={handleFit}
                onTune={handleTune}
                running={running}
                activeTab={modelTab}
                onActiveTabChange={setModelTab}
                appliedConfigs={appliedConfigs}
                tuneRefusal={tuneRefusal}
              />
            </TabsContent>
            <TabsContent
              value="results"
              className="flex-1 overflow-auto focus-visible:outline-none"
            >
              <ResultsPanel
                jobId={currentJobId}
                hasData={hasData}
                hasConfig={hasData && config != null}
                currentConfig={config ?? undefined}
                onApplyToFit={handleApplyToFit}
                onJobDone={handleJobDone}
                onJobStarted={handleJobStarted}
                onSelectJob={setCurrentJobId}
              />
            </TabsContent>
            <TabsList
              aria-label="Workspace sections"
              className="h-14 w-full shrink-0 justify-around rounded-none border-t border-border bg-background p-0"
            >
              <TabsTrigger
                value="data"
                className="flex h-full flex-1 flex-col gap-0.5 rounded-none text-xs"
              >
                <Database className="size-4" />
                Data
              </TabsTrigger>
              <TabsTrigger
                value="model"
                className="flex h-full flex-1 flex-col gap-0.5 rounded-none text-xs"
              >
                <SlidersHorizontal className="size-4" />
                Model
              </TabsTrigger>
              <TabsTrigger
                value="results"
                className="relative flex h-full flex-1 flex-col gap-0.5 rounded-none text-xs"
              >
                <BarChart3 className="size-4" />
                Results
                {running && mobileTab !== "results" && (
                  <span
                    aria-hidden="true"
                    className="absolute top-1 right-3 size-2 animate-pulse rounded-full bg-primary"
                  />
                )}
              </TabsTrigger>
            </TabsList>
          </Tabs>
        </WorkspaceLockProvider>
      </ConfigWriteFunnelProvider>
    );
  }

  return (
    <ConfigWriteFunnelProvider funnel={writeFunnel}>
      <WorkspaceLockProvider lock={lockState}>
        <ResizablePanelGroup
          orientation="horizontal"
          className="h-full"
          id="workspace-panels"
        >
          {/*
           * Issue #167: on narrow viewports the inline-styled scroll
           * wrappers inside react-resizable-panels lack keyboard access
           * (axe `scrollable-region-focusable`). The panel children are
           * wrapped in <section tabIndex={0}> so each resizable region is
           * reachable via Tab and scrollable via arrow keys. The inner
           * components already render their own h-full wrappers; the
           * section keeps h-full + flex so layout is unchanged.
           */}
          <ResizablePanel defaultSize="30%" minSize="20%" maxSize="45%">
            <section
              aria-label="Data region"
              tabIndex={0}
              className="flex h-full flex-col focus-visible:outline-none"
            >
              <DataPanel
                ref={dataPanelRef}
                onDataChanged={handleDataChanged}
                onTaskChanged={handleTaskChanged}
                uiSchema={uiSchema}
                running={running}
              />
            </section>
          </ResizablePanel>
          <ResizableHandle withHandle />
          <ResizablePanel defaultSize="35%" minSize="20%">
            <section
              aria-label="Model region"
              tabIndex={0}
              className="flex h-full flex-col focus-visible:outline-none"
            >
              <ModelPanel
                hasData={hasData}
                task={task}
                onFit={handleFit}
                onTune={handleTune}
                running={running}
                activeTab={modelTab}
                onActiveTabChange={setModelTab}
                appliedConfigs={appliedConfigs}
                tuneRefusal={tuneRefusal}
              />
            </section>
          </ResizablePanel>
          <ResizableHandle withHandle />
          <ResizablePanel defaultSize="35%" minSize="20%">
            <section
              aria-label="Results region"
              tabIndex={0}
              className="flex h-full flex-col focus-visible:outline-none"
            >
              <ResultsPanel
                jobId={currentJobId}
                hasData={hasData}
                hasConfig={hasData && config != null}
                currentConfig={config ?? undefined}
                onApplyToFit={handleApplyToFit}
                onJobDone={handleJobDone}
                onJobStarted={handleJobStarted}
                onSelectJob={setCurrentJobId}
              />
            </section>
          </ResizablePanel>
        </ResizablePanelGroup>
      </WorkspaceLockProvider>
    </ConfigWriteFunnelProvider>
  );
}
