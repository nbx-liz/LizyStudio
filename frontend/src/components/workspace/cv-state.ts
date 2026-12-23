import type { UiSchema } from "@/api/types";
import type { BlockedGroupKFoldState } from "./BlockedGroupKFoldEditor";
import { INITIAL_BLOCKED_STATE } from "./BlockedGroupKFoldEditor";
import { getDefaultCvStrategy } from "./constants";

/**
 * B-5 / H-0077: resolve the default CV strategy for a task, preferring
 * the backend's `UiSchema.capabilities.cv_default_strategy` before
 * falling back to the UI-local `getDefaultCvStrategy` (H-0074 map).
 * Extracted so `useDataPanel` and `useTargetSelection` share one
 * resolution path instead of each reimplementing the nullish chain.
 */
export function getEffectiveCvStrategy(
  task: string,
  uiSchema: UiSchema | undefined,
): string {
  return (
    uiSchema?.capabilities?.cv_default_strategy?.[task] ??
    getDefaultCvStrategy(task)
  );
}

/**
 * C-5b Part 2 (H-0076): conditional-field allow-list per strategy. This
 * mirrors `UiSchema.capabilities.cv_strategy_fields` emitted by
 * `lizyml_ui_schema.py` and serves as the fallback when ``fields`` is
 * not explicitly passed (e.g. pre-load or tests that want the legacy
 * behaviour). Keep this in sync with the backend SSOT — the shape is
 * asserted by `tests/test_ui_schema.py::test_capabilities_cv_strategy_fields_ui_semantics`.
 */
// Issue #258 / #259: every field must match the backend Pydantic
// variant (or DataConfig for target/time_col/group_col). A contract
// test on the backend side
// (``tests/contract/test_ui_schema_matches_pydantic.py``) locks this
// invariant server-side; this fallback only applies before the live
// UI schema is fetched, so keep it in sync to avoid the same drift
// class at boot time.
export const FALLBACK_CV_STRATEGY_FIELDS: Record<string, readonly string[]> = {
  kfold: ["n_splits", "random_state", "shuffle"],
  stratified_kfold: ["n_splits", "random_state"],
  group_kfold: ["n_splits", "group_col"],
  stratified_group_kfold: ["n_splits", "random_state", "shuffle", "group_col"],
  time_series: [
    "n_splits",
    "time_col",
    "gap",
    "train_size_max",
    "test_size_max",
  ],
  purged_time_series: [
    "n_splits",
    "time_col",
    "purge_gap",
    "train_size_max",
    "test_size_max",
  ],
  group_time_series: [
    "n_splits",
    "time_col",
    "group_col",
    "gap",
    "train_size_max",
    "test_size_max",
  ],
  blocked_group_kfold: [
    "time_col",
    "group_col",
    "min_train_rows",
    "min_valid_rows",
  ],
};

/**
 * Resolve the conditional-field allow-list. Explicit ``fields`` wins;
 * otherwise fall back to the strategy-indexed map above. Unknown
 * strategies fall through to ``["n_splits"]`` so Folds is always
 * included but ``group_col`` / ``time_col`` are NOT injected. If a
 * new backend introduces a new strategy name, add it to both
 * :data:`FALLBACK_CV_STRATEGY_FIELDS` and the backend-side
 * ``capabilities.cv_strategy_fields`` simultaneously (see
 * `lizyml_ui_schema.py`).
 */
function resolveFields(
  strategy: string,
  explicit: readonly string[] | undefined,
): readonly string[] {
  if (explicit !== undefined) return explicit;
  return FALLBACK_CV_STRATEGY_FIELDS[strategy] ?? ["n_splits"];
}

/** Default values for CV fields, reset when strategy changes. */
export const CV_FIELD_DEFAULTS = {
  folds: 5,
  // P-0116 child 5b: unset by default so the split inherits `training.seed`
  // (lizyml 0.20, H-0080). Typing a number sets an explicit seed.
  random_state: undefined,
  shuffle: true,
  gap: 0,
  purge_gap: 0,
} as const;

export interface CvState {
  strategy: string;
  folds: number;
  randomState: number | undefined;
  shuffle: boolean;
  groupCol: string | null;
  timeCol: string | null;
  gap: number | undefined;
  purgeGap: number | undefined;
  /**
   * Transient: a legacy `embargo` value that `parseSplitToCv` folded into
   * `purgeGap`. Drives a hint only and is never written back to the config.
   * Cleared on a purge-gap edit and by `resetCvState`.
   */
  mergedEmbargo?: number;
  /**
   * A legacy `embargo` outside the plain form that `parseSplitToCv` folds
   * (an alias beside it, or a value that is not a non-negative integer).
   * Its value is carried and written back for `purged_time_series`, so an
   * embargo lizyml refuses is not turned into a valid purge gap. The rest
   * of such a split is written as the editor represents it, as before
   * P-0116: aliases are not written. No input edits it.
   */
  legacyEmbargo?: unknown;
  trainSizeMax: number | undefined;
  testSizeMax: number | undefined;
  minTrainRows: number | undefined;
  minValidRows: number | undefined;
}

