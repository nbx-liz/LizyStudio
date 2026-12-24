/**
 * Tests for CvSection pure functions: resetCvState, buildSplitConfig, applyCvDataFields.
 */
import { describe, expect, it } from "vitest";
import {
  applyCvDataFields,
  type BlockedGroupKFoldState,
  buildSplitConfig,
  type CvState,
  INITIAL_BLOCKED_STATE,
  INITIAL_CV_STATE,
  recommendedInnerValid,
  resetCvState,
} from "./CvSection";
import { STRATIFIED_CV_STRATEGIES } from "./constants";
import { FALLBACK_CV_STRATEGY_FIELDS, parseSplitToCv } from "./cv-state";

// C-5b Part 2 (H-0076): `cv_strategy_fields` comes from the backend
// UiSchema at runtime. The map below mirrors what
// `lizyml_ui_schema.py` emits and is used to drive every test that
// previously imported `CV_STRATEGY_FIELDS` from `./constants`.
const CV_STRATEGY_FIELDS: Record<string, readonly string[]> = {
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

// ---------------------------------------------------------------------------
// resetCvState
// ---------------------------------------------------------------------------
describe("resetCvState", () => {
  it("returns INITIAL_CV_STATE with overridden strategy", () => {
    const result = resetCvState("group_kfold");
    expect(result.strategy).toBe("group_kfold");
    expect(result.folds).toBe(INITIAL_CV_STATE.folds);
    expect(result.randomState).toBe(INITIAL_CV_STATE.randomState);
    expect(result.shuffle).toBe(INITIAL_CV_STATE.shuffle);
    expect(result.groupCol).toBeNull();
    expect(result.timeCol).toBeNull();
    expect(result.gap).toBe(INITIAL_CV_STATE.gap);
    expect(result.purgeGap).toBe(INITIAL_CV_STATE.purgeGap);
    expect(result).not.toHaveProperty("embargo");
    expect(result.mergedEmbargo).toBeUndefined();
    expect(result.trainSizeMax).toBeUndefined();
    expect(result.testSizeMax).toBeUndefined();
    expect(result.minTrainRows).toBeUndefined();
    expect(result.minValidRows).toBeUndefined();
  });

  it("does not mutate INITIAL_CV_STATE", () => {
    const before = { ...INITIAL_CV_STATE };
    resetCvState("time_series");
    expect(INITIAL_CV_STATE).toEqual(before);
  });

  it("works for every known strategy", () => {
    for (const strategy of Object.keys(CV_STRATEGY_FIELDS)) {
      const state = resetCvState(strategy);
      expect(state.strategy).toBe(strategy);
      expect(state.folds).toBe(5);
    }
  });

  it("handles unknown strategy gracefully", () => {
    const state = resetCvState("unknown_strategy");
    expect(state.strategy).toBe("unknown_strategy");
    expect(state.folds).toBe(5);
  });
});

// ---------------------------------------------------------------------------
// recommendedInnerValid
// ---------------------------------------------------------------------------
describe("recommendedInnerValid", () => {
  it("returns group_holdout for group_kfold", () => {
    expect(recommendedInnerValid("group_kfold")).toBe("group_holdout");
  });

  it("returns group_holdout for stratified_group_kfold", () => {
    expect(recommendedInnerValid("stratified_group_kfold")).toBe(
      "group_holdout",
    );
  });

  it("returns group_holdout for blocked_group_kfold", () => {
    expect(recommendedInnerValid("blocked_group_kfold")).toBe("group_holdout");
  });

  it("returns time_holdout for time_series", () => {
    expect(recommendedInnerValid("time_series")).toBe("time_holdout");
  });

  it("returns time_holdout for purged_time_series", () => {
    expect(recommendedInnerValid("purged_time_series")).toBe("time_holdout");
  });

  it("returns time_holdout for group_time_series", () => {
    expect(recommendedInnerValid("group_time_series")).toBe("time_holdout");
  });

  it("returns holdout for kfold (default case)", () => {
    expect(recommendedInnerValid("kfold")).toBe("holdout");
  });

  it("returns holdout for stratified_kfold (default case)", () => {
    expect(recommendedInnerValid("stratified_kfold")).toBe("holdout");
  });

  it("returns holdout for unknown strategy (default case)", () => {
    expect(recommendedInnerValid("unknown_strategy")).toBe("holdout");
  });
});

// ---------------------------------------------------------------------------
// buildSplitConfig
// ---------------------------------------------------------------------------
describe("buildSplitConfig", () => {
  it("always includes method and n_splits", () => {
    const cv: CvState = { ...INITIAL_CV_STATE, strategy: "kfold", folds: 10 };
    const result = buildSplitConfig(cv);
    expect(result.method).toBe("kfold");
    expect(result.n_splits).toBe(10);
  });

  describe("kfold family", () => {
    it("kfold includes folds, random_state, shuffle", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "kfold",
        folds: 5,
        randomState: 42,
        shuffle: true,
      };
      const result = buildSplitConfig(cv);
      expect(result).toEqual({
        method: "kfold",
        n_splits: 5,
        random_state: 42,
        shuffle: true,
      });
    });

    it("stratified_kfold includes folds and random_state (no shuffle — see #258 / #259)", () => {
      // Issue #258 / #259: stratified_kfold in the lizyml Pydantic
      // schema does not accept `shuffle` (only `kfold` does). The UI
      // schema was updated to match; buildSplitConfig must therefore
      // drop `shuffle` for this strategy even though the UI toggle
      // still exists in CvState.
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "stratified_kfold",
        folds: 3,
        randomState: 0,
        shuffle: true,
      };
      const result = buildSplitConfig(
        cv,
        undefined,
        CV_STRATEGY_FIELDS.stratified_kfold,
      );
      expect(result).toEqual({
        method: "stratified_kfold",
        n_splits: 3,
        random_state: 0,
      });
    });

    it("drops shuffle when fields map excludes it (SSOT-driven)", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "stratified_kfold",
        folds: 3,
        randomState: 0,
        shuffle: true,
      };
      // A hypothetical backend that chooses to hide shuffle for this
      // strategy — buildSplitConfig must honour the fields contract.
      const fields = ["n_splits", "random_state"];
      const result = buildSplitConfig(cv, undefined, fields);
      expect(result).not.toHaveProperty("shuffle");
    });
  });

  describe("group family", () => {
    it("group_kfold includes only folds (no group_col — that goes to data)", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "group_kfold",
        folds: 4,
        groupCol: "user_id",
      };
      const result = buildSplitConfig(cv);
      expect(result).toEqual({
        method: "group_kfold",
        n_splits: 4,
      });
      // group_col is handled by applyCvDataFields, not buildSplitConfig
      expect(result).not.toHaveProperty("group_col");
    });

    it("stratified_group_kfold includes folds and random_state", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "stratified_group_kfold",
        folds: 5,
        randomState: 123,
        groupCol: "org",
      };
      const result = buildSplitConfig(cv);
      expect(result.method).toBe("stratified_group_kfold");
      expect(result.random_state).toBe(123);
      expect(result).not.toHaveProperty("group_col");
    });
  });

  describe("time series family", () => {
    it("time_series includes gap, train_size_max, test_size_max", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "time_series",
        folds: 5,
        timeCol: "date",
        gap: 2,
        trainSizeMax: 1000,
        testSizeMax: 200,
      };
      const result = buildSplitConfig(cv);
      expect(result).toEqual({
        method: "time_series",
        n_splits: 5,
        gap: 2,
        train_size_max: 1000,
        test_size_max: 200,
      });
      expect(result).not.toHaveProperty("time_col");
    });

    it("purged_time_series includes purge_gap and never emits embargo", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "purged_time_series",
        folds: 3,
        timeCol: "ts",
        purgeGap: 5,
        trainSizeMax: 500,
        testSizeMax: 100,
      };
      const result = buildSplitConfig(cv);
      expect(result.method).toBe("purged_time_series");
      expect(result.purge_gap).toBe(5);
      expect(result).not.toHaveProperty("embargo");
      expect(result.train_size_max).toBe(500);
      expect(result.test_size_max).toBe(100);
      expect(result).not.toHaveProperty("gap");
    });

    it("group_time_series includes gap, train/test size_max", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "group_time_series",
        folds: 4,
        timeCol: "date",
        groupCol: "region",
        gap: 1,
        trainSizeMax: 800,
        testSizeMax: undefined,
      };
      const result = buildSplitConfig(cv);
      expect(result.method).toBe("group_time_series");
      expect(result.gap).toBe(1);
      expect(result.train_size_max).toBe(800);
      expect(result).not.toHaveProperty("test_size_max");
    });
  });

  describe("blocked_group_kfold", () => {
    // Issue #278: BlockedGroupKFoldConfig requires nested `blocks` and
    // `groups` sub-objects (BlocksConfig + GroupCVConfig in
    // lizyml.config.schema). Flat `mode`/`train_window` at the split
    // level are rejected by `extra="forbid"`.
    it("nests block-axis fields under split.blocks (not flat)", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "blocked_group_kfold",
        folds: 5,
        timeCol: "date",
        groupCol: "entity",
        minTrainRows: 100,
        minValidRows: 50,
      };
      const blocked: BlockedGroupKFoldState = {
        cutoffs: ["2023-01", "2023-06"],
        blockMode: "sliding",
        trainWindow: 3,
        stratify: "on",
      };
      const result = buildSplitConfig(cv, blocked);
      expect(result.method).toBe("blocked_group_kfold");
      expect(result.blocks).toBeDefined();
      expect(result.blocks).toMatchObject({
        col: "date",
        cutoffs: ["2023-01", "2023-06"],
        mode: "sliding",
        train_window: 3,
      });
      // Flat fields must NOT exist at the split level.
      expect(result).not.toHaveProperty("mode");
      expect(result).not.toHaveProperty("train_window");
      expect(result).not.toHaveProperty("cutoffs");
    });

    it("nests group-axis fields under split.groups (not flat)", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "blocked_group_kfold",
        folds: 4,
        timeCol: "period",
        groupCol: "entity",
      };
      const blocked: BlockedGroupKFoldState = {
        ...INITIAL_BLOCKED_STATE,
        cutoffs: ["2024-01"],
        stratify: "on",
      };
      const result = buildSplitConfig(cv, blocked);
      expect(result.groups).toBeDefined();
      expect(result.groups).toMatchObject({
        col: "entity",
        n_splits: 4,
        stratify: true,
      });
      // No flat group fields.
      expect(result).not.toHaveProperty("stratify");
      expect(result).not.toHaveProperty("group_col");
    });

    it("sets groups.stratify=false when blocked.stratify=off", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "blocked_group_kfold",
        folds: 4,
        timeCol: "date",
        groupCol: "entity",
      };
      const blocked: BlockedGroupKFoldState = {
        ...INITIAL_BLOCKED_STATE,
        cutoffs: ["2023-01"],
        stratify: "off",
      };
      const result = buildSplitConfig(cv, blocked);
      expect((result.groups as Record<string, unknown>).stratify).toBe(false);
    });

    it('sets groups.stratify="auto" when blocked.stratify=auto', () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "blocked_group_kfold",
        folds: 4,
        timeCol: "date",
        groupCol: "entity",
      };
      const blocked: BlockedGroupKFoldState = {
        ...INITIAL_BLOCKED_STATE,
        cutoffs: ["2023-01"],
        stratify: "auto",
      };
      const result = buildSplitConfig(cv, blocked);
      expect((result.groups as Record<string, unknown>).stratify).toBe("auto");
    });

    it("includes min_train_rows and min_valid_rows at the split top level", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "blocked_group_kfold",
        folds: 5,
        timeCol: "date",
        groupCol: "entity",
        minTrainRows: 100,
        minValidRows: 50,
      };
      const result = buildSplitConfig(cv);
      expect(result.min_train_rows).toBe(100);
      expect(result.min_valid_rows).toBe(50);
    });

    it("omits n_splits at split level (BlockedGroupKFoldConfig has no top-level n_splits)", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "blocked_group_kfold",
        folds: 3,
        timeCol: "date",
        groupCol: "entity",
      };
      const result = buildSplitConfig(cv);
      expect(result).not.toHaveProperty("n_splits");
    });

    it("omits cutoffs from blocks when blocked.cutoffs is empty", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "blocked_group_kfold",
        folds: 4,
        timeCol: "date",
        groupCol: "entity",
      };
      const blocked: BlockedGroupKFoldState = {
        ...INITIAL_BLOCKED_STATE,
        cutoffs: [],
      };
      const result = buildSplitConfig(cv, blocked);
      const blocks = result.blocks as Record<string, unknown>;
      // BlocksConfig requires cutoffs (min_length=1) — so when the user
      // hasn't picked any, we must omit `blocks` entirely so the user sees
      // a clear validation error rather than a confusing "min_length=1"
      // trap. Same shape as the rest of the optional emission.
      expect(blocks).toBeUndefined();
    });

    it("ignores blocked state for non-blocked strategies", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "kfold",
        folds: 5,
        randomState: 42,
        shuffle: true,
      };
      const blocked: BlockedGroupKFoldState = {
        cutoffs: ["2023-01"],
        blockMode: "sliding",
        trainWindow: 3,
        stratify: "on",
      };
      const result = buildSplitConfig(cv, blocked);
      expect(result).not.toHaveProperty("blocks");
      expect(result).not.toHaveProperty("groups");
    });

    it("omits blocks/groups when timeCol/groupCol are not set (so the user sees clear errors)", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "blocked_group_kfold",
        folds: 4,
        timeCol: null,
        groupCol: null,
      };
      const result = buildSplitConfig(cv);
      // Without col values, BlocksConfig / GroupCVConfig would fail to
      // construct anyway. Emitting nothing keeps the rejection cleanly
      // localised to "blocks: Field required" / "groups: Field required".
      expect(result).not.toHaveProperty("blocks");
      expect(result).not.toHaveProperty("groups");
    });
  });

  describe("unknown strategy", () => {
    it("falls back to folds-only output", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "custom_splitter",
        folds: 7,
      };
      const result = buildSplitConfig(cv);
      expect(result).toEqual({
        method: "custom_splitter",
        n_splits: 7,
      });
    });
  });

  it("omits random_state when undefined", () => {
    const cv: CvState = {
      ...INITIAL_CV_STATE,
      strategy: "kfold",
      randomState: undefined,
    };
    const result = buildSplitConfig(cv);
    expect(result).not.toHaveProperty("random_state");
  });

  describe("fields parameter (H-0076 SSOT)", () => {
    it("without fields falls back to full conditional-field set", () => {
      // Before H-0076 buildSplitConfig had no fields param. The
      // fallback path must keep emitting every conditional field that
      // the CvState supplies — used while ``uiSchema`` has not loaded
      // yet or for integration paths that bypass the store.
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "kfold",
        folds: 5,
        randomState: 42,
        shuffle: true,
      };
      const result = buildSplitConfig(cv);
      expect(result).toMatchObject({
        method: "kfold",
        n_splits: 5,
        random_state: 42,
        shuffle: true,
      });
    });

    it("with fields honours SSOT allow-list", () => {
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "time_series",
        folds: 4,
        timeCol: "date",
        gap: 2,
        trainSizeMax: 500,
        testSizeMax: 100,
      };
      const fields = CV_STRATEGY_FIELDS.time_series;
      const result = buildSplitConfig(cv, undefined, fields);
      expect(result).toEqual({
        method: "time_series",
        n_splits: 4,
        gap: 2,
        train_size_max: 500,
        test_size_max: 100,
      });
    });

    it("skips fields that SSOT does not list even if CvState provides values", () => {
      // SSOT says only n_splits; the purge_gap value is discarded.
      const cv: CvState = {
        ...INITIAL_CV_STATE,
        strategy: "purged_time_series",
        folds: 3,
        purgeGap: 99,
      };
      const result = buildSplitConfig(cv, undefined, ["n_splits"]);
      expect(result).toEqual({
        method: "purged_time_series",
        n_splits: 3,
      });
      expect(result).not.toHaveProperty("purge_gap");
    });
  });
});

