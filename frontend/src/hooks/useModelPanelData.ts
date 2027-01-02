/**
 * Data + handlers for ModelPanel.
 *
 * ModelPanel is the workspace panel that hosts the Fit/Tune config
 * editor. Before B-3 it was a 484-line God component that owned 5
 * useQuery calls, debounced validation, undo/redo, import/export, and
 * preset save/load all inline. This hook lifts the data + side effects
 * out so the component can be split into a header / body / actions
 * trio without prop drilling.
 */

import { useQueryClient } from "@tanstack/react-query";
import equal from "fast-deep-equal";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import {
  getErrorMessage,
  getValidationErrors,
  isWorkspaceLocked,
  isWorkspaceReplaced,
  summarizeValidationErrors,
} from "@/api/errors";
import {
  useBackends,
  useColumns,
  useConfig,
  useConfigSchema,
  useUiSchema,
} from "@/api/queries";
import { queryKeys } from "@/api/queryKeys";
import {
  type ConfigError,
  type ConfigUpdateResponse,
  isBlockingError,
} from "@/api/types";
import { updateConfig, uploadConfig, validateConfig } from "@/api/workspace";
import {
  findEmptyChoiceKeys,
  getCatalogDefaultSpace,
  getDisplayedSpace,
} from "@/components/workspace/search-space-utils";
import {
  answeredConfig,
  readWriteAnswer,
  withoutNeedlessTuningOff,
  withoutTuning,
  withTuningOffIfAbsent,
} from "@/hooks/configWriteAnswer";
import {
  LOCKED_MESSAGE,
  surfaceWriteFailure,
} from "@/hooks/surfaceWriteFailure";
import { useConfigHistory } from "@/hooks/useConfigHistory";
import { useConfigPresets } from "@/hooks/useConfigPresets";
import type {
  ConfigWriteFunnel,
  WriteReason,
  WriteResult,
} from "@/hooks/useConfigWriteFunnel";
import { useConfigWriteFunnelOptional } from "@/hooks/useConfigWriteFunnelContext";
import {
  isWritePending,
  useConfigWritePending,
} from "@/hooks/useConfigWritePending";
import { useWorkspaceLockState } from "@/hooks/workspaceLockContext";

const VALIDATION_DEBOUNCE_MS = 500;

function unusedTunePaths(errors: ConfigError[]): string[] {
  return errors
    .filter(
      (entry) =>
        entry.severity === "warning" && entry.path.startsWith("tuning"),
    )
    .map((entry) => entry.path);
}

const isLockedResult = (err: unknown): err is WriteResult =>
  typeof err === "object" &&
  err !== null &&
  (err as { ok?: unknown }).ok === false &&
  (err as { error?: unknown }).error === "locked";

export interface UseModelPanelDataParams {
  hasData: boolean;
  running?: boolean;
  activeTab?: "fit" | "tune";
  /** P-0131: how often the page applied a job's config from outside the panel;
   * what the panel said about the config before goes then. */
  appliedConfigs?: number;
  /**
   * P-0092 Q-1 Phase 4: write funnel injected by tests when they need
   * to drive the hook outside a `ConfigWriteFunnelProvider`. Production
   * code reads the funnel from context — leave this `undefined` and let
   * `useConfigWriteFunnelOptional()` resolve it.
   */
  writeFunnel?: ConfigWriteFunnel | null;
}