export const INITIAL_CV_STATE: CvState = {
  strategy: "stratified_kfold",
  folds: CV_FIELD_DEFAULTS.folds,
  randomState: CV_FIELD_DEFAULTS.random_state,
  shuffle: CV_FIELD_DEFAULTS.shuffle,
  groupCol: null,
  timeCol: null,
  gap: CV_FIELD_DEFAULTS.gap,
  purgeGap: CV_FIELD_DEFAULTS.purge_gap,
  trainSizeMax: undefined,
  testSizeMax: undefined,
  minTrainRows: undefined,
  minValidRows: undefined,
};

/** Reset all conditional CV fields to defaults (called on strategy change). */
export function resetCvState(strategy: string): CvState {
  return { ...INITIAL_CV_STATE, strategy };
}

const GROUP_STRATEGIES = new Set([
  "group_kfold",
  "stratified_group_kfold",
  "group_time_series",
  "blocked_group_kfold",
]);

const TIME_STRATEGIES = new Set([
  "time_series",
  "purged_time_series",
  "group_time_series",
]);

/** Filter inner_valid options based on the outer CV strategy. */
export function filterInnerValidOptions(
  options: string[],
  strategy: string,
): string[] {
  const hasGroup = GROUP_STRATEGIES.has(strategy);
  const hasTime = TIME_STRATEGIES.has(strategy);
  return options.filter((opt) => {
    if (opt === "group_holdout") return hasGroup;
    if (opt === "time_holdout") return hasTime;
    return true; // holdout is always allowed
  });
}

/** Recommend the inner validation method based on outer CV strategy. */
export function recommendedInnerValid(strategy: string): string {
  switch (strategy) {
    case "group_kfold":
    case "stratified_group_kfold":
    case "blocked_group_kfold":
      return "group_holdout";
    case "time_series":
    case "purged_time_series":
    case "group_time_series":
      return "time_holdout";
    default:
      return "holdout";
  }
}

/**
 * Inner-validation method ⇒ allowed config fields.
 *
 * Mirrors the lizyml Pydantic schema (extra="forbid") for InnerValidConfig:
 *
 *   - holdout:        method, ratio, stratify, random_state
 *   - group_holdout:  method, ratio, random_state          (no stratify)
 *   - time_holdout:   method, ratio                         (no stratify, no random_state)
 *
 * Used by `useConfigSync` when auto-switching inner_valid.method on
 * cv-strategy change: cross-method fields (e.g. ``stratify`` carrying
 * over from holdout into group_holdout) are filtered out so the PUT
 * does not get rejected with "Extra inputs are not permitted".
 */
const INNER_VALID_FIELDS_BY_METHOD: Record<string, readonly string[]> = {
  holdout: ["method", "ratio", "stratify", "random_state"],
  group_holdout: ["method", "ratio", "random_state"],
  time_holdout: ["method", "ratio"],
};

/**
 * Project an existing inner_valid object onto the allowed fields for the
 * given method, preserving any values the user already set on shared
 * fields (e.g. ratio carries over across methods).
 */
export function pruneInnerValidForMethod(
  current: Record<string, unknown>,
  method: string,
): Record<string, unknown> {
  const allowed = INNER_VALID_FIELDS_BY_METHOD[method];
  if (!allowed) {
    // Unknown method — return unchanged so a future schema revision
    // does not silently drop fields. Backend will surface the error.
    return { ...current, method };
  }
  const result: Record<string, unknown> = { method };
  for (const field of allowed) {
    if (field === "method") continue;
    if (current[field] !== undefined) {
      result[field] = current[field];
    }
  }
  return result;
}

/** Build a split config object containing only strategy-relevant fields.
 *
 * ``fields`` is the `UiSchema.capabilities.cv_strategy_fields[strategy]`
 * allow-list (wire-format names). When omitted (uiSchema not yet
 * loaded) this falls back to emitting every conditional field for which
 * ``cv`` has a value — the legacy pre-H-0076 behaviour.
 */