// ---------------------------------------------------------------------------
// applyCvDataFields
// ---------------------------------------------------------------------------
describe("applyCvDataFields", () => {
  it("injects group_col for group_kfold", () => {
    const data = { path: "/data.csv", target: "y" };
    const cv: CvState = {
      ...INITIAL_CV_STATE,
      strategy: "group_kfold",
      groupCol: "user_id",
    };
    const result = applyCvDataFields(data, cv);
    expect(result.group_col).toBe("user_id");
    expect(result.path).toBe("/data.csv");
  });

  it("injects time_col for time_series", () => {
    const data = { path: "/data.csv" };
    const cv: CvState = {
      ...INITIAL_CV_STATE,
      strategy: "time_series",
      timeCol: "date",
    };
    const result = applyCvDataFields(data, cv);
    expect(result.time_col).toBe("date");
    expect(result).not.toHaveProperty("group_col");
  });

  it("injects both group_col and time_col for group_time_series", () => {
    const data = {};
    const cv: CvState = {
      ...INITIAL_CV_STATE,
      strategy: "group_time_series",
      groupCol: "region",
      timeCol: "date",
    };
    const result = applyCvDataFields(data, cv);
    expect(result.group_col).toBe("region");
    expect(result.time_col).toBe("date");
  });

  it("does not inject group_col when null", () => {
    const data = { path: "/data.csv" };
    const cv: CvState = {
      ...INITIAL_CV_STATE,
      strategy: "group_kfold",
      groupCol: null,
    };
    const result = applyCvDataFields(data, cv);
    expect(result).not.toHaveProperty("group_col");
  });

  it("does not inject time_col when null", () => {
    const data = {};
    const cv: CvState = {
      ...INITIAL_CV_STATE,
      strategy: "time_series",
      timeCol: null,
    };
    const result = applyCvDataFields(data, cv);
    expect(result).not.toHaveProperty("time_col");
  });

  it("does not inject fields for strategies that do not use them", () => {
    const data = { path: "/data.csv" };
    const cv: CvState = {
      ...INITIAL_CV_STATE,
      strategy: "stratified_kfold",
      groupCol: "should_be_ignored",
      timeCol: "also_ignored",
    };
    const result = applyCvDataFields(data, cv);
    expect(result).not.toHaveProperty("group_col");
    expect(result).not.toHaveProperty("time_col");
  });

  it("does not mutate the original data object", () => {
    const data = { path: "/data.csv" };
    const cv: CvState = {
      ...INITIAL_CV_STATE,
      strategy: "group_kfold",
      groupCol: "user_id",
    };
    const result = applyCvDataFields(data, cv);
    expect(data).not.toHaveProperty("group_col");
    expect(result.group_col).toBe("user_id");
  });

  it("handles unknown strategy without injecting fields (fallback map)", () => {
    // Fallback mode (fields undefined) + unknown strategy → resolveFields
    // returns ["n_splits"] so neither group_col nor time_col is
    // injected. This matches the legacy behaviour for safety.
    const data = { path: "/data.csv" };
    const cv: CvState = {
      ...INITIAL_CV_STATE,
      strategy: "unknown",
      groupCol: "g",
      timeCol: "t",
    };
    const result = applyCvDataFields(data, cv);
    expect(result).not.toHaveProperty("group_col");
    expect(result).not.toHaveProperty("time_col");
  });

  it("with fields honours SSOT allow-list for data injection", () => {
    const data = { path: "/data.csv" };
    const cv: CvState = {
      ...INITIAL_CV_STATE,
      strategy: "time_series",
      timeCol: "date",
      groupCol: "should_be_ignored",
    };
    const result = applyCvDataFields(data, cv, CV_STRATEGY_FIELDS.time_series);
    expect(result.time_col).toBe("date");
    expect(result).not.toHaveProperty("group_col");
  });

  it("does NOT inject blocks_col/groups_col into data for blocked_group_kfold (Issue #278)", () => {
    // Issue #278: BlockedGroupKFoldConfig owns the col names inside
    // split.blocks.col and split.groups.col, not at the data level.
    // applyCvDataFields must therefore leave the data object untouched
    // for this strategy — buildSplitConfig is the single source of
    // truth for the blocks/groups fields.
    const data = { path: "/data.csv", target: "y" };
    const cv: CvState = {
      ...INITIAL_CV_STATE,
      strategy: "blocked_group_kfold",
      timeCol: "period",
      groupCol: "entity",
    };
    const result = applyCvDataFields(data, cv);
    expect(result).not.toHaveProperty("blocks_col");
    expect(result).not.toHaveProperty("groups_col");
    expect(result).not.toHaveProperty("time_col");
    expect(result).not.toHaveProperty("group_col");
    // data passes through unchanged
    expect(result).toEqual(data);
  });

  it("does not mutate data when timeCol/groupCol are null for blocked_group_kfold", () => {
    const data = { path: "/data.csv" };
    const cv: CvState = {
      ...INITIAL_CV_STATE,
      strategy: "blocked_group_kfold",
      timeCol: null,
      groupCol: null,
    };
    const result = applyCvDataFields(data, cv);
    expect(result).toEqual(data);
  });
});

