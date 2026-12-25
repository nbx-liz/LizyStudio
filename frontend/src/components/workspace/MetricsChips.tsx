import { useEffect, useMemo, useRef } from "react";
import type { MetricEntry } from "@/api/types";
import { metricEntryName } from "@/api/types";
import { useWorkspaceLockState } from "@/hooks/workspaceLockContext";
import { ChipGroup } from "./ChipGroup";
import { CompactStepper } from "./CompactStepper";

interface ConditionalParamDef {
  label: string;
  min: number;
  max: number;
  default: number;
  step?: number;
}

interface MetricsChipsProps {
  task: string;
  /** Current metric entries — may contain plain strings or parameterised dicts. */
  selectedMetrics: MetricEntry[];
  onChange: (metrics: MetricEntry[]) => void;
  /** The defaults were filled in, not picked (P-0129); else `onChange`. */
  onAutoChange?: (metrics: MetricEntry[]) => void;
  metricsByTask?: Record<string, string[]>;
  conditionalParams?: Record<string, ConditionalParamDef>;
  /**
   * Set to `true` once the workspace's seed config has landed (i.e.
   * `config.config_version` is defined). Issue #529: the task-change
   * auto-reset useEffect must NOT fire before the seed PUT lands —
   * otherwise it routes an `onChange([...defaults])` through the
   * parent's `handleFieldChange`, which reads an empty `configRef` and
   * emits a partial-body PUT (`{evaluation:{metrics:[...]}}`) that the
   * backend rejects with 422 (P-0110; formerly `saved=false`). Defaults to `true` so existing
   * test/story renders (which pre-seed `selectedMetrics`) keep working.
   */
  configSeeded?: boolean;
}

/**
 * Extract the set of selected metric names from a MetricEntry array.
 */
function selectedNames(entries: MetricEntry[]): string[] {
  return entries.map(metricEntryName);
}

/**
 * Get param value for a parameterised metric from the entries list.
 */
function getParamValue(
  entries: MetricEntry[],
  metric: string,
  paramKey: string,
  fallback: number,
): number {
  for (const entry of entries) {
    if (typeof entry !== "string" && metric in entry) {
      const val = entry[metric][paramKey];
      return typeof val === "number" ? val : fallback;
    }
  }
  return fallback;
}

export function MetricsChips({
  task,
  selectedMetrics,
  onChange,
  onAutoChange: autoChange = onChange,
  metricsByTask,
  conditionalParams,
  configSeeded = true,
}: MetricsChipsProps) {
  // Metric catalog is backend-driven via UiSchema option_sets.metric.
  const available = useMemo(
    () => metricsByTask?.[task] ?? [],
    [task, metricsByTask],
  );

  const prevTask = useRef(task);
  const { configLocked: locked, replacing } = useWorkspaceLockState();
  const wasLocked = useRef(false);
  const wasReplacing = useRef(false);
  /** The task a replaced config brought, until its metrics are checked. */
  const replacedTask = useRef<string | null>(null);

  // P-0131: a selection the task can use as a whole is kept.
  const unusable = selectedMetrics.some(
    (entry) => !available.includes(metricEntryName(entry)),
  );

  // Reset to defaults when the task changes and a selected metric is not
  // available for it, or when no metrics are selected.
  //
  // Issue #529: gate on `configSeeded` so the auto-reset never fires
  // during the target-select window when `configRef.current` upstream
  // is still empty. Firing then would emit a partial-body PUT
  // (`{evaluation:{metrics:[...]}}`) that the backend silently rejects.
  // After the seed PUT lands, `configSeeded` flips to true and the
  // effect runs once to populate metrics if the seed shipped them
  // empty — but with the buildMergedConfig fix that ships in the same
  // PR, the seed already carries the task's eval metrics, so this
  // branch usually no-ops.
  useEffect(() => {
    // P-0131: a task that this page's own operation brought counts, also when
    // a launch that waited for the operation holds the lock by then.
    if (wasReplacing.current && !replacing && task !== prevTask.current) {
      replacedTask.current = task;
    }
    wasReplacing.current = replacing;
    // P-0129: nothing is sent during the lock, and a task that changed
    // otherwise meanwhile was not changed here, so its metrics stay.
    if (locked) {
      wasLocked.current = true;
      return;
    }
    if (wasLocked.current) {
      wasLocked.current = false;
      if (replacedTask.current !== task) prevTask.current = task;
    }
    if (replacing) return;
    if (!configSeeded) return;
    const taskChanged = task !== prevTask.current;
    prevTask.current = task;
    replacedTask.current = null;
    if (
      ((taskChanged && unusable) || selectedMetrics.length === 0) &&
      available.length > 0
    ) {
      autoChange([...available]);
    }
  }, [
    task,
    autoChange,
    available,
    selectedMetrics.length,
    unusable,
    configSeeded,
    locked,
    replacing,
  ]);

  if (available.length === 0) return null;

  const names = selectedNames(selectedMetrics);

  // When chip selection changes, rebuild MetricEntry[] preserving params
  const handleChipChange = (newNames: string[]) => {
    const entries: MetricEntry[] = newNames.map((name) => {
      // If this metric already exists with params, preserve them
      const existing = selectedMetrics.find((e) => metricEntryName(e) === name);
      if (existing && typeof existing !== "string") return existing;

      // If this metric has conditional params, initialise with defaults
      if (conditionalParams?.[name]) {
        const def = conditionalParams[name];
        return { [name]: { k: def.default } };
      }
      return name;
    });
    onChange(entries);
  };

  // When a conditional param value changes, update the MetricEntry dict
  const handleParamChange = (metric: string, value: number) => {
    const updated = selectedMetrics.map((entry) => {
      if (metricEntryName(entry) === metric) {
        // Build/replace the parameterised entry
        const existing = typeof entry === "string" ? {} : (entry[metric] ?? {});
        return { [metric]: { ...existing, k: value } };
      }
      return entry;
    });
    onChange(updated);
  };

  // Determine which conditional param inputs to render
  const activeConditionalParams =
    conditionalParams != null
      ? Object.entries(conditionalParams).filter(([metric]) =>
          names.includes(metric),
        )
      : [];

  return (
    <div className="flex flex-col gap-2">
      <ChipGroup
        options={available}
        selected={names}
        onChange={handleChipChange}
        minSelected={1}
      />

      {activeConditionalParams.map(([metric, def]) => {
        const currentValue = getParamValue(
          selectedMetrics,
          metric,
          "k",
          def.default,
        );
        const inputId = `cond-param-${metric}`;
        return (
          <div key={metric} className="flex items-center gap-2">
            <label
              htmlFor={inputId}
              className="text-xs text-muted-foreground"
              style={{ minWidth: "var(--form-label-width, 90px)" }}
            >
              {def.label}
            </label>
            <CompactStepper
              inputId={inputId}
              value={currentValue}
              onChange={(v) => {
                if (v !== undefined) {
                  handleParamChange(metric, v);
                }
              }}
              min={def.min}
              max={def.max}
              step={def.step ?? 1}
            />
          </div>
        );
      })}
    </div>
  );
}
