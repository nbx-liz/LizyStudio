import { useRef, useState } from "react";
import {
  AccordionContent,
  AccordionItem,
  AccordionTrigger,
} from "@/components/ui/accordion";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  extractTuningField,
  updateTuningField,
} from "@/components/workspace/tune-config-utils";
import type { RetuneConfig } from "./types";

export interface RetuneSettingsSectionProps {
  config: Record<string, unknown>;
  onChange: (config: Record<string, unknown>) => void;
}

// ON-state defaults instantiated when the user flips the Switch ON for the
// first time. `n_rounds=3` matches BLUEPRINT.md section 4.2.2 default and
// P-0104 Wave 2.1; the previous default of 1 was the buggy off-state proxy.
const ON_DEFAULTS: RetuneConfig = {
  n_rounds: 3,
  expand_boundary: true,
  boundary_threshold: 0.05,
};

// Since P-0122 the Re-tune settings reach the Tune job, whose worker
// accepts n_rounds as an integer and boundary_threshold only in the open
// range (0.0, 0.5) (backends/lizyml/config_compat.parse_re_tune). The
// fields write only such values (owner ruling #734 comment 7250476631):
// anything else stays as typed and shows a field error, never clamped.
// Validation of what reaches a job stays in the worker (Decision Q3).
const ROUNDS_MIN = 1;
const ROUNDS_MAX = 10;
const ROUNDS_ERROR = "Must be a whole number from 1 to 10.";
const THRESHOLD_ERROR = "Must be above 0 and below 0.5.";

function isValidRounds(value: unknown): value is number {
  return (
    typeof value === "number" &&
    Number.isInteger(value) &&
    value >= ROUNDS_MIN &&
    value <= ROUNDS_MAX
  );
}

function isValidThreshold(value: unknown): value is number {
  return (
    typeof value === "number" &&
    Number.isFinite(value) &&
    value > 0 &&
    value < 0.5
  );
}

/** A typed number, or null for empty or unreadable text. */
function parseTyped(text: string): number | null {
  if (text.trim() === "") return null;
  const parsed = Number(text);
  return Number.isFinite(parsed) ? parsed : null;
}

// Re-tune is considered active only when the payload exists AND n_rounds > 1.
// Legacy saves carrying `{n_rounds: 1, ...}` are auto-migrated to OFF on read
// per P-0104 Decision (D2 backward-compat / Q-2.1.1 = Option (b)).
function isReTuneActive(raw: unknown): raw is RetuneConfig {
  if (!raw || typeof raw !== "object") return false;
  const obj = raw as Partial<RetuneConfig>;
  return typeof obj.n_rounds === "number" && obj.n_rounds > 1;
}

