import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { createRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { queryKeys } from "@/api/queryKeys";
import { TooltipProvider } from "@/components/ui/tooltip";
import { commitWriteAnswer } from "@/hooks/configWriteAnswer";
import { useConfigWriteFunnel } from "@/hooks/useConfigWriteFunnel";
import { ConfigWriteFunnelProvider } from "@/hooks/useConfigWriteFunnelContext";
import { DataPanel, type DataPanelHandle } from "./DataPanel";

const mockFetchSplitPreview = vi.fn();
const mockFetchConfig = vi.fn();
const mockUpdateConfig = vi.fn();

vi.mock("@/api/workspace", () => ({
  fetchSplitPreview: (...args: unknown[]) => mockFetchSplitPreview(...args),
  fetchConfig: (...args: unknown[]) => mockFetchConfig(...args),
  updateConfig: (...args: unknown[]) => mockUpdateConfig(...args),
  fetchPreview: vi.fn().mockResolvedValue({ columns: [], data: [] }),
  fetchColumnStats: vi.fn().mockResolvedValue({
    name: "time",
    dtype: "object",
    unique_count: 3,
    total_count: 100,
    null_count: 0,
    value_counts: [
      { value: "p1", count: 30 },
      { value: "p2", count: 30 },
      { value: "p3", count: 40 },
    ],
  }),
  fetchColumns: vi.fn().mockResolvedValue({
    columns: ["time", "target"].map((name) => ({
      name,
      dtype: "int64",
      unique_count: 100,
      suggested_type: "numeric",
      suggested_excluded: false,
      exclude_reason: null,
    })),
    suggested_task: null,
    target: null,
  }),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("./FileBrowser", () => ({ FileBrowser: () => null }));

const storedConfig = {
  config_version: 1,
  task: "regression",
  data: { path: "/data.csv", target: "target", time_col: "time" },
  split: { method: "purged_time_series", n_splits: 4, purge_gap: 0 },
};

async function renderPanel(
  config: Record<string, unknown> = storedConfig,
  structuralSharing = true,
) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, structuralSharing } },
  });
  queryClient.setQueryData(queryKeys.config(), config);
  mockFetchConfig.mockResolvedValue(config);
  mockUpdateConfig.mockImplementation(async (config) => ({
    config,
    validation_errors: [],
  }));
  const ref = createRef<DataPanelHandle>();
  const onDataChanged = vi.fn();
  const getCachedConfig = () =>
    queryClient.getQueryData<Record<string, unknown>>(queryKeys.config());
  const onWriteCommitted = (saved: unknown) =>
    commitWriteAnswer(queryClient, saved);
  function Panel() {
    const funnel = useConfigWriteFunnel({ getCachedConfig, onWriteCommitted });
    return (
      <ConfigWriteFunnelProvider funnel={funnel}>
        <DataPanel ref={ref} onDataChanged={onDataChanged} />
      </ConfigWriteFunnelProvider>
    );
  }
  render(
    <QueryClientProvider client={queryClient}>
      <TooltipProvider>
        <Panel />
      </TooltipProvider>
    </QueryClientProvider>,
  );
  await act(async () => {
    await ref.current?.hydrateFromServer({
      path: "/data.csv",
      shape: [100, 2],
      target: "target",
      task: "regression",
    });
    ref.current?.alignWithServer(config);
  });
  await waitFor(() => expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1));
  return { queryClient, ref };
}

async function waitPastDebounce() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 600));
  });
}

describe("DataPanel fold preview of the stored split", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockFetchSplitPreview.mockResolvedValue({
      strategy: "purged_time_series",
      n_splits: 4,
      folds: [],
    });
  });
  afterEach(cleanup);

  it.each(["purge_gap", "train_size_max", "test_size_max"])(
    "refetches after stored %s changes",
    async (field) => {
      const { queryClient, ref } = await renderPanel();
      const config = {
        ...storedConfig,
        split: { ...storedConfig.split, [field]: 7 },
      };
      await act(async () => {
        queryClient.setQueryData(queryKeys.config(), config);
        ref.current?.alignWithServer(config);
      });
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
      await waitPastDebounce();
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(2);
    },
  );

  it("waits for the save answer before refetching", async () => {
    const { queryClient } = await renderPanel();
    let resolveSave: (answer: unknown) => void = () => {
      throw new Error("save did not start");
    };
    mockUpdateConfig.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveSave = resolve;
        }),
    );
    fireEvent.change(screen.getByRole("textbox", { name: "Folds" }), {
      target: { value: "5" },
    });
    await waitFor(() => expect(mockUpdateConfig).toHaveBeenCalledTimes(1));
    await waitPastDebounce();
    expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
    const config = {
      ...storedConfig,
      split: { ...storedConfig.split, n_splits: 5 },
    };
    await act(async () => {
      resolveSave({ config, validation_errors: [] });
    });
    expect(queryClient.getQueryData(queryKeys.config())).toEqual(config);
    await waitPastDebounce();
    expect(mockFetchSplitPreview).toHaveBeenCalledTimes(2);
  });

  it("does not refetch for a refused save", async () => {
    const { queryClient } = await renderPanel();
    mockUpdateConfig.mockRejectedValueOnce(new Error("refused"));
    fireEvent.change(screen.getByRole("textbox", { name: "Folds" }), {
      target: { value: "5" },
    });
    await waitFor(() => expect(mockUpdateConfig).toHaveBeenCalledTimes(1));
    await waitPastDebounce();
    expect(queryClient.getQueryData(queryKeys.config())).toEqual(storedConfig);
    expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
  });

  it("does not refetch when another config section changes", async () => {
    const { queryClient } = await renderPanel();
    await act(async () => {
      queryClient.setQueryData(queryKeys.config(), {
        ...storedConfig,
        training: { seed: 7 },
      });
    });
    await waitPastDebounce();
    expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
  });

  it("does not refetch when only the split's key order changes", async () => {
    const config = {
      ...storedConfig,
      split: {
        method: "blocked_group_kfold",
        blocks: { col: "time", cutoffs: ["p1", "p3"], mode: "sliding" },
        groups: { col: "group", n_splits: 3 },
      },
    };
    // Make the replacement object visible to the subscriber, even when
    // React Query could reuse the old split through structural sharing.
    const { queryClient, ref } = await renderPanel(config, false);
    const reordered = {
      ...config,
      split: {
        groups: { n_splits: 3, col: "group" },
        blocks: { mode: "sliding", cutoffs: ["p1", "p3"], col: "time" },
        method: "blocked_group_kfold",
      },
    };
    expect(reordered).toEqual(config);
    await act(async () => {
      queryClient.setQueryData(queryKeys.config(), reordered);
      ref.current?.alignWithServer(reordered);
    });
    expect(queryClient.getQueryData(queryKeys.config())).toBe(reordered);
    await waitPastDebounce();
    expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
  });

  it("observes the stored config without fetching it", async () => {
    const { queryClient } = await renderPanel();
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: queryKeys.config() });
    });
    await waitPastDebounce();
    expect(mockFetchConfig).toHaveBeenCalledTimes(0);
    expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
  });
});
