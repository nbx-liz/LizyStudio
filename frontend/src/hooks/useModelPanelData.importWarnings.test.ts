import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useModelPanelData } from "./useModelPanelData";

// All API calls are mocked — we only need to prove the hook wires them
// into the right query keys and computes the right derived state.
vi.mock("@/api/workspace", () => ({
  fetchBackends: vi
    .fn()
    .mockResolvedValue([{ name: "lizyml", version: "0.1" }]),
  fetchColumns: vi
    .fn()
    .mockResolvedValue({ columns: [{ name: "a", suggested_excluded: false }] }),
  fetchConfig: vi.fn().mockResolvedValue({ model: {} }),
  fetchConfigSchema: vi.fn().mockResolvedValue({ type: "object" }),
  fetchUiSchema: vi.fn().mockResolvedValue({}),
  getConfigDownloadUrl: vi.fn().mockReturnValue("/api/config/download"),
  // PUT /config returns { config, validation_errors } per
  // ConfigUpdateResponse on a 200, and throws a 422 ApiError when it
  // refuses the body (P-0110). Default mock simulates a successful save.
  // P-0124: `config` is the stored view, which the hook caches; the
  // default stands for a server whose view equals the body. Tests of the
  // answer-is-the-view rule stub an answer that differs from the body.
  updateConfig: vi.fn(async (body: Record<string, unknown>) => ({
    config: body,
    validation_errors: [],
  })),
  uploadConfig: vi.fn().mockResolvedValue({ validation_errors: [] }),
  validateConfig: vi.fn().mockResolvedValue({ errors: [] }),
}));

import { updateConfig, uploadConfig } from "@/api/workspace";
import { createControllableFunnel } from "@/test/fakeFunnel";

function makeWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return {
    queryClient,
    wrapper: ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client: queryClient }, children),
  };
}

beforeEach(() => vi.clearAllMocks());

import { toast } from "sonner";

describe("import warning toast", () => {
  afterEach(() => vi.restoreAllMocks());
  it.each([
    { paths: [], message: null },
    { paths: ["evaluation.metrics"], message: null },
    {
      paths: [
        "tuning.model_params",
        "evaluation.metrics",
        "tuning.optuna.params.timeout",
      ],
      message:
        "Config imported. Not used: tuning.model_params, tuning.optuna.params.timeout",
    },
  ])("reports unused Tune settings for $paths", async ({ paths, message }) => {
    const success = vi.spyOn(toast, "success");
    const warning = vi.spyOn(toast, "warning");
    vi.mocked(uploadConfig).mockResolvedValueOnce({
      config: {},
      validation_errors: paths.map((path) => ({
        path,
        severity: "warning",
        message: "Unused",
        suggested_fix: null,
      })),
    });
    const { wrapper } = makeWrapper();
    const { result } = renderHook(() => useModelPanelData({ hasData: true }), {
      wrapper,
    });
    await waitFor(() => expect(result.current.config).toBeDefined());
    await act(async () => {
      await result.current.handleImport(new File(["{}"], "config.json"));
    });
    expect(warning).toHaveBeenCalledTimes(message === null ? 0 : 1);
    expect(success).toHaveBeenCalledTimes(message === null ? 1 : 0);
    if (message === null)
      expect(success).toHaveBeenCalledWith("Config imported");
    else expect(warning).toHaveBeenCalledWith(message);
  });
});

describe.each([false, true])(
  "preset warning toast (funnel=%s)",
  (viaFunnel) => {
    afterEach(() => {
      vi.restoreAllMocks();
      localStorage.clear();
    });

    it.each([
      { paths: [], message: null },
      { paths: ["evaluation.metrics"], message: null },
      {
        paths: [
          "tuning.model_params",
          "evaluation.metrics",
          "tuning.optuna.params.timeout",
        ],
        message:
          'Preset "legacy" loaded. Not used: tuning.model_params, tuning.optuna.params.timeout',
      },
    ])(
      "reports unused Tune settings for $paths",
      async ({ paths, message }) => {
        localStorage.setItem(
          "lizystudio-config-presets",
          JSON.stringify([
            {
              name: "legacy",
              config: { model: { params: {} }, tuning: { model_params: {} } },
              createdAt: "2026-12-28",
            },
          ]),
        );
        const success = vi.spyOn(toast, "success");
        const warning = vi.spyOn(toast, "warning");
        const saved = {
          config: { model: { params: {} } },
          validation_errors: paths.map((path) => ({
            path,
            severity: "warning" as const,
            message: "Unused",
            suggested_fix: null,
          })),
        };
        const { funnel, enqueueWrite } = createControllableFunnel(() => ({
          ok: true,
          saved,
        }));
        if (!viaFunnel) vi.mocked(updateConfig).mockResolvedValueOnce(saved);
        const { wrapper } = makeWrapper();
        const { result } = renderHook(
          () =>
            useModelPanelData({
              hasData: true,
              writeFunnel: viaFunnel ? funnel : null,
            }),
          { wrapper },
        );
        await waitFor(() => expect(result.current.config).toBeDefined());
        await act(async () => {
          await result.current.handleLoadPreset("legacy");
        });
        expect(enqueueWrite).toHaveBeenCalledTimes(viaFunnel ? 1 : 0);
        expect(updateConfig).toHaveBeenCalledTimes(viaFunnel ? 0 : 1);
        expect(warning).toHaveBeenCalledTimes(message === null ? 0 : 1);
        expect(success).toHaveBeenCalledTimes(message === null ? 1 : 0);
        if (message === null)
          expect(success).toHaveBeenCalledWith('Preset "legacy" loaded');
        else expect(warning).toHaveBeenCalledWith(message);
      },
    );
  },
);