export function buildSplitConfig(
  cv: CvState,
  blocked?: BlockedGroupKFoldState,
  fields?: readonly string[],
): Record<string, unknown> {
  const active = resolveFields(cv.strategy, fields);
  const split: Record<string, unknown> = {
    method: cv.strategy,
  };
  // Issue #258 / #259: n_splits is strategy-specific. Pydantic variants
  // like BlockedGroupKFoldConfig have no n_splits field and reject it
  // with extra="forbid". Gate the assignment on the active fields list
  // (same pattern as every other split property below).
  if (active.includes("n_splits")) {
    split.n_splits = cv.folds;
  }
  if (active.includes("random_state") && cv.randomState !== undefined) {
    split.random_state = cv.randomState;
  }
  if (active.includes("shuffle")) {
    split.shuffle = cv.shuffle;
  }
  if (active.includes("gap") && cv.gap !== undefined) {
    split.gap = cv.gap;
  }
  if (active.includes("purge_gap") && cv.purgeGap !== undefined) {
    split.purge_gap = cv.purgeGap;
  }
  if (cv.strategy === "purged_time_series" && cv.legacyEmbargo !== undefined) {
    split.embargo = cv.legacyEmbargo;
  }
  if (active.includes("train_size_max") && cv.trainSizeMax !== undefined) {
    split.train_size_max = cv.trainSizeMax;
  }
  if (active.includes("test_size_max") && cv.testSizeMax !== undefined) {
    split.test_size_max = cv.testSizeMax;
  }
  if (active.includes("min_train_rows") && cv.minTrainRows !== undefined) {
    split.min_train_rows = cv.minTrainRows;
  }
  if (active.includes("min_valid_rows") && cv.minValidRows !== undefined) {
    split.min_valid_rows = cv.minValidRows;
  }
  // Issue #278: BlockedGroupKFoldConfig requires nested `blocks` and
  // `groups` sub-objects (BlocksConfig + GroupCVConfig). Flat fields at
  // the split level are rejected by `extra="forbid"`. Only emit the
  // nested objects when the user has supplied the col values + at least
  // one cutoff — otherwise omit them so the rejection localises cleanly
  // to "blocks: Field required" / "groups: Field required" instead of a
  // confusing "min_length=1" deep-nested message.
  if (cv.strategy === "blocked_group_kfold") {
    const b = blocked ?? INITIAL_BLOCKED_STATE;
    if (cv.timeCol && b.cutoffs.length > 0) {
      const blocks: Record<string, unknown> = {
        col: cv.timeCol,
        cutoffs: b.cutoffs,
        mode: b.blockMode,
      };
      // BlocksConfig.train_window is None when expanding (server-side
      // warning emitted otherwise), int when sliding.
      if (b.blockMode === "sliding") {
        blocks.train_window = b.trainWindow;
      } else {
        blocks.train_window = null;
      }
      split.blocks = blocks;
    }
    if (cv.groupCol) {
      const groups: Record<string, unknown> = {
        col: cv.groupCol,
        n_splits: cv.folds,
        // GroupCVConfig.stratify is "auto" | bool. The UI tristate maps
        // to those: auto → "auto", on → true, off → false.
        stratify: b.stratify === "auto" ? "auto" : b.stratify === "on",
      };
      split.groups = groups;
    }
  }
  return split;
}

/** Extract group_col / time_col into data config when strategy requires them.
 *
 * ``fields`` behaves the same as in {@link buildSplitConfig}. When
 * omitted we fall back to injecting whatever ``cv`` supplies.
 */
export function applyCvDataFields(
  data: Record<string, unknown>,
  cv: CvState,
  fields?: readonly string[],
): Record<string, unknown> {
  const active = resolveFields(cv.strategy, fields);
  const result = { ...data };
  // Issue #278: BlockedGroupKFoldConfig owns the col names inside
  // split.blocks.col and split.groups.col (handled by
  // {@link buildSplitConfig}); they do NOT live at the data level.
  // Pass the data object through unchanged for this strategy.
  if (cv.strategy === "blocked_group_kfold") {
    return result;
  }
  if (active.includes("group_col") && cv.groupCol) {
    result.group_col = cv.groupCol;
  }
  if (active.includes("time_col") && cv.timeCol) {
    result.time_col = cv.timeCol;
  }
  return result;
}

const isCount = (v: unknown): boolean =>
  typeof v === "number" && Number.isInteger(v) && v >= 0;

/**
 * The predicate of the backend's `merge_embargo_into_purge_gap` (child 3a):
 * no legacy alias beside `embargo`, and `embargo` and `purge_gap` (absent
 * counts as 0) are non-negative integers. Only this form is folded, so the
 * purge gap the UI shows is the one lizyml runs with.
 */
function isPlainEmbargoForm(split: Record<string, unknown>): boolean {
  if (["gap", "embargo_pct", "purge_window"].some((k) => k in split)) {
    return false;
  }
  // Only an absent purge_gap counts as 0; an explicit null does not.
  const purgeGap = "purge_gap" in split ? split.purge_gap : 0;
  return isCount(split.embargo) && isCount(purgeGap);
}

