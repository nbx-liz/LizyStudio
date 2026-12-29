import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Accordion } from "@/components/ui/accordion";
import { RetuneSettingsSection } from "./RetuneSettingsSection";

function renderWithAccordion(
  config: Record<string, unknown>,
  onChange: (config: Record<string, unknown>) => void,
) {
  return render(
    <Accordion type="multiple" defaultValue={["retune"]}>
      <RetuneSettingsSection config={config} onChange={onChange} />
    </Accordion>,
  );
}

describe("RetuneSettingsSection", () => {
  describe("read: Switch state derived from tuning.re_tune", () => {
    it("renders Switch OFF and hides sub-inputs when tuning.re_tune is absent", () => {
      renderWithAccordion({}, vi.fn());
      const sw = screen.getByRole("switch", {
        name: /enable re-tune/i,
      }) as HTMLButtonElement;
      expect(sw.getAttribute("aria-checked")).toBe("false");
      expect(screen.queryByLabelText(/number of rounds/i)).toBeNull();
      expect(screen.queryByLabelText(/boundary threshold/i)).toBeNull();
    });

    it("renders Switch OFF and hides sub-inputs when tuning.re_tune is null", () => {
      renderWithAccordion({ tuning: { re_tune: null } }, vi.fn());
      const sw = screen.getByRole("switch", {
        name: /enable re-tune/i,
      }) as HTMLButtonElement;
      expect(sw.getAttribute("aria-checked")).toBe("false");
      expect(screen.queryByLabelText(/number of rounds/i)).toBeNull();
    });

    it("auto-migrates legacy {n_rounds:1, ...} to Switch OFF (D2 backward-compat)", () => {
      // Pre-Wave-2.1 the UI saved the buggy off-state as a populated object
      // with n_rounds=1. The new contract treats this as OFF on read and
      // will write null on the next save.
      const config = {
        tuning: {
          re_tune: {
            n_rounds: 1,
            expand_boundary: true,
            boundary_threshold: 0.05,
          },
        },
      };
      renderWithAccordion(config, vi.fn());
      const sw = screen.getByRole("switch", {
        name: /enable re-tune/i,
      }) as HTMLButtonElement;
      expect(sw.getAttribute("aria-checked")).toBe("false");
      expect(screen.queryByLabelText(/number of rounds/i)).toBeNull();
    });

    it("renders Switch ON and shows sub-inputs when n_rounds > 1", () => {
      const config = {
        tuning: {
          re_tune: {
            n_rounds: 4,
            expand_boundary: false,
            boundary_threshold: 0.2,
          },
        },
      };
      renderWithAccordion(config, vi.fn());
      const sw = screen.getByRole("switch", {
        name: /enable re-tune/i,
      }) as HTMLButtonElement;
      expect(sw.getAttribute("aria-checked")).toBe("true");
      expect(
        (screen.getByLabelText(/number of rounds/i) as HTMLInputElement).value,
      ).toBe("4");
      expect(
        (screen.getByLabelText(/boundary threshold/i) as HTMLInputElement)
          .value,
      ).toBe("0.2");
    });
  });

  describe("write: Switch toggling drives the wire payload", () => {
    it("writes tuning.re_tune = null when toggled OFF", () => {
      const onChange = vi.fn();
      const config = {
        tuning: {
          re_tune: {
            n_rounds: 3,
            expand_boundary: true,
            boundary_threshold: 0.05,
          },
        },
      };
      renderWithAccordion(config, onChange);
      const sw = screen.getByRole("switch", { name: /enable re-tune/i });
      fireEvent.click(sw);
      expect(onChange).toHaveBeenCalledTimes(1);
      const patched = onChange.mock.calls[0][0] as {
        tuning: { re_tune: unknown };
      };
      expect(patched.tuning.re_tune).toBeNull();
    });

    it("writes ON_DEFAULTS {n_rounds:3, ...} when toggled from absent to ON", () => {
      const onChange = vi.fn();
      renderWithAccordion({}, onChange);
      const sw = screen.getByRole("switch", { name: /enable re-tune/i });
      fireEvent.click(sw);
      expect(onChange).toHaveBeenCalledTimes(1);
      const patched = onChange.mock.calls[0][0] as {
        tuning: {
          re_tune: {
            n_rounds: number;
            expand_boundary: boolean;
            boundary_threshold: number;
          };
        };
      };
      expect(patched.tuning.re_tune).toEqual({
        n_rounds: 3,
        expand_boundary: true,
        boundary_threshold: 0.05,
      });
    });

    it("writes ON_DEFAULTS when toggled from legacy {n_rounds:1, ...} to ON", () => {
      // Auto-migrated legacy payload is treated as OFF; toggling ON starts
      // fresh from ON_DEFAULTS rather than restoring the legacy n_rounds=1.
      const onChange = vi.fn();
      const config = {
        tuning: {
          re_tune: {
            n_rounds: 1,
            expand_boundary: false,
            boundary_threshold: 0.1,
          },
        },
      };
      renderWithAccordion(config, onChange);
      const sw = screen.getByRole("switch", { name: /enable re-tune/i });
      fireEvent.click(sw);
      const patched = onChange.mock.calls[0][0] as {
        tuning: {
          re_tune: {
            n_rounds: number;
            expand_boundary: boolean;
            boundary_threshold: number;
          };
        };
      };
      expect(patched.tuning.re_tune.n_rounds).toBe(3);
    });
  });

  describe("edits while ON", () => {
    it("writes n_rounds via onChange patched into tuning.re_tune", () => {
      const onChange = vi.fn();
      const config = {
        tuning: { re_tune: { n_rounds: 3 } },
      };
      renderWithAccordion(config, onChange);
      fireEvent.change(screen.getByLabelText(/number of rounds/i), {
        target: { value: "5" },
      });
      expect(onChange).toHaveBeenCalledTimes(1);
      const patched = onChange.mock.calls[0][0] as {
        tuning: { re_tune: { n_rounds: number } };
      };
      expect(patched.tuning.re_tune.n_rounds).toBe(5);
    });

    it("clamps n_rounds to [1, 10]", () => {
      const onChange = vi.fn();
      const config = { tuning: { re_tune: { n_rounds: 3 } } };
      renderWithAccordion(config, onChange);
      fireEvent.change(screen.getByLabelText(/number of rounds/i), {
        target: { value: "999" },
      });
      const patched = onChange.mock.calls[0][0] as {
        tuning: { re_tune: { n_rounds: number } };
      };
      expect(patched.tuning.re_tune.n_rounds).toBe(10);
    });

    it("clamps boundary_threshold to [0, 0.49]", () => {
      const onChange = vi.fn();
      renderWithAccordion({ tuning: { re_tune: { n_rounds: 2 } } }, onChange);
      fireEvent.change(screen.getByLabelText(/boundary threshold/i), {
        target: { value: "0.99" },
      });
      const patched = onChange.mock.calls[0][0] as {
        tuning: { re_tune: { boundary_threshold: number } };
      };
      expect(patched.tuning.re_tune.boundary_threshold).toBe(0.49);
    });

    it("toggles expand_boundary via checkbox click", () => {
      const onChange = vi.fn();
      const config = {
        tuning: { re_tune: { n_rounds: 3, expand_boundary: true } },
      };
      renderWithAccordion(config, onChange);
      const checkbox = screen.getByLabelText(
        /expand boundary between rounds/i,
      ) as HTMLButtonElement;
      fireEvent.click(checkbox);
      expect(onChange).toHaveBeenCalledTimes(1);
      const patched = onChange.mock.calls[0][0] as {
        tuning: { re_tune: { expand_boundary: boolean } };
      };
      expect(patched.tuning.re_tune.expand_boundary).toBe(false);
    });

    it("preserves other tuning fields when writing re_tune", () => {
      const onChange = vi.fn();
      const config = {
        tuning: {
          optuna: { params: { n_trials: 100 } },
          evaluation: { metrics: ["auc"] },
          re_tune: { n_rounds: 3 },
        },
      };
      renderWithAccordion(config, onChange);
      fireEvent.change(screen.getByLabelText(/number of rounds/i), {
        target: { value: "5" },
      });
      const patched = onChange.mock.calls[0][0] as {
        tuning: {
          optuna: { params: { n_trials: number } };
          evaluation: { metrics: string[] };
          re_tune: { n_rounds: number };
        };
      };
      expect(patched.tuning.optuna.params.n_trials).toBe(100);
      expect(patched.tuning.evaluation.metrics).toEqual(["auc"]);
      expect(patched.tuning.re_tune.n_rounds).toBe(5);
    });
  });
});

