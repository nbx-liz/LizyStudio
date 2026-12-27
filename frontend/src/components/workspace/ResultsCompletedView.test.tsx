import { cleanup, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import binaryIsotonicFit from "@/__fixtures__/lizyml/fit_result_binary_isotonic.json";
import binaryNoCalFit from "@/__fixtures__/lizyml/fit_result_binary_no_cal.json";
import multiclassFit from "@/__fixtures__/lizyml/fit_result_multiclass.json";
import regressionFit from "@/__fixtures__/lizyml/fit_result_regression.json";
import tuneFit from "@/__fixtures__/lizyml/fit_result_tune.json";
import type { FitResult, JobDetail } from "@/api/types";
import { makeJob, renderWithQuery } from "@/test/helpers";
import { ResultsCompletedView } from "./ResultsCompletedView";

// Capture PlotSection props across renders so we can assert on lcMetric /
// availableEvalMetrics regardless of SegmentGroup's implementation.
const plotSectionCalls: Record<string, unknown>[] = [];

vi.mock("@/api/jobs", () => ({
  fetchJobPlots: vi.fn().mockResolvedValue(["learning-curve", "importance"]),
  fetchJobPlot: vi
    .fn()
    .mockResolvedValue({ plotly_json: '{"data":[],"layout":{}}' }),
  fetchJobImportance: vi.fn().mockResolvedValue({}),
  fetchJobImportanceKinds: vi.fn().mockResolvedValue([]),
  fetchJobLearningCurveMetrics: vi.fn(),
  fetchJobSplitSummary: vi.fn().mockResolvedValue([]),
  fetchJobLineage: vi.fn().mockResolvedValue({
    tree: {
      job_id: "job_test",
      status: "completed",
      job_type: "tune",
      children: [],
    },
  }),
}));

vi.mock("./PlotSection", () => ({
  PlotSection: (props: Record<string, unknown>) => {
    plotSectionCalls.push(props);
    return <div data-testid="plot-section" />;
  },
}));

vi.mock("./FoldDetailsSection", () => ({
  FoldDetailsSection: () => <div data-testid="fold-details" />,
}));

vi.mock("./TuneTrialsSection", () => ({
  TuneTrialsSection: () => <div data-testid="tune-trials" />,
  TrialResultsAccordionItem: () => <div data-testid="trial-results" />,
}));

function buildJob(jobId: string): JobDetail {
  return makeJob({
    job_id: jobId,
    config: {
      model: {
        name: "LightGBM",
        params: { metric: ["auc", "binary_logloss"] },
      },
      evaluation: { metrics: ["f1"] },
    },
    fit_result: {
      metrics: { f1: { oos: 0.42 } },
      fold_count: 3,
      params: [],
    } as unknown as import("@/api/types").FitResult,
  });
}

async function renderView(lcMetrics: string[]) {
  plotSectionCalls.length = 0;
  const jobs = await import("@/api/jobs");
  (
    jobs.fetchJobLearningCurveMetrics as ReturnType<typeof vi.fn>
  ).mockResolvedValue(lcMetrics);

  const job = buildJob("job_test");

  renderWithQuery(
    <ResultsCompletedView
      job={job}
      headerLabel="Test"
      selectedPlot="learning-curve"
      onSelectPlot={vi.fn()}
    />,
  );
  return job;
}

function latestProps(): Record<string, unknown> {
  return plotSectionCalls[plotSectionCalls.length - 1];
}

afterEach(() => {
  cleanup();
  plotSectionCalls.length = 0;
});

describe("ResultsCompletedView — learning curve metrics filter", () => {
  it("uses the backend-provided metric list, not job.config.model.params.metric", async () => {
    // Backend reports only "f1" is actually in eval_history even though
    // config.model.params.metric = ["auc","binary_logloss"] (H-0061 bug).
    await renderView(["f1"]);

    await waitFor(() => {
      expect(screen.getByTestId("plot-section")).toBeInTheDocument();
    });
    await waitFor(() => {
      const props = latestProps();
      expect(props.availableEvalMetrics).toEqual(["f1"]);
    });
  });

  it("initializes lcMetric to the first backend metric when multiple are available", async () => {
    await renderView(["auc", "f1"]);

    await waitFor(() => {
      const props = latestProps();
      expect(props.availableEvalMetrics).toEqual(["auc", "f1"]);
      expect(props.lcMetric).toBe("auc");
    });
  });

  it("does not select an lcMetric when only one is available", async () => {
    await renderView(["f1"]);

    await waitFor(() => {
      const props = latestProps();
      expect(props.availableEvalMetrics).toEqual(["f1"]);
      expect(props.lcMetric).toBeNull();
    });
  });

  it("surfaces LC fetch errors via isError instead of silently resetting state", async () => {
    const jobs = await import("@/api/jobs");
    (jobs.fetchJobPlot as ReturnType<typeof vi.fn>).mockImplementation(
      async (_id: string, plot: string) => {
        if (plot === "learning-curve") {
          throw new Error("backend boom");
        }
        return { plotly_json: "{}" };
      },
    );

    await renderView(["auc", "f1"]);

    await waitFor(() => {
      const props = latestProps();
      expect(props.isError).toBe(true);
      // The initial auto-selected metric MUST NOT flip back to null on error.
      expect(props.lcMetric).toBe("auc");
    });

    // Restore default so subsequent tests aren't affected.
    (jobs.fetchJobPlot as ReturnType<typeof vi.fn>).mockResolvedValue({
      plotly_json: '{"data":[],"layout":{}}',
    });
  });

  it("surfaces lcAvailableMetrics fetch errors via isError as well", async () => {
    plotSectionCalls.length = 0;
    const jobs = await import("@/api/jobs");
    (
      jobs.fetchJobLearningCurveMetrics as ReturnType<typeof vi.fn>
    ).mockRejectedValueOnce(new Error("metrics boom"));

    const job = buildJob("job_err");
    renderWithQuery(
      <ResultsCompletedView
        job={job}
        headerLabel="Test"
        selectedPlot="learning-curve"
        onSelectPlot={vi.fn()}
      />,
    );

    await waitFor(() => {
      const props = latestProps();
      expect(props.isError).toBe(true);
    });
  });

  it("does not render the JobLineageTree section for a standalone tune job", async () => {
    plotSectionCalls.length = 0;
    const jobs = await import("@/api/jobs");
    (jobs.fetchJobLineage as ReturnType<typeof vi.fn>).mockResolvedValue({
      tree: {
        job_id: "job_solo",
        status: "completed",
        job_type: "tune",
        children: [],
      },
    });

    const job = makeJob({
      job_id: "job_solo",
      job_type: "tune",
      tune_result: {
        best_params: {},
        best_score: 0.9,
        metric_name: "auc",
        direction: "maximize",
        trials: [],
      } as unknown as import("@/api/types").TuneResult,
    });

    renderWithQuery(
      <ResultsCompletedView
        job={job}
        headerLabel="Test"
        selectedPlot="learning-curve"
        onSelectPlot={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("plot-section")).toBeInTheDocument();
    });
    // No lineage relationship → no Lineage panel.
    expect(screen.queryByText("Lineage")).not.toBeInTheDocument();
  });

  it("renders the JobLineageTree section when the tune job has children", async () => {
    plotSectionCalls.length = 0;
    const jobs = await import("@/api/jobs");
    (jobs.fetchJobLineage as ReturnType<typeof vi.fn>).mockResolvedValue({
      tree: {
        job_id: "job_parent",
        status: "completed",
        job_type: "tune",
        children: [
          {
            job_id: "job_child",
            status: "completed",
            job_type: "tune",
            children: [],
          },
        ],
      },
    });

    const job = makeJob({
      job_id: "job_parent",
      job_type: "tune",
      tune_result: {
        best_params: {},
        best_score: 0.9,
        metric_name: "auc",
        direction: "maximize",
        trials: [],
      } as unknown as import("@/api/types").TuneResult,
    });

    renderWithQuery(
      <ResultsCompletedView
        job={job}
        headerLabel="Test"
        selectedPlot="learning-curve"
        onSelectPlot={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText("Lineage")).toBeInTheDocument();
    });
    expect(screen.getByText("job_parent")).toBeInTheDocument();
    expect(screen.getByText("job_child")).toBeInTheDocument();
  });

  it("renders the JobLineageTree section when the tune job is itself a child", async () => {
    plotSectionCalls.length = 0;
    const jobs = await import("@/api/jobs");
    (jobs.fetchJobLineage as ReturnType<typeof vi.fn>).mockResolvedValue({
      tree: {
        job_id: "job_root",
        status: "completed",
        job_type: "tune",
        children: [
          {
            job_id: "job_self",
            status: "completed",
            job_type: "tune",
            children: [],
          },
        ],
      },
    });

    const job = makeJob({
      job_id: "job_self",
      job_type: "tune",
      parent_job_id: "job_root",
      tune_result: {
        best_params: {},
        best_score: 0.9,
        metric_name: "auc",
        direction: "maximize",
        trials: [],
      } as unknown as import("@/api/types").TuneResult,
    });

    renderWithQuery(
      <ResultsCompletedView
        job={job}
        headerLabel="Test"
        selectedPlot="learning-curve"
        onSelectPlot={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText("Lineage")).toBeInTheDocument();
    });
  });

  it("calls onSelectJob when a lineage node is clicked", async () => {
    plotSectionCalls.length = 0;
    const jobs = await import("@/api/jobs");
    (jobs.fetchJobLineage as ReturnType<typeof vi.fn>).mockResolvedValue({
      tree: {
        job_id: "job_parent",
        status: "completed",
        job_type: "tune",
        children: [
          {
            job_id: "job_child",
            status: "completed",
            job_type: "tune",
            children: [],
          },
        ],
      },
    });

    const onSelectJob = vi.fn();
    const job = makeJob({
      job_id: "job_parent",
      job_type: "tune",
      tune_result: {
        best_params: {},
        best_score: 0.9,
        metric_name: "auc",
        direction: "maximize",
        trials: [],
      } as unknown as import("@/api/types").TuneResult,
    });

    renderWithQuery(
      <ResultsCompletedView
        job={job}
        headerLabel="Test"
        selectedPlot="learning-curve"
        onSelectPlot={vi.fn()}
        onSelectJob={onSelectJob}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText("job_child")).toBeInTheDocument();
    });
    screen.getByText("job_child").click();
    expect(onSelectJob).toHaveBeenCalledWith("job_child");
  });

  it("does not crash or render Lineage panel when fetchJobLineage fails", async () => {
    plotSectionCalls.length = 0;
    const jobs = await import("@/api/jobs");
    (jobs.fetchJobLineage as ReturnType<typeof vi.fn>).mockRejectedValueOnce(
      new Error("lineage boom"),
    );

    const job = makeJob({
      job_id: "job_err",
      job_type: "tune",
      tune_result: {
        best_params: {},
        best_score: 0.9,
        metric_name: "auc",
        direction: "maximize",
        trials: [],
      } as unknown as import("@/api/types").TuneResult,
    });

    renderWithQuery(
      <ResultsCompletedView
        job={job}
        headerLabel="Test"
        selectedPlot="learning-curve"
        onSelectPlot={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("plot-section")).toBeInTheDocument();
    });
    // Lineage panel must NOT appear on error — fail silently as it is auxiliary.
    expect(screen.queryByText("Lineage")).not.toBeInTheDocument();
  });

  it("resets lcMetric when the job_id changes within the same mounted component", async () => {
    plotSectionCalls.length = 0;
    const jobs = await import("@/api/jobs");
    const fetchMetrics = jobs.fetchJobLearningCurveMetrics as ReturnType<
      typeof vi.fn
    >;
    fetchMetrics.mockImplementation(async (jobId: string) =>
      jobId === "job_a" ? ["auc", "f1"] : ["logloss"],
    );

    function Harness() {
      const [jobId, setJobId] = useState("job_a");
      return (
        <>
          <button type="button" onClick={() => setJobId("job_b")}>
            switch
          </button>
          <ResultsCompletedView
            job={buildJob(jobId)}
            headerLabel="Test"
            selectedPlot="learning-curve"
            onSelectPlot={vi.fn()}
          />
        </>
      );
    }

    renderWithQuery(<Harness />);

    await waitFor(() => {
      const props = latestProps();
      expect(props.availableEvalMetrics).toEqual(["auc", "f1"]);
      expect(props.lcMetric).toBe("auc");
    });

    screen.getByRole("button", { name: "switch" }).click();

    // After the switch, lcMetric must not remain as "auc" (which isn't
    // a valid option for job_b). The reset-on-job-change effect should
    // clear it so the initialization effect can pick the new default.
    await waitFor(() => {
      const props = latestProps();
      expect(props.availableEvalMetrics).toEqual(["logloss"]);
      expect(props.lcMetric).not.toBe("auc");
    });
  });
});

