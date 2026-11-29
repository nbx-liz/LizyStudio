/**
 * Owner ruling #734 comment 7250476631 (P-0122): the Re-tune fields write
 * only values the Tune worker accepts, and say so in the field otherwise.
 *
 * - n_rounds: an integer from 1 to 10.
 * - boundary_threshold: 0 < value < 0.5 (config_compat.parse_re_tune).
 *
 * Out-of-range or fractional input is not written (no silent clamp); it
 * stays as typed and the field shows an accessible error (aria-invalid and
 * an aria-describedby message). A stored out-of-range value (a preset or an
 * import) shows the same error as soon as it is displayed, also after the
 * Switch is turned off and on again, and is not rewritten.
 *
 * The matrix: field (n_rounds, threshold) x source (typed, loaded, toggled)
 * x value (valid, boundary, out of range, fractional).
 */

import { act, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { Accordion } from "@/components/ui/accordion";
import { RetuneSettingsSection } from "./RetuneSettingsSection";

type Config = Record<string, unknown>;
type ReTune = {
  n_rounds?: number;
  boundary_threshold?: number;
  expand_boundary?: boolean;
};

const FIELDS = {
  n_rounds: { label: /number of rounds/i },
  boundary_threshold: { label: /boundary threshold/i },
} as const;
type Field = keyof typeof FIELDS;

/** Renders the section over a config the writes feed back into. */
function renderLive(reTune: ReTune) {
  const writes: Config[] = [];
  function Host() {
    const [config, setConfig] = useState<Config>({
      tuning: { re_tune: reTune },
    });
    return (
      <Accordion type="multiple" defaultValue={["retune"]}>
        <RetuneSettingsSection
          config={config}
          onChange={(next) => {
            writes.push(next);
            setConfig(next);
          }}
        />
      </Accordion>
    );
  }
  render(<Host />);
  return { writes };
}

function written(writes: Config[], field: Field): unknown[] {
  return writes.map(
    (w) =>
      (w.tuning as { re_tune: ReTune | null }).re_tune?.[field as keyof ReTune],
  );
}

function input(field: Field): HTMLInputElement {
  return screen.getByLabelText(FIELDS[field].label) as HTMLInputElement;
}

function expectFieldError(field: Field) {
  const el = input(field);
  expect(el).toHaveAttribute("aria-invalid", "true");
  const ids = (el.getAttribute("aria-describedby") ?? "").split(" ");
  const messages = ids
    .map((id) => document.getElementById(id))
    .filter((m): m is HTMLElement => m?.getAttribute("role") === "alert");
  expect(messages).toHaveLength(1);
  expect(messages[0].textContent?.length ?? 0).toBeGreaterThan(0);
}

function expectNoFieldError(field: Field) {
  expect(input(field)).not.toHaveAttribute("aria-invalid", "true");
}

function type(field: Field, ...texts: string[]) {
  for (const text of texts) {
    fireEvent.change(input(field), { target: { value: text } });
  }
  fireEvent.blur(input(field));
}

const BASE: ReTune = { n_rounds: 3, boundary_threshold: 0.05 };

// [field, typed text, written value or null when not written]
const TYPED: [Field, string, number | null][] = [
  // valid
  ["n_rounds", "5", 5],
  ["boundary_threshold", "0.25", 0.25],
  ["boundary_threshold", "0.001", 0.001],
  // boundary
  ["n_rounds", "10", 10],
  ["n_rounds", "2", 2],
  ["boundary_threshold", "0.49", 0.49],
  ["boundary_threshold", "0", null],
  ["boundary_threshold", "0.5", null],
  // out of range
  ["n_rounds", "11", null],
  ["n_rounds", "0", null],
  ["n_rounds", "-2", null],
  ["n_rounds", "", null],
  ["boundary_threshold", "-0.1", null],
  ["boundary_threshold", "0.99", null],
  ["boundary_threshold", "", null],
  // fractional
  ["n_rounds", "2.5", null],
  ["n_rounds", "9.99", null],
];

describe("typed", () => {
  it.each(TYPED)("%s typed %j writes %j", (field, text, expected) => {
    const { writes } = renderLive(BASE);
    type(field, text);
    if (expected === null) {
      expect(writes).toHaveLength(0);
      expectFieldError(field);
      // The typed text stays.
      expect(input(field).value).toBe(text);
    } else {
      expect(written(writes, field)).toEqual([expected]);
      expectNoFieldError(field);
    }
  });

  it("n_rounds typed 1 (the single-round boundary) is written on blur, not while typing", () => {
    const { writes } = renderLive(BASE);
    fireEvent.change(input("n_rounds"), { target: { value: "1" } });
    expect(writes).toHaveLength(0);
    fireEvent.blur(input("n_rounds"));
    expect(written(writes, "n_rounds")).toEqual([1]);
  });

  it("n_rounds typed 10 key by key writes no transient value", () => {
    const { writes } = renderLive(BASE);
    type("n_rounds", "1", "10");
    expect(written(writes, "n_rounds")).toEqual([10]);
    expectNoFieldError("n_rounds");
  });

  it("boundary_threshold typed 0.2 key by key writes 0.2 once", () => {
    const { writes } = renderLive(BASE);
    type("boundary_threshold", "0", "0.", "0.2");
    expect(written(writes, "boundary_threshold")).toEqual([0.2]);
    expectNoFieldError("boundary_threshold");
  });

  it("an error clears once a valid value is typed", () => {
    const { writes } = renderLive(BASE);
    type("boundary_threshold", "0.7");
    expectFieldError("boundary_threshold");
    type("boundary_threshold", "0.3");
    expect(written(writes, "boundary_threshold")).toEqual([0.3]);
    expectNoFieldError("boundary_threshold");
  });
});

// [field, stored value, shows an error]
const LOADED: [Field, number, boolean][] = [
  ["n_rounds", 4, false],
  ["n_rounds", 10, false],
  ["n_rounds", 11, true],
  ["n_rounds", 2.5, true],
  ["boundary_threshold", 0.05, false],
  ["boundary_threshold", 0.001, false],
  ["boundary_threshold", 0, true],
  ["boundary_threshold", 0.5, true],
  ["boundary_threshold", -0.2, true],
];

describe("loaded", () => {
  it.each(LOADED)(
    "stored %s %j: error %j, nothing rewritten",
    (field, value, error) => {
      const { writes } = renderLive({ ...BASE, [field]: value });
      expect(input(field).value).toBe(String(value));
      if (error) expectFieldError(field);
      else expectNoFieldError(field);
      expect(writes).toHaveLength(0);
    },
  );
});

describe("toggled", () => {
  it.each(LOADED.filter(([, , error]) => error))(
    "stored %s %j: off then on keeps the value and the error",
    (field, value) => {
      const { writes } = renderLive({ ...BASE, [field]: value });
      const toggle = screen.getByRole("switch", {
        name: "Enable Re-tune (multi-round)",
      });
      act(() => {
        fireEvent.click(toggle);
      });
      act(() => {
        fireEvent.click(toggle);
      });
      // OFF writes null, ON writes the same draft back: no silent rewrite.
      expect(writes).toHaveLength(2);
      expect((writes[0].tuning as { re_tune: unknown }).re_tune).toBeNull();
      expect(written(writes, field)[1]).toBe(value);
      expect(input(field).value).toBe(String(value));
      expectFieldError(field);
    },
  );

  it("a typed out-of-range value is not what the Switch writes back", () => {
    const { writes } = renderLive(BASE);
    type("n_rounds", "12");
    const toggle = screen.getByRole("switch", {
      name: "Enable Re-tune (multi-round)",
    });
    act(() => {
      fireEvent.click(toggle);
    });
    act(() => {
      fireEvent.click(toggle);
    });
    expect(written(writes, "n_rounds")).toEqual([undefined, 3]);
  });
});