// ---------------------------------------------------------------------------
// P-0116 child 3b: a legacy embargo is folded into purge_gap on read
// ---------------------------------------------------------------------------
describe("parseSplitToCv", () => {
  it("reads the splits of a blocked split from its groups (P-0129)", () => {
    expect(
      parseSplitToCv({
        method: "blocked_group_kfold",
        groups: { col: "g", n_splits: 4 },
      }).folds,
    ).toBe(4);
  });
});

describe("parseSplitToCv embargo folding", () => {
  it("adds a legacy embargo to purge_gap (3 + 2 = 5)", () => {
    const out = parseSplitToCv({
      method: "purged_time_series",
      purge_gap: 3,
      embargo: 2,
    });
    expect(out.purgeGap).toBe(5);
    expect(out.mergedEmbargo).toBe(2);
    expect(out).not.toHaveProperty("embargo");
  });

  it("uses embargo alone as purge_gap when purge_gap is absent", () => {
    const out = parseSplitToCv({ method: "purged_time_series", embargo: 2 });
    expect(out.purgeGap).toBe(2);
    expect(out.mergedEmbargo).toBe(2);
  });

  it("leaves purge_gap untouched when neither purge_gap nor embargo is a number", () => {
    const out = parseSplitToCv({
      method: "purged_time_series",
      purge_gap: "3",
      embargo: null,
    });
    expect(out).not.toHaveProperty("purgeGap");
    expect(out).not.toHaveProperty("mergedEmbargo");
  });

  it("reads purge_gap as-is and sets no hint when there is no embargo", () => {
    const out = parseSplitToCv({ method: "purged_time_series", purge_gap: 4 });
    expect(out.purgeGap).toBe(4);
    expect(out).not.toHaveProperty("mergedEmbargo");
  });

  it("sets no hint for a zero embargo but keeps purge_gap", () => {
    const out = parseSplitToCv({
      method: "purged_time_series",
      purge_gap: 4,
      embargo: 0,
    });
    expect(out.purgeGap).toBe(4);
    expect(out).not.toHaveProperty("mergedEmbargo");
    expect(out.legacyEmbargo).toBeUndefined();
  });

  it("is idempotent once the folded value has been written back without embargo", () => {
    const first = parseSplitToCv({
      method: "purged_time_series",
      purge_gap: 3,
      embargo: 2,
    });
    const written = buildSplitConfig({
      ...INITIAL_CV_STATE,
      strategy: "purged_time_series",
      ...first,
    });
    const second = parseSplitToCv(written);
    expect(second.purgeGap).toBe(5);
    expect(second).not.toHaveProperty("mergedEmbargo");
  });

  it("buildSplitConfig never emits embargo even when the schema lists it", () => {
    const cv: CvState = {
      ...INITIAL_CV_STATE,
      strategy: "purged_time_series",
      purgeGap: 5,
      mergedEmbargo: 2,
    };
    const result = buildSplitConfig(cv, undefined, [
      "n_splits",
      "purge_gap",
      "embargo",
    ]);
    expect(result).not.toHaveProperty("embargo");
    expect(result.purge_gap).toBe(5);
  });

  it("resetCvState clears the transient merged-embargo hint", () => {
    expect(resetCvState("purged_time_series").mergedEmbargo).toBeUndefined();
  });

  it("FALLBACK_CV_STRATEGY_FIELDS.purged_time_series no longer lists embargo", () => {
    expect(FALLBACK_CV_STRATEGY_FIELDS.purged_time_series).not.toContain(
      "embargo",
    );
  });
});