// Production-artifact regression coverage at the component layer
// (Issue #346 Phase B 3/3). Pivot lock-in lives in #349 (metrics.ts) and
// hook lock-in in #350 (useJobResultData); these tests prove the rendered
// primary-metric badge surfaces the right value end-to-end.
async function renderViewWithFixture(fixture: unknown, lcMetrics: string[]) {
  plotSectionCalls.length = 0;
  const jobs = await import("@/api/jobs");
  (
    jobs.fetchJobLearningCurveMetrics as ReturnType<typeof vi.fn>
  ).mockResolvedValue(lcMetrics);

  const job = makeJob({
    job_id: "job_fixture",
    config: { model: { name: "LightGBM" } },
    fit_result: fixture as FitResult,
  });

  renderWithQuery(
    <ResultsCompletedView
      job={job}
      headerLabel="Test"
      selectedPlot=""
      onSelectPlot={vi.fn()}
    />,
  );
  return job;
}

describe("ResultsCompletedView with real fit_result fixtures", () => {
  it("renders six metric cards and the primary-metric badge from a real multiclass fit", async () => {
    await renderViewWithFixture(multiclassFit, []);
    const expectedOos = multiclassFit.metrics.raw.oof.auc;
    await waitFor(() => {
      expect(
        screen.getByText(`auc: ${expectedOos.toFixed(4)}`),
      ).toBeInTheDocument();
    });
    const cards = screen.getByTestId("kpi-cards");
    const names = ["auc", "accuracy", "auc_pr", "brier", "f1", "logloss"];
    expect(cards.children).toHaveLength(names.length);
    for (const name of names) {
      expect(
        within(cards).getByText(name, { exact: true }),
      ).toBeInTheDocument();
    }
    expect(cards).not.toHaveTextContent(/NaN|Infinity|—/);
  });

  it("renders the primary-metric badge from a real binary fit (no calibration)", async () => {
    await renderViewWithFixture(binaryNoCalFit, []);
    // First metric in the pivoted result is auc (insertion order matches
    // raw.if_mean's first key). The badge reads
    // ``${firstKey}: ${oos.toFixed(4)}`` so we assert against the real
    // raw.oof.auc value.
    const expectedOos = binaryNoCalFit.metrics.raw.oof.auc;
    await waitFor(() => {
      expect(
        screen.getByText(`auc: ${expectedOos.toFixed(4)}`),
      ).toBeInTheDocument();
    });
  });

  // Locks PR #344 regression at the component layer: the badge must read
  // the canonical ``raw.oof.auc``, NOT ``calibrated.oof.auc``. The fixture
  // values diverge so any future regression that picked up calibrated
  // through the data flow would render a different number here.
  it("renders the badge from raw subtree, not calibrated, on a calibrated fit", async () => {
    await renderViewWithFixture(binaryIsotonicFit, []);
    const rawOos = binaryIsotonicFit.metrics.raw.oof.auc;
    const calOos = binaryIsotonicFit.metrics.calibrated.oof.auc;
    expect(rawOos).not.toBe(calOos);
    await waitFor(() => {
      expect(screen.getByText(`auc: ${rawOos.toFixed(4)}`)).toBeInTheDocument();
    });
    expect(screen.queryByText(`auc: ${calOos.toFixed(4)}`)).toBeNull();
  });

  it("renders the primary-metric badge from a real regression fit", async () => {
    await renderViewWithFixture(regressionFit, []);
    const expectedOos = regressionFit.metrics.raw.oof.rmse;
    await waitFor(() => {
      expect(
        screen.getByText(`rmse: ${expectedOos.toFixed(4)}`),
      ).toBeInTheDocument();
    });
  });

  it("renders the primary-metric badge from a real tune fit's best-params fit_result", async () => {
    plotSectionCalls.length = 0;
    const jobs = await import("@/api/jobs");
    (
      jobs.fetchJobLearningCurveMetrics as ReturnType<typeof vi.fn>
    ).mockResolvedValue([]);
    const job = makeJob({
      job_id: "job_tune_fixture",
      job_type: "tune",
      config: { model: { name: "LightGBM" } },
      fit_result: tuneFit as FitResult,
      // Without tune_result the badge falls back to the metrics-derived
      // path (firstKey + oos), which is what we want to assert here.
      tune_result: null,
    });
    renderWithQuery(
      <ResultsCompletedView
        job={job}
        headerLabel="Test"
        selectedPlot=""
        onSelectPlot={vi.fn()}
      />,
    );
    const expectedOos = tuneFit.metrics.raw.oof.auc;
    await waitFor(() => {
      expect(
        screen.getByText(`auc: ${expectedOos.toFixed(4)}`),
      ).toBeInTheDocument();
    });
  });
});
