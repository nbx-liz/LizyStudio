import { act, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { page } from "@/test/replacementMocks";
import {
  BASE,
  freshPageForEachTest,
  OPERATIONS,
  openPage,
  perform,
} from "@/test/replacementPage";
import { server } from "@/test/workspaceServer";

vi.mock("sonner", async () =>
  (await import("@/test/replacementMocks")).toastMock(),
);
vi.mock("@/api/workspace", async () =>
  (await import("@/test/replacementMocks")).workspaceMock(),
);
vi.mock("@/api/files", async () => {
  return (await import("@/test/workspaceServer")).filesApi;
});
vi.mock("@/components/ui/resizable", async () =>
  (await import("@/test/replacementMocks")).resizableMock(),
);
vi.mock("@/hooks/useConfigHistory", async (original) =>
  (await import("@/test/replacementMocks")).historyMock(await original()),
);
vi.mock("@/components/workspace/PlotlyChart", () => ({
  PlotlyChart: () => null,
}));
vi.mock("@/components/workspace/ResultsPanel", async () =>
  (await import("@/test/replacementMocks")).resultsPanelMock(),
);

freshPageForEachTest();

// Apply to Fit also merges the job's learning rate and clears the explicit
// inner validation marker. Start with those values already stored.
const from = {
  ...BASE,
  model: {
    ...BASE.model,
    params: { ...BASE.model.params, learning_rate: 0.05, num_leaves: 31 },
  },
  training: {
    early_stopping: {
      ...BASE.training.early_stopping,
      inner_valid_explicit: false,
    },
  },
};
const modelOnly = {
  ...from,
  model: {
    ...from.model,
    params: { ...from.model.params, num_leaves: 77 },
  },
};
const splitChanged = {
  ...modelOnly,
  split: { ...from.split, n_splits: 3 },
};

const debounce = () =>
  act(() => new Promise((resolve) => setTimeout(resolve, 600)));

function countPreviews() {
  const preview = vi.fn(async () => {
    const { n_splits } = server.config.split as typeof from.split;
    return {
      strategy: "kfold",
      n_splits,
      folds: Array.from({ length: n_splits }, (_, fold) => ({
        fold,
        train_size: 80,
        valid_size: 20,
      })),
    };
  });
  page.foldPreview = preview;
  return preview;
}

describe.each(OPERATIONS)("%s", (operation) => {
  it("keeps the preview when only the model changes", async () => {
    const preview = countPreviews();
    await openPage(modelOnly, from);
    await debounce();
    expect(preview).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("fold-summary")).toHaveTextContent(
      "Total: 5 folds (kfold)",
    );
    expect(server.config).toEqual(from);

    await perform(operation);

    expect(server.sent).toHaveLength(1);
    expect(server.config.split).toEqual(from.split);
    expect(server.config).toEqual(modelOnly);
    await debounce();
    expect(preview).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("fold-summary")).toHaveTextContent(
      "Total: 5 folds (kfold)",
    );
  });

  it("fetches exactly once when the split changes", async () => {
    const preview = countPreviews();
    await openPage(splitChanged, from);
    await debounce();
    expect(preview).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("fold-summary")).toHaveTextContent(
      "Total: 5 folds (kfold)",
    );

    await perform(operation);

    expect(server.sent).toHaveLength(1);
    expect(server.config.split).toEqual(splitChanged.split);
    expect(screen.queryByTestId("fold-summary")).toBeNull();
    expect(preview).toHaveBeenCalledTimes(1);
    await debounce();
    expect(preview).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId("fold-summary")).toHaveTextContent(
      "Total: 3 folds (kfold)",
    );
  });
});