// ---------------------------------------------------------------------------
// P-0116 child 3b: the fold predicate is child 3a's merge_embargo_into_purge_gap
// predicate (tests/test_p0116_d5_backend.py), so the UI shows the gap lizyml
// runs with. A form outside it carries `embargo` verbatim, never folded and
// never dropped, so a config lizyml refuses stays refused (DC1).
// ---------------------------------------------------------------------------
describe("parseSplitToCv fold predicate mirrors the backend", () => {
  const PURGED = "purged_time_series";
  const notFolded: Array<[string, Record<string, unknown>]> = [
    ["another method", { method: "time_series", purge_gap: 2, embargo: 3 }],
    ["a gap alias", { method: PURGED, gap: 1, purge_gap: 2, embargo: 3 }],
    ["an embargo_pct alias", { method: PURGED, embargo_pct: 0.1, embargo: 3 }],
    ["a purge_window alias", { method: PURGED, purge_window: 2, embargo: 3 }],
    ["a null embargo", { method: PURGED, purge_gap: 2, embargo: null }],
    ["a negative embargo", { method: PURGED, purge_gap: 2, embargo: -1 }],
    ["a fractional embargo", { method: PURGED, purge_gap: 2, embargo: 1.5 }],
    ["a boolean embargo", { method: PURGED, purge_gap: 2, embargo: true }],
    ["a string embargo", { method: PURGED, purge_gap: 2, embargo: "3" }],
    ["a negative purge_gap", { method: PURGED, purge_gap: -2, embargo: 3 }],
    ["a fractional purge_gap", { method: PURGED, purge_gap: 2.5, embargo: 3 }],
    ["a null purge_gap", { method: PURGED, purge_gap: null, embargo: 3 }],
  ];

  it.each(notFolded)("does not fold %s", (_label, split) => {
    const out = parseSplitToCv(split);
    expect(out).not.toHaveProperty("mergedEmbargo");
    if (typeof split.purge_gap === "number") {
      expect(out.purgeGap).toBe(split.purge_gap);
    } else {
      expect(out).not.toHaveProperty("purgeGap");
    }
  });

  // The carry keeps embargo's own value. The rest of the written split is
  // what the editor can represent, exactly as before this PR: an alias
  // (gap / embargo_pct / purge_window) is not written, and a purge_gap that
  // is not a number is replaced by the editor's current value (here the
  // initial 0). The whole split is pinned so that boundary stays visible.
  it.each(notFolded.filter(([, split]) => split.method === PURGED))(
    "carries embargo's value for %s; the rest is what the editor represents",
    (_label, split) => {
      const out = parseSplitToCv(split);
      expect(out.legacyEmbargo).toBe(split.embargo);
      const written = buildSplitConfig({
        ...INITIAL_CV_STATE,
        strategy: PURGED,
        ...out,
      });
      expect(written).toEqual({
        method: PURGED,
        n_splits: INITIAL_CV_STATE.folds,
        purge_gap:
          typeof split.purge_gap === "number"
            ? split.purge_gap
            : INITIAL_CV_STATE.purgeGap,
        embargo: split.embargo,
      });
    },
  );

  // JSON.parse cannot tell 3.0 from 3, so an integral float folds here while
  // the backend's isinstance(int) check forwards it unfolded. lizyml's
  // pydantic coerces 3.0 to 3, so the gap lizyml runs with is the same.
  it("folds an integral float like an integer (same effective gap)", () => {
    const out = parseSplitToCv(
      JSON.parse('{"method":"purged_time_series","purge_gap":2,"embargo":3.0}'),
    );
    expect(out.purgeGap).toBe(5);
    expect(out.legacyEmbargo).toBeUndefined();
  });

  it("does not carry embargo for another method (unchanged from before)", () => {
    const out = parseSplitToCv({
      method: "time_series",
      purge_gap: 2,
      embargo: 3,
    });
    expect(out).not.toHaveProperty("legacyEmbargo");
  });

  it("folds the plain form with purge_gap absent (counts as 0)", () => {
    const out = parseSplitToCv({ method: PURGED, embargo: 3 });
    expect(out.purgeGap).toBe(3);
    expect(out.mergedEmbargo).toBe(3);
    expect(out.legacyEmbargo).toBeUndefined();
  });

  it("clears a carried embargo when the cache no longer holds one", () => {
    const out = parseSplitToCv({ method: PURGED, purge_gap: 2 });
    expect(out).toHaveProperty("legacyEmbargo", undefined);
  });

  it("emits a carried embargo only for purged_time_series", () => {
    const written = buildSplitConfig({
      ...INITIAL_CV_STATE,
      strategy: "time_series",
      legacyEmbargo: -1,
    });
    expect(written).not.toHaveProperty("embargo");
  });

  it("resetCvState drops a carried embargo", () => {
    expect(resetCvState(PURGED).legacyEmbargo).toBeUndefined();
  });
});