describe("stored Re-tune settings", () => {
  const toggle = () =>
    screen.getByRole("switch", { name: "Enable Re-tune (multi-round)" });
  const storedMessage = (rounds: number | null) =>
    `Stored number of rounds ${JSON.stringify(rounds)} cannot be used: it must be a whole number from 1 to 20.`;

  it.each([
    { rounds: 0, checked: false },
    { rounds: 1.5, checked: true },
    { rounds: 21, checked: true },
    { rounds: null, checked: false },
  ])("shows unusable rounds ($rounds) while closed", ({ rounds, checked }) => {
    render(
      <Accordion type="multiple">
        <RetuneSettingsSection
          config={{ tuning: { re_tune: { n_rounds: rounds } } }}
          onChange={vi.fn()}
        />
      </Accordion>,
    );
    expect(
      screen.getByRole("button", { name: "Re-tune (multi-round)" }),
    ).toHaveAttribute("aria-expanded", "false");
    expect(toggle()).toHaveAttribute("aria-checked", String(checked));
    expect(screen.getByText(storedMessage(rounds))).toBeVisible();
  });

  it.each([undefined, 1, 2, 20])("shows no notice for rounds %s", (rounds) => {
    const re_tune = rounds === undefined ? {} : { n_rounds: rounds };
    renderWithAccordion({ tuning: { re_tune } }, vi.fn());
    expect(screen.queryByText(/Stored number of rounds/)).toBeNull();
  });

  it("starts with defaults when enabled from zero rounds", () => {
    const onChange = vi.fn<(config: Record<string, unknown>) => void>();
    const config = { tuning: { re_tune: { n_rounds: 0 } } };
    const section = (config: Record<string, unknown>) => (
      <Accordion type="multiple" defaultValue={["retune"]}>
        <RetuneSettingsSection config={config} onChange={onChange} />
      </Accordion>
    );
    const { rerender } = render(section(config));
    expect(screen.getByText(storedMessage(0))).toBeVisible();

    fireEvent.click(toggle());

    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledWith({
      tuning: {
        re_tune: {
          n_rounds: 3,
          expand_boundary: true,
          boundary_threshold: 0.05,
        },
      },
    });

    rerender(section(onChange.mock.calls[0][0]));
    expect(toggle()).toBeChecked();
    expect(screen.queryByText(/Stored number of rounds/)).toBeNull();
  });

  it("remembers fractional rounds when switched off and on", () => {
    const onChange = vi.fn();
    const config = { tuning: { re_tune: { n_rounds: 1.5 } } };
    const section = (config: Record<string, unknown>) => (
      <Accordion type="multiple" defaultValue={["retune"]}>
        <RetuneSettingsSection config={config} onChange={onChange} />
      </Accordion>
    );
    const { rerender } = render(section(config));
    fireEvent.click(toggle());
    expect(onChange).toHaveBeenNthCalledWith(1, { tuning: { re_tune: null } });
    rerender(section({ tuning: { re_tune: null } }));
    expect(screen.queryByText(/Stored number of rounds/)).toBeNull();

    fireEvent.click(toggle());
    expect(onChange).toHaveBeenNthCalledWith(2, config);
    rerender(section(config));
    expect(screen.getByText(storedMessage(1.5))).toBeVisible();
  });

  it("shows an empty threshold for a stored null with the switch on", () => {
    renderWithAccordion(
      { tuning: { re_tune: { n_rounds: 2, boundary_threshold: null } } },
      vi.fn(),
    );
    expect(toggle()).toBeChecked();
    expect(screen.getByLabelText("Boundary threshold")).toHaveDisplayValue("");
  });
});
