import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MetricEntry } from "@/api/types";
import {
  useWorkspaceLockState,
  WorkspaceLockProvider,
} from "@/hooks/workspaceLockContext";
import { MetricsChips } from "./MetricsChips";

const BINARY_METRICS = {
  binary: ["auc", "logloss", "accuracy", "f1", "precision", "recall"],
};
const REGRESSION_METRICS = {
  regression: ["rmse", "mae", "r2", "mse"],
};
const ALL_METRICS = { ...BINARY_METRICS, ...REGRESSION_METRICS };

describe("MetricsChips", () => {
  afterEach(() => {
    cleanup();
  });

  it("renders all available metrics as chips for binary task", () => {
    render(
      <MetricsChips
        task="binary"
        selectedMetrics={["auc"]}
        onChange={vi.fn()}
        metricsByTask={BINARY_METRICS}
      />,
    );
    expect(screen.getByText("auc")).toBeInTheDocument();
    expect(screen.getByText("logloss")).toBeInTheDocument();
    expect(screen.getByText("accuracy")).toBeInTheDocument();
    expect(screen.getByText("f1")).toBeInTheDocument();
    expect(screen.getByText("precision")).toBeInTheDocument();
    expect(screen.getByText("recall")).toBeInTheDocument();
  });

  it("renders all available metrics for regression task", () => {
    render(
      <MetricsChips
        task="regression"
        selectedMetrics={["rmse"]}
        onChange={vi.fn()}
        metricsByTask={REGRESSION_METRICS}
      />,
    );
    expect(screen.getByText("rmse")).toBeInTheDocument();
    expect(screen.getByText("mae")).toBeInTheDocument();
    expect(screen.getByText("r2")).toBeInTheDocument();
    expect(screen.getByText("mse")).toBeInTheDocument();
  });

  it("selected metrics have lzs-chip--active class (chip-style rendering)", () => {
    render(
      <MetricsChips
        task="binary"
        selectedMetrics={["auc"]}
        onChange={vi.fn()}
        metricsByTask={BINARY_METRICS}
      />,
    );
    const aucBtn = screen.getByRole("button", { name: "auc" });
    const loglossBtn = screen.getByRole("button", { name: "logloss" });
    // ChipGroup uses lzs-chip--active for selected state
    expect(aucBtn).toHaveClass("lzs-chip--active");
    expect(loglossBtn).not.toHaveClass("lzs-chip--active");
  });

  it("chip buttons expose aria-pressed attribute (chip-style rendering)", () => {
    render(
      <MetricsChips
        task="binary"
        selectedMetrics={["auc"]}
        onChange={vi.fn()}
        metricsByTask={BINARY_METRICS}
      />,
    );
    expect(screen.getByRole("button", { name: "auc" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("button", { name: "logloss" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });

  it("clicking a selected metric deselects it when more than one selected", () => {
    const onChange = vi.fn();
    render(
      <MetricsChips
        task="binary"
        selectedMetrics={["auc", "logloss"]}
        onChange={onChange}
        metricsByTask={BINARY_METRICS}
      />,
    );
    fireEvent.click(screen.getByText("auc").closest("button") as Element);
    expect(onChange).toHaveBeenCalledWith(["logloss"]);
  });

  it("does not deselect when only one metric is selected", () => {
    const onChange = vi.fn();
    render(
      <MetricsChips
        task="binary"
        selectedMetrics={["auc"]}
        onChange={onChange}
        metricsByTask={BINARY_METRICS}
      />,
    );
    fireEvent.click(screen.getByText("auc").closest("button") as Element);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("clicking an unselected metric adds it to selection", () => {
    const onChange = vi.fn();
    render(
      <MetricsChips
        task="binary"
        selectedMetrics={["auc"]}
        onChange={onChange}
        metricsByTask={BINARY_METRICS}
      />,
    );
    fireEvent.click(screen.getByText("logloss").closest("button") as Element);
    expect(onChange).toHaveBeenCalledWith(["auc", "logloss"]);
  });

  it("resets to defaults when task changes", () => {
    const onChange = vi.fn();
    const { rerender } = render(
      <MetricsChips
        task="binary"
        selectedMetrics={["auc"]}
        onChange={onChange}
        metricsByTask={ALL_METRICS}
      />,
    );
    rerender(
      <MetricsChips
        task="regression"
        selectedMetrics={["auc"]}
        onChange={onChange}
        metricsByTask={ALL_METRICS}
      />,
    );
    // Should be called with all regression defaults
    expect(onChange).toHaveBeenCalledWith(["rmse", "mae", "r2", "mse"]);
  });

  it("chooses again only once a config is no longer being replaced (P-0131)", () => {
    const onChange = vi.fn();
    const Form = ({
      task,
      replacing,
    }: {
      task: string;
      replacing: boolean;
    }) => (
      <WorkspaceLockProvider lock={{ ...useWorkspaceLockState(), replacing }}>
        <MetricsChips
          task={task}
          selectedMetrics={["auc"]}
          onChange={onChange}
          metricsByTask={ALL_METRICS}
        />
      </WorkspaceLockProvider>
    );
    const { rerender } = render(<Form task="binary" replacing={false} />);
    rerender(<Form task="regression" replacing />);
    expect(onChange).not.toHaveBeenCalled();
    rerender(<Form task="regression" replacing={false} />);
    expect(onChange.mock.calls).toEqual([[["rmse", "mae", "r2", "mse"]]]);
  });

  // Which task change asks for a new choice, by who made it and when.
  const REPLACING = { replacing: true };
  const WAITING = { replacing: true, configLocked: true };
  const LOCKED = { configLocked: true };
  it.each([
    {
      change: "a replaced config",
      steps: [
        ["regression", REPLACING],
        ["binary", {}],
      ],
      chosen: ["auc", "logloss"],
    },
    {
      change: "a replaced config that a launch waits for",
      steps: [
        ["regression", REPLACING],
        ["regression", WAITING],
        ["binary", LOCKED],
        ["binary", {}],
      ],
      chosen: ["auc", "logloss"],
    },
    {
      change: "the same, shown before the operation ends",
      steps: [
        ["regression", WAITING],
        ["binary", WAITING],
        ["binary", LOCKED],
        ["binary", {}],
      ],
      chosen: ["auc", "logloss"],
    },
    {
      change: "another tab during a lock",
      steps: [
        ["regression", LOCKED],
        ["binary", LOCKED],
        ["binary", {}],
      ],
      chosen: null,
    },
    {
      change: "another tab, after a refused operation",
      steps: [
        ["regression", WAITING],
        ["regression", LOCKED],
        ["binary", LOCKED],
        ["binary", {}],
      ],
      chosen: null,
    },
    {
      change: "another tab, after an operation that brought another task",
      steps: [
        ["regression", WAITING],
        ["binary", LOCKED],
        ["multiclass", LOCKED],
        ["multiclass", {}],
      ],
      chosen: null,
    },
  ] as {
    change: string;
    steps: [string, { replacing?: boolean; configLocked?: boolean }][];
    chosen: string[] | null;
  }[])("a task from $change (P-0131)", ({ steps, chosen }) => {
    for (const selected of ["rmse", "auc"]) {
      const onChange = vi.fn();
      const Form = ({ step: [task, lock] }: { step: (typeof steps)[0] }) => (
        <WorkspaceLockProvider lock={{ ...useWorkspaceLockState(), ...lock }}>
          <MetricsChips
            task={task}
            selectedMetrics={[selected]}
            onChange={onChange}
            metricsByTask={{
              regression: ["rmse", "mae"],
              binary: ["auc", "logloss"],
              multiclass: ["auc", "f1"],
            }}
          />
        </WorkspaceLockProvider>
      );
      const { rerender, unmount } = render(<Form step={["regression", {}]} />);
      for (const step of steps) {
        expect(onChange).not.toHaveBeenCalled();
        rerender(<Form step={step} />);
      }
      // Once, when nothing holds it back; a metric the task can use stays.
      const expected = chosen !== null && selected === "rmse" ? [[chosen]] : [];
      expect(onChange.mock.calls).toEqual(expected);
      rerender(<Form step={steps[steps.length - 1]} />);
      expect(onChange.mock.calls).toEqual(expected);
      unmount();
    }
  });

  // Issue #529: the task-change auto-reset must be suppressed while the
  // seed config has not landed (i.e. `configSeeded=false`). Without the
  // gate, the parent's `handleFieldChange` reads an empty `configRef.current`
  // and emits a partial-body PUT (`{evaluation:{metrics:[...]}}`) that
  // the backend rejects with `saved=false`.
  it("does NOT call onChange when configSeeded=false and task changes (Issue #529)", () => {
    const onChange = vi.fn();
    const { rerender } = render(
      <MetricsChips
        task="binary"
        selectedMetrics={["auc"]}
        onChange={onChange}
        metricsByTask={ALL_METRICS}
        configSeeded={false}
      />,
    );
    rerender(
      <MetricsChips
        task="regression"
        selectedMetrics={["auc"]}
        onChange={onChange}
        metricsByTask={ALL_METRICS}
        configSeeded={false}
      />,
    );
    expect(onChange).not.toHaveBeenCalled();
  });

  it("does NOT call onChange when configSeeded=false and selectedMetrics is empty (Issue #529)", () => {
    const onChange = vi.fn();
    render(
      <MetricsChips
        task="binary"
        selectedMetrics={[]}
        onChange={onChange}
        metricsByTask={BINARY_METRICS}
        configSeeded={false}
      />,
    );
    expect(onChange).not.toHaveBeenCalled();
  });

  it("auto-resets on transition configSeeded=false -> true with empty selectedMetrics (Issue #529)", () => {
    const onChange = vi.fn();
    const { rerender } = render(
      <MetricsChips
        task="binary"
        selectedMetrics={[]}
        onChange={onChange}
        metricsByTask={BINARY_METRICS}
        configSeeded={false}
      />,
    );
    expect(onChange).not.toHaveBeenCalled();
    rerender(
      <MetricsChips
        task="binary"
        selectedMetrics={[]}
        onChange={onChange}
        metricsByTask={BINARY_METRICS}
        configSeeded={true}
      />,
    );
    // Once seeded, the auto-reset is allowed to populate empty metrics.
    expect(onChange).toHaveBeenCalledWith(BINARY_METRICS.binary);
  });

  it("renders nothing when task has no metrics", () => {
    const { container } = render(
      <MetricsChips
        task="unknown_task"
        selectedMetrics={[]}
        onChange={vi.fn()}
        metricsByTask={BINARY_METRICS}
      />,
    );
    expect(container.firstChild).toBeNull();
  });

  it("renders nothing when metricsByTask is undefined (uiSchema not yet loaded)", () => {
    const { container } = render(
      <MetricsChips task="binary" selectedMetrics={[]} onChange={vi.fn()} />,
    );
    expect(container.firstChild).toBeNull();
  });

  it("uses metricsByTask override when provided", () => {
    const metricsByTask = { custom: ["metric_a", "metric_b"] };
    render(
      <MetricsChips
        task="custom"
        selectedMetrics={["metric_a"]}
        onChange={vi.fn()}
        metricsByTask={metricsByTask}
      />,
    );
    expect(screen.getByText("metric_a")).toBeInTheDocument();
    expect(screen.getByText("metric_b")).toBeInTheDocument();
  });

  // --- conditional params (precision_at_k) with MetricEntry ---

  it("does not render NumberInput when no conditionalParams provided", () => {
    const metricsByTask = { ranking: ["precision_at_k", "ndcg"] };
    render(
      <MetricsChips
        task="ranking"
        selectedMetrics={[{ precision_at_k: { k: 10 } }]}
        onChange={vi.fn()}
        metricsByTask={metricsByTask}
      />,
    );
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it("shows labeled NumberInput when precision_at_k is selected and conditionalParams provided", () => {
    const metricsByTask = { ranking: ["precision_at_k", "ndcg"] };
    const conditionalParams = {
      precision_at_k: { label: "k", min: 1, max: 100, default: 10 },
    };
    render(
      <MetricsChips
        task="ranking"
        selectedMetrics={[{ precision_at_k: { k: 10 } }]}
        onChange={vi.fn()}
        metricsByTask={metricsByTask}
        conditionalParams={conditionalParams}
      />,
    );
    expect(screen.getByLabelText("k")).toBeInTheDocument();
    expect(screen.getByRole("textbox")).toBeInTheDocument();
  });

  it("hides NumberInput when precision_at_k is deselected", () => {
    const metricsByTask = { ranking: ["precision_at_k", "ndcg"] };
    const conditionalParams = {
      precision_at_k: { label: "k", min: 1, max: 100, default: 10 },
    };
    render(
      <MetricsChips
        task="ranking"
        selectedMetrics={["ndcg"]}
        onChange={vi.fn()}
        metricsByTask={metricsByTask}
        conditionalParams={conditionalParams}
      />,
    );
    expect(screen.queryByLabelText("k")).toBeNull();
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it("calls onChange with updated MetricEntry when k value changes", () => {
    const metricsByTask = { ranking: ["precision_at_k", "ndcg"] };
    const conditionalParams = {
      precision_at_k: { label: "k", min: 1, max: 100, default: 10 },
    };
    const onChange = vi.fn();
    render(
      <MetricsChips
        task="ranking"
        selectedMetrics={[{ precision_at_k: { k: 10 } }] as MetricEntry[]}
        onChange={onChange}
        metricsByTask={metricsByTask}
        conditionalParams={conditionalParams}
      />,
    );
    const input = screen.getByRole("textbox");
    fireEvent.change(input, { target: { value: "20" } });
    expect(onChange).toHaveBeenCalledWith([{ precision_at_k: { k: 20 } }]);
  });

  it("uses default param value when precision_at_k is a plain string entry", () => {
    const metricsByTask = { ranking: ["precision_at_k", "ndcg"] };
    const conditionalParams = {
      precision_at_k: { label: "k", min: 1, max: 100, default: 10 },
    };
    render(
      <MetricsChips
        task="ranking"
        selectedMetrics={["precision_at_k"]}
        onChange={vi.fn()}
        metricsByTask={metricsByTask}
        conditionalParams={conditionalParams}
      />,
    );
    const input = screen.getByRole("textbox") as HTMLInputElement;
    expect(input.value).toBe("10");
  });

  it("preserves MetricEntry params when toggling other chips", () => {
    const metricsByTask = { ranking: ["precision_at_k", "ndcg", "map"] };
    const conditionalParams = {
      precision_at_k: { label: "k", min: 1, max: 100, default: 10 },
    };
    const onChange = vi.fn();
    render(
      <MetricsChips
        task="ranking"
        selectedMetrics={
          [{ precision_at_k: { k: 20 } }, "ndcg"] as MetricEntry[]
        }
        onChange={onChange}
        metricsByTask={metricsByTask}
        conditionalParams={conditionalParams}
      />,
    );
    // Click "map" to add it
    fireEvent.click(screen.getByText("map").closest("button") as Element);
    expect(onChange).toHaveBeenCalledWith([
      { precision_at_k: { k: 20 } },
      "ndcg",
      "map",
    ]);
  });
});