// ---------------------------------------------------------------------------
// P-0116 child 3b: stratified strategies are an exact-member set
// ---------------------------------------------------------------------------
describe("STRATIFIED_CV_STRATEGIES", () => {
  it("contains exactly stratified_kfold and stratified_group_kfold", () => {
    expect([...STRATIFIED_CV_STRATEGIES].sort()).toEqual([
      "stratified_group_kfold",
      "stratified_kfold",
    ]);
  });

  it("does not match by prefix", () => {
    expect(STRATIFIED_CV_STRATEGIES.has("stratified_future_thing")).toBe(false);
    expect(STRATIFIED_CV_STRATEGIES.has("kfold")).toBe(false);
  });
});

// ---------------------------------------------------------------------------
// P-0116 child 5b: split.random_state is unset by default
// ---------------------------------------------------------------------------
describe("random_state seed default (P-0116 child 5b)", () => {
  it("has no randomState in the initial CV state", () => {
    expect(INITIAL_CV_STATE.randomState).toBeUndefined();
    expect(resetCvState("kfold").randomState).toBeUndefined();
  });

  it.each(["kfold", "stratified_kfold"])(
    "buildSplitConfig writes no random_state by default for %s",
    (strategy) => {
      const cv = resetCvState(strategy);
      const result = buildSplitConfig(
        cv,
        undefined,
        CV_STRATEGY_FIELDS[strategy],
      );
      expect(result).not.toHaveProperty("random_state");
    },
  );

  it("buildSplitConfig writes random_state 7 once it is set", () => {
    const cv: CvState = { ...resetCvState("kfold"), randomState: 7 };
    const result = buildSplitConfig(cv, undefined, CV_STRATEGY_FIELDS.kfold);
    expect(result.random_state).toBe(7);
  });

  it("parseSplitToCv clears randomState when the split has a method but no seed", () => {
    const out = parseSplitToCv({ method: "kfold", n_splits: 5 });
    expect(out).toHaveProperty("randomState", undefined);
  });

  it("parseSplitToCv reads an explicit seed", () => {
    const out = parseSplitToCv({ method: "kfold", random_state: 7 });
    expect(out.randomState).toBe(7);
  });

  it("parseSplitToCv leaves randomState alone when the split has no method", () => {
    const out = parseSplitToCv({ n_splits: 5 });
    expect(out).not.toHaveProperty("randomState");
  });
});
