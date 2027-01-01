/**
 * Shared test rendering helpers.
 *
 * Usage:
 *   import { renderWithQuery, renderWithProviders, makeJob } from "@/test/helpers";
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  type RenderResult,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { JobDetail, JobSummary } from "@/api/types";
import { TooltipProvider } from "@/components/ui/tooltip";

/** Wrap component with QueryClientProvider + TooltipProvider (no routing). */
export function renderWithQuery(ui: React.ReactElement): RenderResult {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <TooltipProvider>{ui}</TooltipProvider>
    </QueryClientProvider>,
  );
}

/** Wrap component with QueryClientProvider + TooltipProvider + MemoryRouter. */
export function renderWithProviders(
  ui: React.ReactElement,
  { initialEntries = ["/"] }: { initialEntries?: string[] } = {},
): RenderResult {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <TooltipProvider>
        <MemoryRouter initialEntries={initialEntries}>{ui}</MemoryRouter>
      </TooltipProvider>
    </QueryClientProvider>,
  );
}

/** Wait for the opening to render its panels (desktop or mobile). */
export function waitForWorkspace() {
  return waitFor(() => {
    if (
      !screen.queryByRole("region", { name: "Data region" }) &&
      !screen.queryByRole("tablist", { name: "Workspace sections" })
    ) {
      throw new Error("The Workspace is still opening");
    }
  });
}

/** Factory for JobSummary test data (list endpoint shape). */
export function makeJobSummary(
  overrides: Partial<JobSummary> = {},
): JobSummary {
  return {
    job_id: "test-job-1",
    job_type: "fit",
    status: "completed",
    backend_name: "lizyml",
    model_name: "LightGBM",
    created_at: "2026-01-01T00:00:00Z",
    completed_at: "2026-01-01T00:01:00Z",
    error: null,
    primary_score: 0.95,
    parent_job_id: null,
    ...overrides,
  };
}

/** Factory for JobDetail test data (detail endpoint shape). */
export function makeJob(overrides: Partial<JobDetail> = {}): JobDetail {
  return {
    job_id: "test-job-1",
    job_type: "fit",
    status: "completed",
    backend_name: "lizyml",
    model_name: "LightGBM",
    config: { model: { name: "LightGBM" } },
    created_at: "2026-01-01T00:00:00Z",
    completed_at: "2026-01-01T00:01:00Z",
    error: null,
    primary_score: 0.95,
    fit_result: null,
    tune_result: null,
    parent_job_id: null,
    ...overrides,
  };
}