export function RetuneSettingsSection({
  config,
  onChange,
}: RetuneSettingsSectionProps) {
  const raw = extractTuningField<unknown>(config, "re_tune", null);
  const active = isReTuneActive(raw);

  // Preserves the last ON-state values so toggling OFF -> ON restores the
  // user's edits instead of resetting to defaults (Q-2.1.3 = Option (b)).
  const draftRef = useRef<RetuneConfig>(
    active ? (raw as RetuneConfig) : ON_DEFAULTS,
  );
  if (active) {
    draftRef.current = raw as RetuneConfig;
  }

  const cfg: RetuneConfig = active ? (raw as RetuneConfig) : draftRef.current;

  const writeActive = (next: RetuneConfig) => {
    draftRef.current = next;
    onChange(updateTuningField(config, "re_tune", next));
  };

  // The typed text of a field while it holds input that is not written:
  // an out-of-range value, or an intermediate one ("0", "0.", a pending 1).
  const [roundsText, setRoundsText] = useState<string | null>(null);
  const [thresholdText, setThresholdText] = useState<string | null>(null);

  const handleSwitchChange = (checked: boolean) => {
    setRoundsText(null);
    setThresholdText(null);
    if (checked) {
      writeActive({ ...draftRef.current });
    } else {
      onChange(updateTuningField(config, "re_tune", null));
    }
  };

  // n_rounds 1 is valid but turns Re-tune off, which would unmount the
  // field mid-typing ("1" on the way to "10"), so it is written on blur.
  const handleNRoundsChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const text = e.target.value;
    setRoundsText(text);
    const parsed = parseTyped(text);
    if (isValidRounds(parsed) && parsed > ROUNDS_MIN) {
      writeActive({ ...cfg, n_rounds: parsed });
    }
  };

  const handleNRoundsBlur = () => {
    if (roundsText === null) return;
    const parsed = parseTyped(roundsText);
    if (!isValidRounds(parsed)) return; // keep the text and its error
    setRoundsText(null);
    if (parsed !== cfg.n_rounds) writeActive({ ...cfg, n_rounds: parsed });
  };

  const handleBoundaryThresholdChange = (
    e: React.ChangeEvent<HTMLInputElement>,
  ) => {
    const text = e.target.value;
    setThresholdText(text);
    const parsed = parseTyped(text);
    if (isValidThreshold(parsed)) {
      writeActive({ ...cfg, boundary_threshold: parsed });
    }
  };

  const handleBoundaryThresholdBlur = () => {
    if (thresholdText === null) return;
    // Out-of-range text stays, with its error; valid text was written.
    if (isValidThreshold(parseTyped(thresholdText))) setThresholdText(null);
  };

  // A field shows an error for what it displays: the typed text while
  // there is one, otherwise the stored value (a preset or an import may
  // hold one the worker refuses). An absent stored threshold is not set,
  // not invalid.
  const roundsInvalid =
    roundsText !== null
      ? !isValidRounds(parseTyped(roundsText))
      : !isValidRounds(cfg.n_rounds);
  const thresholdInvalid =
    thresholdText !== null
      ? !isValidThreshold(parseTyped(thresholdText))
      : cfg.boundary_threshold !== undefined &&
        !isValidThreshold(cfg.boundary_threshold);

  const handleExpandBoundaryChange = (checked: boolean | "indeterminate") => {
    if (checked === "indeterminate") return;
    writeActive({ ...cfg, expand_boundary: checked });
  };

  return (
    <AccordionItem value="retune" className="border-b">
      <div className="flex items-center gap-2">
        <AccordionTrigger className="py-1.5 text-sm font-medium hover:bg-muted/50 flex-1">
          Re-tune (multi-round)
        </AccordionTrigger>
        <Switch
          aria-label="Enable Re-tune (multi-round)"
          checked={active}
          onCheckedChange={handleSwitchChange}
          onClick={(e) => e.stopPropagation()}
          className="mr-2"
        />
      </div>
      <AccordionContent>
        {active && (
          <div className="lzs-form space-y-2 pl-[18px] px-1">
            {/* Number of rounds */}
            <div className="space-y-1">
              <Label
                htmlFor="retune-n-rounds"
                className="text-sm text-muted-foreground"
              >
                Number of rounds
              </Label>
              <Input
                id="retune-n-rounds"
                type="number"
                min={ROUNDS_MIN}
                max={ROUNDS_MAX}
                step={1}
                value={roundsText ?? cfg.n_rounds}
                onChange={handleNRoundsChange}
                onBlur={handleNRoundsBlur}
                aria-invalid={roundsInvalid || undefined}
                aria-describedby={
                  roundsInvalid
                    ? "retune-n-rounds-hint retune-n-rounds-error"
                    : "retune-n-rounds-hint"
                }
              />
              {roundsInvalid && (
                <p
                  id="retune-n-rounds-error"
                  className="text-sm text-destructive"
                  role="alert"
                >
                  {ROUNDS_ERROR}
                </p>
              )}
              <p
                id="retune-n-rounds-hint"
                className="text-xs text-muted-foreground"
              >
                Total tuning rounds (2-10 for multi-round; set Switch to OFF for
                a single-round tune).
              </p>
            </div>

            {/* Expand boundary */}
            <div className="space-y-1">
              <div className="flex items-center gap-2">
                <Checkbox
                  id="retune-expand-boundary"
                  checked={cfg.expand_boundary}
                  onCheckedChange={handleExpandBoundaryChange}
                />
                <Label
                  htmlFor="retune-expand-boundary"
                  className="text-sm text-muted-foreground"
                >
                  Expand boundary between rounds
                </Label>
              </div>
              <p className="text-xs text-muted-foreground pl-6">
                Grow the search space when the best value is near an edge.
              </p>
            </div>

            {/* Boundary threshold */}
            <div className="space-y-1">
              <Label
                htmlFor="retune-boundary-threshold"
                className="text-sm text-muted-foreground"
              >
                Boundary threshold
              </Label>
              <Input
                id="retune-boundary-threshold"
                type="number"
                step="any"
                value={thresholdText ?? cfg.boundary_threshold ?? ""}
                onChange={handleBoundaryThresholdChange}
                onBlur={handleBoundaryThresholdBlur}
                aria-invalid={thresholdInvalid || undefined}
                aria-describedby={
                  thresholdInvalid
                    ? "retune-threshold-hint retune-threshold-error"
                    : "retune-threshold-hint"
                }
              />
              {thresholdInvalid && (
                <p
                  id="retune-threshold-error"
                  className="text-sm text-destructive"
                  role="alert"
                >
                  {THRESHOLD_ERROR}
                </p>
              )}
              <p
                id="retune-threshold-hint"
                className="text-xs text-muted-foreground"
              >
                Relative distance from edge that triggers expansion (greater
                than 0 and less than 0.5).
              </p>
            </div>
          </div>
        )}
      </AccordionContent>
    </AccordionItem>
  );
}