/** Inverse of the nested part of {@link buildSplitConfig} (P-0129): the
 * `blocks` and `groups` of a stored ``blocked_group_kfold`` split. */
export function parseSplitToBlocked(
  split: Record<string, unknown> | undefined | null,
): BlockedGroupKFoldState {
  const blocks = split?.blocks as Record<string, unknown> | null | undefined;
  const groups = split?.groups as Record<string, unknown> | null | undefined;
  const out = { ...INITIAL_BLOCKED_STATE };
  if (Array.isArray(blocks?.cutoffs)) {
    out.cutoffs = blocks.cutoffs as BlockedGroupKFoldState["cutoffs"];
  }
  if (blocks?.mode === "expanding" || blocks?.mode === "sliding") {
    out.blockMode = blocks.mode;
  }
  if (typeof blocks?.train_window === "number") {
    out.trainWindow = blocks.train_window;
  }
  if (typeof groups?.stratify === "boolean") {
    out.stratify = groups.stratify ? "on" : "off";
  }
  return out;
}

/** Inverse of {@link buildSplitConfig} — read the CvState slice that an
 * external write has stored in the cached config back into local state.
 *
 * Used by ``useDataPanel`` (P-0090 / Issue #278 residual) to reconcile
 * its controlled inputs with the TanStack Query cache after preset
 * Load, undo/redo, or any other path that writes to ``queryKeys.config()``
 * without going through the normal user-edit flow. The function returns
 * a partial CvState — only fields that are present in the input ``split``
 * are returned, so callers can spread the result onto their existing
 * state without erasing fields that the cached config does not declare.
 */
export function parseSplitToCv(
  split: Record<string, unknown> | undefined | null,
  data?: Record<string, unknown> | undefined | null,
): Partial<CvState> {
  if (!split) return {};
  const out: Partial<CvState> = {};
  if (typeof split.method === "string") out.strategy = split.method;
  // P-0129: a blocked split keeps its number of splits with the groups.
  const groups = split.groups as Record<string, unknown> | undefined;
  const folds = split.n_splits ?? groups?.n_splits;
  if (typeof folds === "number") out.folds = folds;
  if (typeof split.random_state === "number") {
    out.randomState = split.random_state;
  } else if (typeof split.method === "string") {
    // P-0116 child 5b: a split without a seed means "inherit training.seed".
    // Clear the field explicitly so a preset load or an undo does not leave
    // a stale seed in the input (same pattern as `legacyEmbargo` below).
    out.randomState = undefined;
  }
  if (typeof split.shuffle === "boolean") out.shuffle = split.shuffle;
  if (typeof split.gap === "number") out.gap = split.gap;
  if (typeof split.purge_gap === "number") out.purgeGap = split.purge_gap;
  // P-0116 child 3b: lizyml dropped `embargo`. The plain form is folded into
  // purge_gap (the two were additive) and never emitted again; any other form
  // is carried verbatim (see CvState.legacyEmbargo).
  if (split.method === "purged_time_series") {
    out.legacyEmbargo = undefined;
    if ("embargo" in split) {
      if (isPlainEmbargoForm(split)) {
        const embargo = split.embargo as number;
        out.purgeGap = ((split.purge_gap as number | undefined) ?? 0) + embargo;
        if (embargo > 0) out.mergedEmbargo = embargo;
      } else {
        out.legacyEmbargo = split.embargo;
      }
    }
  }
  if (typeof split.train_size_max === "number")
    out.trainSizeMax = split.train_size_max;
  if (typeof split.test_size_max === "number")
    out.testSizeMax = split.test_size_max;
  if (typeof split.min_train_rows === "number")
    out.minTrainRows = split.min_train_rows;
  if (typeof split.min_valid_rows === "number")
    out.minValidRows = split.min_valid_rows;
  // group_col / time_col live in `data` for non-blocked strategies and
  // inside split.blocks/groups for blocked_group_kfold (handled by a
  // dedicated parser if needed). Read from data here so the simple
  // cases — Load Preset on a kfold/group_kfold/time_series config —
  // resync the column dropdowns too.
  if (data) {
    if (typeof data.group_col === "string") out.groupCol = data.group_col;
    if (typeof data.time_col === "string") out.timeCol = data.time_col;
  }
  // BlockedGroupKFold: read the nested split.blocks/groups col fields
  // when present so the editor shows what was loaded. The full
  // BlockedGroupKFoldState (cutoffs etc.) is parsed by a separate path.
  const blocks = split.blocks as Record<string, unknown> | undefined;
  if (typeof blocks?.col === "string") out.timeCol = blocks.col;
  if (typeof groups?.col === "string") out.groupCol = groups.col;
  return out;
}
