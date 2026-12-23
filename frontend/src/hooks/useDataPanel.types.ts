import type { ColumnInfo } from "@/api/types";

export type SourceType = "path" | "upload";
export type TaskType = "binary" | "multiclass" | "regression";

export const TASK_OPTIONS: TaskType[] = ["binary", "multiclass", "regression"];

export interface ColumnOverride {
  excluded: boolean;
  type: "numeric" | "categorical";
}

export function buildOverridesFromColumns(
  columns: ColumnInfo[],
): Record<string, ColumnOverride> {
  const overrides: Record<string, ColumnOverride> = {};
  for (const col of columns) {
    overrides[col.name] = {
      excluded: col.suggested_excluded,
      type: col.suggested_type,
    };
  }
  return overrides;
}

/**
 * The column settings a stored config stands for (P-0129), the inverse of
 * {@link extractOverrideArrays}. A list the config does not have leaves the
 * suggestion of the column analysis.
 */
export function overridesFromConfig(
  columns: ColumnInfo[],
  features: Record<string, unknown> | null | undefined,
  target: string | null,
): Record<string, ColumnOverride> {
  const overrides = buildOverridesFromColumns(columns);
  const { exclude, categorical } = features ?? {};
  if (Array.isArray(exclude)) {
    for (const name of Object.keys(overrides)) {
      overrides[name] = { ...overrides[name], excluded: false };
    }
    for (const name of exclude as string[]) {
      overrides[name] = {
        type: overrides[name]?.type ?? "numeric",
        excluded: true,
      };
    }
  }
  if (Array.isArray(categorical)) {
    // An excluded column is in neither list, so its type stays suggested.
    for (const [name, value] of Object.entries(overrides)) {
      if (!value.excluded) overrides[name] = { ...value, type: "numeric" };
    }
    for (const name of categorical as string[]) {
      overrides[name] = {
        excluded: overrides[name]?.excluded ?? false,
        type: "categorical",
      };
    }
  }
  if (target !== null) delete overrides[target];
  return overrides;
}

export function extractOverrideArrays(
  overrides: Record<string, ColumnOverride>,
): {
  categorical: string[];
  excluded: string[];
} {
  const categorical = Object.entries(overrides)
    .filter(([, v]) => !v.excluded && v.type === "categorical")
    .map(([k]) => k);
  const excluded = Object.entries(overrides)
    .filter(([, v]) => v.excluded)
    .map(([k]) => k);
  return { categorical, excluded };
}

export function buildMergedConfig({
  defaults,
  task,
  strategy,
  folds,
  dataPath,
  target,
  overrides,
  evaluationMetrics,
}: {
  defaults: Record<string, unknown>;
  task: string;
  strategy: string;
  folds: number;
  dataPath: string;
  target: string;
  overrides: Record<string, ColumnOverride>;
  /**
   * UiSchema-derived eval metrics for the chosen task (#529). Seeded into
   * `evaluation.metrics` so the target-select PUT lands with a complete
   * Evaluation slice. Without this, `GET /config/defaults` returns
   * `evaluation.metrics: []`, which lets `MetricsChips`'s task-change
   * useEffect race the target-select PUT and emit a partial-body PUT
   * (`{evaluation:{metrics:[...]}}`) that the backend rejects with
   * 422 (`blocking=5`; before P-0110 a silent `saved=false`). Pass `[]` to preserve legacy behaviour.
   */
  evaluationMetrics?: readonly string[];
}): Record<string, unknown> {
  const { categorical, excluded } = extractOverrideArrays(overrides);
  const defaultsEval = (defaults.evaluation as Record<string, unknown>) ?? {};
  return {
    ...defaults,
    task,
    data: {
      ...(defaults.data as object),
      path: dataPath || undefined,
      target,
    },
    features: {
      ...(defaults.features as object),
      categorical,
      exclude: excluded,
    },
    split: {
      method: strategy,
      n_splits: folds,
    },
    evaluation: {
      ...defaultsEval,
      metrics:
        evaluationMetrics !== undefined && evaluationMetrics.length > 0
          ? [...evaluationMetrics]
          : ((defaultsEval.metrics as unknown[] | undefined) ?? []),
    },
  };
}

export function buildSyncKey(
  target: string | null,
  task: TaskType | null,
  overrides: Record<string, ColumnOverride>,
  cv: unknown,
  blocked: unknown,
): string {
  // P-0116 child 3b: `mergedEmbargo` only drives a hint, so a change of it
  // alone must not fire a sync PUT. JSON.stringify drops undefined values.
  const syncedCv =
    cv !== null && typeof cv === "object" && "mergedEmbargo" in cv
      ? { ...cv, mergedEmbargo: undefined }
      : cv;
  return JSON.stringify({ target, task, overrides, cv: syncedCv, blocked });
}
