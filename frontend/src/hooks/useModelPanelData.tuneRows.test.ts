import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, renderHook, waitFor } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { fetchConfig } from "@/api/workspace";
import { useModelPanelData } from "./useModelPanelData";

vi.mock("@/api/workspace", () => ({
  fetchBackends: vi
    .fn()
    .mockResolvedValue([{ name: "lizyml", version: "0.1" }]),
  fetchColumns: vi.fn().mockResolvedValue({ columns: [] }),
  fetchConfig: vi.fn(),
  fetchConfigSchema: vi.fn().mockResolvedValue({ type: "object" }),
  fetchUiSchema: vi.fn().mockResolvedValue({
    capabilities: { tune: { allow_empty_space: false } },
    search_space_catalog: [
      {
        key: "learning_rate",
        default_mode: "range",
        paramType: "number",
        default_range: { low: 0.01, high: 0.1, log: false },
      },
    ],
  }),
  getConfigDownloadUrl: vi.fn().mockReturnValue("/api/config/download"),
  updateConfig: vi.fn(),
  uploadConfig: vi.fn(),
  validateConfig: vi.fn().mockResolvedValue({ errors: [] }),
}));

afterEach(cleanup);

function renderPanel(space: Record<string, unknown>) {
  vi.mocked(fetchConfig).mockResolvedValueOnce({
    model: {},
    tuning: { optuna: { space } },
  } as never);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return renderHook(
    () => useModelPanelData({ hasData: true, activeTab: "tune" }),
    {
      wrapper: ({ children }: { children: ReactNode }) =>
        createElement(QueryClientProvider, { client }, children),
    },
  );
}

it("enables Tune when only the catalog supplies search rows", async () => {
  const { result } = renderPanel({});
  await waitFor(() => {
    expect(
      result.current.tuneEnabled,
      "P-0123: Tune with only default rows",
    ).toBe(true);
  });
});

it("disables Tune when the only default row is marked Fixed", async () => {
  const { result } = renderPanel({ learning_rate: { type: "fixed" } });
  await waitFor(() => {
    expect(result.current.fitEnabled).toBe(true);
    expect(result.current.uiSchema?.search_space_catalog).toHaveLength(1);
  });
  expect(result.current.tuneEnabled).toBe(false);
});