export function useModelPanelData({
  hasData,
  running = false,
  activeTab = "fit",
  appliedConfigs = 0,
  writeFunnel: writeFunnelOverride,
}: UseModelPanelDataParams) {
  const queryClient = useQueryClient();
  // P-0129: `running` is a job this page follows; the lock also covers a
  // job from elsewhere, a paused Tune and a page that does not know yet.
  const {
    configLocked,
    paused,
    onRefused,
    replacing,
    replaceConfig,
    showConfig,
    loadingData,
    loadedDataNumber,
    importConfig,
    isMounted,
    stillCurrent,
  } = useWorkspaceLockState();
  const locked = running || configLocked;
  const history = useConfigHistory();
  const { presets, save: savePreset, load: loadPreset } = useConfigPresets();
  const [errors, setErrors] = useState<ConfigError[]>([]);

  // P-0092 Q-1 Phase 4: pull the optional write funnel from the
  // Workspace-level provider so handleConfigChange / handleUndo /
  // handleRedo serialise behind in-flight target-select / cv-change
  // writers. The hook still owns the 422 / 409 / debounce
  // observation logic — the funnel only owns the network call ordering.
  // Tests inject `writeFunnel` directly via params; production reads
  // from context.
  const contextFunnel = useConfigWriteFunnelOptional();
  const writeFunnel =
    writeFunnelOverride !== undefined ? writeFunnelOverride : contextFunnel;
  // P-0110: true while a config write is queued or in flight; undo / redo
  // and preset load are disabled then (owner ruling, PR #781 round 2), and
  // so is import (P-0131).
  const writePending = useConfigWritePending(writeFunnel);

  // --------------------------------------------------------------------
  // Data
  // --------------------------------------------------------------------
  const { data: schema } = useConfigSchema();
  const { data: config } = useConfig();
  const { data: backends } = useBackends();
  const backend = backends?.[0];
  const { data: uiSchema } = useUiSchema();
  const { data: columnsData } = useColumns({ enabled: hasData });

  // P-0091 / Issue #277: nonExcludedColumns is the source list for
  // FeatureWeightsEditor's "Add feature" picker (and any other model-side
  // consumer that needs the user-selectable feature names). It must
  // exclude:
  //   1. The target column — weighting the prediction target is
  //      semantically nonsensical and gets dropped server-side.
  //   2. User-excluded features (config.features.exclude) — the backend
  //      will not see those columns at fit time, so allowing the user
  //      to weight them is a confusing dead-end.
  //   3. Auto-suggested excluded columns (id-like / constant) — same
  //      class of dead-end as #2.
  // The cached config is the source of truth for #1 and #2; columnsData
  // covers #3 via ``suggested_excluded``.
  const nonExcludedColumns = useMemo(() => {
    if (!columnsData?.columns) return [];
    const target = (config?.data as { target?: string } | undefined)?.target;
    const excludedRaw = (config?.features as { exclude?: unknown } | undefined)
      ?.exclude;
    const userExcluded = new Set<string>(
      Array.isArray(excludedRaw)
        ? excludedRaw.filter((v): v is string => typeof v === "string")
        : [],
    );
    return columnsData.columns
      .filter((c) => !c.suggested_excluded)
      .filter((c) => c.name !== target)
      .filter((c) => !userExcluded.has(c.name))
      .map((c) => c.name);
  }, [columnsData, config]);

  // --------------------------------------------------------------------
  // Debounced validation on change
  // --------------------------------------------------------------------
  const validateTimer = useRef<ReturnType<typeof setTimeout> | undefined>(
    undefined,
  );
  // Issue #783 case 4: a generation for validation RESULTS only. It is
  // bumped when a validation is scheduled and when a refused import
  // publishes its errors; a response commits only if it is unchanged, so an
  // older validation, pending or in flight, cannot overwrite a refusal.
  const validationGen = useRef(0);
  const invalidateValidation = useCallback((): number => {
    clearTimeout(validateTimer.current);
    validationGen.current += 1;
    return validationGen.current;
  }, []);
  useEffect(() => {
    return () => clearTimeout(validateTimer.current);
  }, []);

  // biome-ignore lint/correctness/useExhaustiveDependencies: runs per applied config
  useEffect(() => {
    invalidateValidation();
    setErrors([]);
  }, [appliedConfigs, invalidateValidation]);

  const clearHistory = history.clear;
  useEffect(() => {
    if (!loadedDataNumber) return;
    clearHistory();
    invalidateValidation();
    setErrors([]);
  }, [clearHistory, invalidateValidation, loadedDataNumber]);

  /** Validate the stored config a moment later, unless it changes first. */
  const validateSoon = useCallback(
    (config: Record<string, unknown>) => {
      const generation = invalidateValidation();
      validateTimer.current = setTimeout(async () => {
        try {
          const result = await validateConfig(config);
          if (generation !== validationGen.current) return;
          setErrors(result.errors);
        } catch {
          // silent — validation failures are surfaced via the errors
          // state on the next successful call
        }
      }, VALIDATION_DEBOUNCE_MS);
    },
    [invalidateValidation],
  );

  // Resolves `true` when the backend holds `newConfig` afterwards (saved
  // now, or already equal to the cached server config) and `false` when it
  // does not (refused, failed, or skipped while a job runs), so callers
  // such as `handleLoadPreset` can gate their own success feedback.
  const handleConfigChange = useCallback(
    async (
      newConfig: Record<string, unknown>,
      options?: {
        automatic?: boolean;
        reason?: WriteReason;
        onSaved?: (errors: ConfigError[]) => void;
      },
    ): Promise<boolean> => {
      const reason = options?.reason ?? "config-form-edit";
      if (locked) return false;
      // P-0131: an edit would send the config that is being replaced.
      if (replacing && reason === "config-form-edit") return false;
      const cached = queryClient.getQueryData<Record<string, unknown>>(
        queryKeys.config(),
      );
      const wanted =
        cached && reason === "preset-load"
          ? withoutNeedlessTuningOff(newConfig, cached)
          : newConfig;
      if (cached && equal(cached, wanted)) {
        // P-0131: the page may still show a change the server refused, and
        // its errors.
        if (reason === "preset-load") {
          showConfig(cached, "cached");
          setErrors([]);
          validateSoon(cached);
        }
        return true;
      }
      // INV-A1/A2/A3 (Issue #276) + P-0110: a blocking validation
      // rejection is a 422 Problem Details error, never a 200. The
      // backend kept the prior config, so the cache, history, and errors
      // state must reflect that — not the rejected payload.
      //
      // P-0092 Q-1 Phase 4: route through the write funnel when one is
      // mounted so this user-edit PUT serialises behind any in-flight
      // target-select / cv-change writer. The funnel's WriteResult
      // carries the original error in `details` on failure, so the
      // 422 / 409 observation logic stays right here.
      const rejectWrite = (err: unknown): void => {
        // P-0089 / Issue #279: 409 WORKSPACE_LOCKED means a fit/tune
        // job is running and the config is intentionally immutable.
        // Surface a quiet info toast (the section-level disabled
        // controls already explain the lock) and re-fetch so the form
        // resyncs to the locked-in config.
        if (isWorkspaceLocked(err)) {
          toast.info(LOCKED_MESSAGE);
          queryClient.invalidateQueries({ queryKey: queryKeys.config() });
          return;
        }
        const validationErrors = getValidationErrors(err);
        if (validationErrors !== null) {
          setErrors(validationErrors);
          toast.error(
            `Config not saved: ${summarizeValidationErrors(validationErrors)}`,
          );
          // Re-fetch the actual backend state so the UI reflects truth,
          // not the rejected payload the caller tried to apply.
          queryClient.invalidateQueries({ queryKey: queryKeys.config() });
          return;
        }
        toast.error("Failed to update config");
      };
      // P-0124 (INV-W2): the history entry (and, without a funnel, the
      // cache) is the answered stored view, not `newConfig`. On a malformed
      // 2xx this writer falls back to the proposed config.
      let answered: Record<string, unknown> | null;
      let saved: ConfigUpdateResponse;
      const body = options?.automatic ? withoutTuning(newConfig) : newConfig;
      try {
        if (writeFunnel) {
          const result = await writeFunnel.enqueueWrite({
            kind: "replace",
            config: body,
            reason,
          });
          if (!result.ok) {
            // An aborted write means the funnel tore down: not a refusal.
            if (result.error === "locked") {
              if (!options?.automatic) surfaceWriteFailure(result);
              queryClient.invalidateQueries({ queryKey: queryKeys.config() });
            } else if (result.error !== "aborted") {
              rejectWrite(result.details);
            }
            return false;
          }
          // The funnel's `onWriteCommitted` already cached the view and
          // reported a malformed answer, so read it without logging.
          saved = result.saved;
          answered = answeredConfig(saved);
        } else {
          saved = await updateConfig(body);
          answered = readWriteAnswer(saved, "handleConfigChange");
        }
      } catch (err) {
        rejectWrite(err);
        return false;
      }
      // No await between the funnel's resolve and these writes: a patch
      // queued behind this write (ConfigForm's auto-reset) is materialised
      // on the next flush, so it lands on what is cached here.
      if (answered === null || !writeFunnel) {
        queryClient.setQueryData(queryKeys.config(), answered ?? newConfig);
      }
      history.push(answered ?? newConfig);
      // Successful save clears any prior rejection errors.
      setErrors([]);

      validateSoon(newConfig);
      options?.onSaved?.(saved?.validation_errors ?? []);
      return true;
    },
    [
      queryClient,
      locked,
      replacing,
      showConfig,
      history.push,
      writeFunnel,
      validateSoon,
    ],
  );

  // --------------------------------------------------------------------
  // Import / undo / redo
  // --------------------------------------------------------------------
  const handleImport = useCallback(
    async (file: File) => {
      if (locked || replacing || isWritePending(writeFunnel)) return;
      try {
        const unusedPaths = await replaceConfig(async () => {
          const result = await (importConfig ?? uploadConfig)(file);
          const unusedPaths = unusedTunePaths(result.validation_errors);
          const answered = answeredConfig(result);
          if (isMounted?.() === false) {
            if (answered !== null) showConfig(answered, "answer");
            return unusedPaths;
          }
          invalidateValidation();
          setErrors(result.validation_errors);
          // P-0131: the answer has the stored view, so nothing is read again.
          if (answered === null || !showConfig(answered, "answer")) {
            queryClient.invalidateQueries({ queryKey: queryKeys.config() });
          }
          return unusedPaths;
        });
        if (isMounted?.() === false && stillCurrent?.() === false) return;
        if (unusedPaths.length) {
          toast.warning(`Config imported. Not used: ${unusedPaths.join(", ")}`);
        } else {
          toast.success("Config imported");
        }
      } catch (err) {
        if (isWorkspaceReplaced(err)) return;
        if (isWorkspaceLocked(err)) {
          toast.info(LOCKED_MESSAGE);
          onRefused();
          return;
        }
        // P-0110: a config that fails validation is a 422, not a 200
        // with saved=false — show why, and keep the prior config.
        const validationErrors = getValidationErrors(err);
        if (validationErrors !== null) {
          // A refused import outranks any older validation: cancel the
          // pending timer and drop an in-flight result.
          if (isMounted?.() !== false) {
            invalidateValidation();
            setErrors(validationErrors);
          }
          toast.error(
            `Import failed: ${summarizeValidationErrors(validationErrors)}`,
          );
          return;
        }
        toast.error(`Import failed: ${getErrorMessage(err)}`);
      }
    },
    [
      queryClient,
      importConfig,
      invalidateValidation,
      isMounted,
      locked,
      onRefused,
      replacing,
      writeFunnel,
      replaceConfig,
      showConfig,
      stillCurrent,
    ],
  );

  // P-0092 Q-1 Phase 4: undo/redo route through the funnel when one is
  // mounted, mirroring handleConfigChange. Failures fall back to the
  // legacy toast — the funnel's WriteResult.ok=false collapses both
  // network errors and 409 lock into the same "Undo failed" path
  // because undo is unlikely to race with a running job (the controls
  // are disabled while running) and a redo of a legitimate prior state
  // either re-saves or no-ops.
  //
  // H-3: the funnel path returns `viaFunnel=true` so the caller can
  // skip its explicit `setQueryData` — the funnel's `onWriteCommitted`
  // already wrote the backend's *canonical* (post-normalisation)
  // snapshot to the cache. Following up with the local history entry
  // would silently undo whatever the backend normalised (e.g. inserted
  // random_state defaults). The legacy path still needs the explicit
  // setQueryData because no `onWriteCommitted` is wired there.
  const sendThroughFunnelOrLegacy = useCallback(
    async (
      body: Record<string, unknown>,
      reason: WriteReason,
    ): Promise<{
      ok: boolean;
      viaFunnel: boolean;
      answered: Record<string, unknown> | null;
      error?: unknown;
      aborted?: boolean;
    }> => {
      if (writeFunnel) {
        const result = await writeFunnel.enqueueWrite({
          kind: "replace",
          config: body,
          reason,
        });
        // P-0124: `onWriteCommitted` cached the view and logged a malformed
        // answer; read it here without logging a second time.
        return result.ok
          ? {
              ok: true,
              viaFunnel: true,
              answered: answeredConfig(result.saved),
            }
          : {
              ok: false,
              viaFunnel: true,
              answered: null,
              aborted: result.error === "aborted",
              error: result.error === "locked" ? result : result.details,
            };
      }
      try {
        const saved = await updateConfig(body);
        return {
          ok: true,
          viaFunnel: false,
          answered: readWriteAnswer(saved, reason),
        };
      } catch (err) {
        return { ok: false, viaFunnel: false, answered: null, error: err };
      }
    },
    [writeFunnel],
  );

  // P-0110 (BLUEPRINT §6.3): a refused undo / redo shows why. A lock is
  // the quiet info toast; a 422 fills the errors state and names the
  // first blocking entry; anything else keeps the generic message.
  const reportHistoryFailure = useCallback(
    (label: "Undo" | "Redo", err: unknown) => {
      if (isLockedResult(err)) {
        surfaceWriteFailure(err);
        return;
      }
      if (isWorkspaceLocked(err)) {
        toast.info(LOCKED_MESSAGE);
        return;
      }
      const validationErrors = getValidationErrors(err);
      if (validationErrors !== null) {
        setErrors(validationErrors);
        toast.error(
          `${label} failed: ${summarizeValidationErrors(validationErrors)}`,
        );
        return;
      }
      toast.error(`${label} failed`);
    },
    [],
  );

  // P-0110: the cursor moves only after the backend accepted the PUT, so
  // a refused undo / redo (422 / 409) leaves the history where it was.
  // Owner ruling (PR #781 round 2): undo / redo are disabled while a
  // config write is pending (`writePending`), and the handlers return
  // early if called then, so no other write can interleave between the
  // snapshot read and this commit.
  const handleUndo = useCallback(async () => {
    if (locked || replacing || isWritePending(writeFunnel)) return;
    const prev = history.peekUndo();
    if (!prev) return;
    // P-0122 change 2: an entry without Tune state switches it off.
    const body = withTuningOffIfAbsent(prev);
    const { ok, viaFunnel, answered, error, aborted } = await replaceConfig(
      () => sendThroughFunnelOrLegacy(body, "undo"),
    );
    if (!ok) {
      if (!aborted) reportHistoryFailure("Undo", error);
      return;
    }
    history.undo();
    // P-0124 (INV-W2): the cursor entry becomes the answered view; past and
    // future stay, so redo remains. A malformed answer leaves the entry.
    if (answered !== null) history.replaceCurrent(answered);
    if (!viaFunnel) {
      queryClient.setQueryData(queryKeys.config(), answered ?? body);
    }
    // Owner ruling (PR #781 delta check): only clear the entries a refused
    // undo / redo stored. No validation is started here, so no late result
    // can overwrite the errors of a later refused write. One of the config
    // before must not come late either (P-0131).
    invalidateValidation();
    setErrors([]);
    toast.info("Config undone");
  }, [
    history,
    queryClient,
    sendThroughFunnelOrLegacy,
    reportHistoryFailure,
    writeFunnel,
    locked,
    replacing,
    replaceConfig,
    invalidateValidation,
  ]);

  const handleRedo = useCallback(async () => {
    if (locked || replacing || isWritePending(writeFunnel)) return;
    const next = history.peekRedo();
    if (!next) return;
    // P-0122 change 2: an entry without Tune state switches it off.
    const body = withTuningOffIfAbsent(next);
    const { ok, viaFunnel, answered, error, aborted } = await replaceConfig(
      () => sendThroughFunnelOrLegacy(body, "redo"),
    );
    if (!ok) {
      if (!aborted) reportHistoryFailure("Redo", error);
      return;
    }
    history.redo();
    // P-0124 (INV-W2): as undo — the cursor entry becomes the answered view.
    if (answered !== null) history.replaceCurrent(answered);
    if (!viaFunnel) {
      queryClient.setQueryData(queryKeys.config(), answered ?? body);
    }
    // Same as undo: clear the refusal errors, start no validation.
    invalidateValidation();
    setErrors([]);
    toast.info("Config redone");
  }, [
    history,
    queryClient,
    sendThroughFunnelOrLegacy,
    reportHistoryFailure,
    writeFunnel,
    locked,
    replacing,
    replaceConfig,
    invalidateValidation,
  ]);

  // --------------------------------------------------------------------
  // Preset handlers
  // --------------------------------------------------------------------
  const confirmSavePreset = useCallback(
    (name: string) => {
      if (!config) return;
      savePreset(name, config);
      toast.success(`Preset "${name}" saved`);
    },
    [config, savePreset],
  );

  const handleLoadPreset = useCallback(
    async (name: string) => {
      // Owner ruling (PR #781 round 2): no preset load while a config
      // write is pending, so its single write cannot coalesce with or
      // queue behind another one; the menu is disabled then too.
      if (locked || replacing || isWritePending(writeFunnel)) return;
      const preset = loadPreset(name);
      if (!preset) return;
      // Issue #276: presets intentionally omit data-bound fields (path,
      // target, time_col, group_col, output_dir). Merging them from the
      // current config ensures the resulting PUT body is valid; without
      // the merge, backend `validate_config` rejects with
      // `data: Field required` and silently keeps the prior config.
      const current = queryClient.getQueryData<Record<string, unknown>>(
        queryKeys.config(),
      );
      // P-0122 change 2: a preset without Tune state switches it (Re-tune
      // included) off rather than keeping the current one.
      const merged: Record<string, unknown> = withTuningOffIfAbsent({
        ...preset,
      });
      if (current?.data && merged.data === undefined) {
        merged.data = current.data;
      }
      if (current?.output_dir && merged.output_dir === undefined) {
        merged.output_dir = current.output_dir;
      }
      // P-0131: the column settings belong to the data, not to the preset.
      if (current?.features && merged.features === undefined) {
        merged.features = current.features;
      }
      // P-0110: claim success only once the backend saved the preset. A
      // refused write already shows its own toast in handleConfigChange.
      let unusedPaths: string[] = [];
      const saved = await replaceConfig(() =>
        handleConfigChange(merged, {
          reason: "preset-load",
          onSaved: (errors) => {
            unusedPaths = unusedTunePaths(errors);
          },
        }),
      );
      if (saved) {
        const message = `Preset "${name}" loaded`;
        if (unusedPaths.length) {
          toast.warning(`${message}. Not used: ${unusedPaths.join(", ")}`);
        } else {
          toast.success(message);
        }
      }
    },
    [
      loadPreset,
      handleConfigChange,
      queryClient,
      writeFunnel,
      locked,
      replacing,
      replaceConfig,
    ],
  );

  // --------------------------------------------------------------------
  // Derived enable/disable state
  // --------------------------------------------------------------------
  // Issue #394 / PR-C2: only severity="error" entries block Fit/Tune.
  // Warnings (e.g. metric-vs-target compatibility) advise but do not
  // gate the run. Pre-PR-B4 backends do not emit severity, so missing
  // values default to "error" via ``isBlockingError``.
  const blockingErrors = errors.filter(isBlockingError);
  const fitEnabled =
    hasData &&
    !!config &&
    !locked &&
    !loadingData &&
    blockingErrors.length === 0;
  const allowEmptySpace =
    uiSchema?.capabilities?.tune?.allow_empty_space === true;
  const tuningSpace = (
    (config?.tuning as Record<string, unknown> | undefined)?.optuna as
      | Record<string, unknown>
      | undefined
  )?.space as Record<string, unknown> | undefined;
  const displayedSpace = useMemo(
    () => getDisplayedSpace(getCatalogDefaultSpace(uiSchema), tuningSpace),
    [uiSchema, tuningSpace],
  );
  // Issue #266: any Choice-mode entry with no choices is rejected by the
  // backend. Surface as a client-side block so the user gets a clear
  // signal (banner + disabled Tune) instead of a 422 round-trip.
  const emptyChoiceKeys = useMemo(
    () => findEmptyChoiceKeys(tuningSpace ?? {}),
    [tuningSpace],
  );
  const tuneEnabled =
    fitEnabled &&
    (allowEmptySpace || Object.keys(displayedSpace).length > 0) &&
    emptyChoiceKeys.length === 0;

  const disabledReason = (() => {
    if (loadingData) return "Loading data...";
    if (running) return "A job is currently running";
    if (paused) return "A Tune is paused";
    if (locked) return null; // for a moment, until the server has answered
    if (!hasData) return "Load data first";
    if (!config) return "Loading configuration...";
    if (blockingErrors.length > 0) return "Fix validation errors first";
    if (activeTab === "tune" && emptyChoiceKeys.length > 0) {
      return `Add at least one choice to: ${emptyChoiceKeys.join(", ")}`;
    }
    if (activeTab === "tune" && !tuneEnabled)
      return "Define a search space or enable empty space";
    return null;
  })();

  return {
    schema,
    config,
    backend,
    uiSchema,
    nonExcludedColumns,
    errors,
    emptyChoiceKeys,
    presets,
    history,
    fitEnabled,
    tuneEnabled,
    disabledReason,
    handleConfigChange,
    handleImport,
    handleUndo,
    handleRedo,
    confirmSavePreset,
    handleLoadPreset,
    writePending,
    locked,
    replacing,
    paused,
  };
}

export type UseModelPanelData = ReturnType<typeof useModelPanelData>;
