import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FoldPreview } from "./FoldPreview";

const mockFetchSplitPreview = vi.fn();

vi.mock("@/api/workspace", () => ({
  fetchSplitPreview: (...args: unknown[]) => mockFetchSplitPreview(...args),
}));

const kfoldPreview = {
  strategy: "kfold",
  n_splits: 5,
  folds: [
    { fold: 0, train_size: 800, valid_size: 200 },
    { fold: 1, train_size: 800, valid_size: 200 },
    { fold: 2, train_size: 800, valid_size: 200 },
    { fold: 3, train_size: 800, valid_size: 200 },
    { fold: 4, train_size: 800, valid_size: 200 },
  ],
};

describe("FoldPreview", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    cleanup();
  });

  it("renders nothing when disabled", () => {
    const { container } = render(
      <FoldPreview enabled={false} cvKey="kfold-5" debounceMs={0} />,
    );
    expect(container.firstChild).toBeNull();
  });

  it("renders fold preview with summary badge and table after fetch", async () => {
    mockFetchSplitPreview.mockResolvedValue(kfoldPreview);
    render(<FoldPreview enabled={true} cvKey="kfold-5" debounceMs={0} />);

    await waitFor(() => {
      expect(screen.getByTestId("fold-preview")).toBeInTheDocument();
    });

    // Summary badge
    expect(screen.getByTestId("fold-summary")).toHaveTextContent(
      "Total: 5 folds (kfold)",
    );

    // Flow diagram
    expect(screen.getByTestId("fold-flow")).toBeInTheDocument();

    // Table rows — 5 folds
    const rows = screen.getAllByRole("row");
    // 1 header row + 5 data rows
    expect(rows).toHaveLength(6);
  });

  it("shows empty message when folds array is empty", async () => {
    mockFetchSplitPreview.mockResolvedValue({
      strategy: "blocked_group_kfold",
      n_splits: 5,
      folds: [],
    });
    render(<FoldPreview enabled={true} cvKey="blocked" debounceMs={0} />);

    await waitFor(() => {
      expect(screen.getByTestId("fold-preview-empty")).toBeInTheDocument();
    });
  });

  it("counts the listed folds when purging removes a fold", async () => {
    mockFetchSplitPreview.mockResolvedValue({
      strategy: "purged_time_series",
      n_splits: 4,
      folds: [
        { fold: 0, train_size: 15, valid_size: 20 },
        { fold: 1, train_size: 35, valid_size: 20 },
        { fold: 2, train_size: 55, valid_size: 20 },
      ],
    });
    render(<FoldPreview enabled={true} cvKey="purged" debounceMs={0} />);

    await waitFor(() => {
      expect(screen.getByTestId("fold-summary")).toHaveTextContent(
        "Total: 3 folds (purged_time_series)",
      );
    });
  });

  it("shows error message on fetch failure", async () => {
    mockFetchSplitPreview.mockRejectedValue(new Error("No config"));
    render(<FoldPreview enabled={true} cvKey="error" debounceMs={0} />);

    await waitFor(() => {
      expect(screen.getByTestId("fold-preview-error")).toHaveTextContent(
        "No config",
      );
    });
  });

  it("debounces fetch by configured delay", async () => {
    mockFetchSplitPreview.mockResolvedValue(kfoldPreview);
    // Use a 100ms debounce to test the delay behaviour with real timers
    render(<FoldPreview enabled={true} cvKey="kfold-5" debounceMs={100} />);

    // Immediately after render, fetch should not have been called yet
    expect(mockFetchSplitPreview).not.toHaveBeenCalled();

    // After the debounce, it should be called
    await waitFor(() => {
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
    });
  });

  it("refetches when cvKey changes", async () => {
    mockFetchSplitPreview.mockResolvedValue(kfoldPreview);
    const { rerender } = render(
      <FoldPreview enabled={true} cvKey="kfold-5" debounceMs={0} />,
    );

    await waitFor(() => {
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
    });

    rerender(<FoldPreview enabled={true} cvKey="kfold-10" debounceMs={0} />);

    await waitFor(() => {
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(2);
    });
  });

  it.each(["response", "error"])(
    "shows loading as soon as the key changes after a previous %s",
    async (previous) => {
      if (previous === "response") {
        mockFetchSplitPreview.mockResolvedValue(kfoldPreview);
      } else {
        mockFetchSplitPreview.mockRejectedValueOnce(new Error("Old error"));
      }
      const { rerender } = render(
        <FoldPreview enabled={true} cvKey="kfold-5" debounceMs={100} />,
      );
      await screen.findByTestId(
        previous === "response" ? "fold-preview" : "fold-preview-error",
      );
      rerender(
        <FoldPreview enabled={true} cvKey="kfold-10" debounceMs={100} />,
      );

      expect(screen.queryByTestId("fold-preview")).toBeNull();
      expect(screen.queryByTestId("fold-preview-error")).toBeNull();
      expect(screen.getByTestId("fold-preview-loading")).toBeInTheDocument();
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
    },
  );

  it.each(["response", "error"])(
    "ignores a late %s after the new key has answered",
    async (outcome) => {
      let releaseOld: () => void = () => {
        throw new Error("old request did not start");
      };
      let releaseNew: () => void = () => {
        throw new Error("new request did not start");
      };
      const newer = {
        strategy: "holdout",
        n_splits: 1,
        folds: kfoldPreview.folds.slice(0, 1),
      };
      mockFetchSplitPreview.mockImplementationOnce(
        () =>
          new Promise((resolve, reject) => {
            releaseOld = () => {
              if (outcome === "response") resolve(kfoldPreview);
              else reject(new Error("Old error"));
            };
          }),
      );
      mockFetchSplitPreview.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            releaseNew = () => resolve(newer);
          }),
      );
      const { rerender } = render(
        <FoldPreview enabled={true} cvKey="kfold-5" debounceMs={0} />,
      );
      await waitFor(() =>
        expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1),
      );
      rerender(<FoldPreview enabled={true} cvKey="holdout" debounceMs={0} />);
      await waitFor(() =>
        expect(mockFetchSplitPreview).toHaveBeenCalledTimes(2),
      );
      await act(async () => releaseNew());
      expect(screen.getByTestId("fold-summary")).toHaveTextContent(
        "Total: 1 folds (holdout)",
      );
      await act(async () => releaseOld());
      expect(screen.getByTestId("fold-summary")).toHaveTextContent(
        "Total: 1 folds (holdout)",
      );
      expect(screen.queryByTestId("fold-preview-error")).toBeNull();
    },
  );

  it("requests the same key again when re-enabled", async () => {
    mockFetchSplitPreview.mockResolvedValue(kfoldPreview);
    const { container, rerender } = render(
      <FoldPreview enabled={true} cvKey="kfold-5" debounceMs={0} />,
    );
    await screen.findByTestId("fold-summary");
    expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
    rerender(<FoldPreview enabled={false} cvKey="kfold-5" debounceMs={0} />);
    expect(container.firstChild).toBeNull();
    rerender(<FoldPreview enabled={true} cvKey="kfold-5" debounceMs={0} />);
    await screen.findByTestId("fold-summary");
    expect(mockFetchSplitPreview).toHaveBeenCalledTimes(2);
  });

  describe("preview display during debounce", () => {
    beforeEach(() => {
      vi.useFakeTimers();
    });

    afterEach(() => {
      cleanup();
      vi.useRealTimers();
    });

    async function advance(ms: number) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });
    }

    it("shows empty until the first request starts, then loading until it answers", async () => {
      let release: () => void = () => {
        throw new Error("request did not start");
      };
      mockFetchSplitPreview.mockImplementation(
        () =>
          new Promise((resolve) => {
            release = () => resolve(kfoldPreview);
          }),
      );
      render(<FoldPreview enabled={true} cvKey="kfold-5" />);

      expect(screen.getByTestId("fold-preview-empty")).toBeInTheDocument();
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(0);
      await advance(499);
      expect(screen.getByTestId("fold-preview-empty")).toBeInTheDocument();
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(0);
      await advance(1);
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("fold-preview-loading")).toBeInTheDocument();
      expect(screen.queryByTestId("fold-preview-empty")).toBeNull();
      await act(async () => release());
      expect(screen.getByTestId("fold-preview")).toBeInTheDocument();
    });

    it("shows empty again before the first request after re-enabling", async () => {
      mockFetchSplitPreview.mockResolvedValue(kfoldPreview);
      const { container, rerender } = render(
        <FoldPreview enabled={true} cvKey="kfold-5" />,
      );
      await advance(500);
      expect(screen.getByTestId("fold-preview")).toBeInTheDocument();
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
      rerender(<FoldPreview enabled={false} cvKey="kfold-5" />);
      expect(container.firstChild).toBeNull();
      rerender(<FoldPreview enabled={true} cvKey="kfold-5" />);

      expect(screen.getByTestId("fold-preview-empty")).toBeInTheDocument();
      expect(screen.queryByTestId("fold-preview")).toBeNull();
      await advance(499);
      expect(screen.getByTestId("fold-preview-empty")).toBeInTheDocument();
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
      await advance(1);
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(2);
      expect(screen.getByTestId("fold-preview")).toBeInTheDocument();
    });

    it("stays empty when the key changes before the first request", async () => {
      mockFetchSplitPreview.mockResolvedValue(kfoldPreview);
      const { rerender } = render(
        <FoldPreview enabled={true} cvKey="kfold-10" />,
      );
      await advance(250);
      rerender(<FoldPreview enabled={true} cvKey="kfold-5" />);

      expect(screen.getByTestId("fold-preview-empty")).toBeInTheDocument();
      await advance(499);
      expect(screen.getByTestId("fold-preview-empty")).toBeInTheDocument();
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(0);
      await advance(1);
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("fold-preview")).toBeInTheDocument();
    });

    it("stays loading through a key change while the first request is pending", async () => {
      let releaseOld: () => void = () => {
        throw new Error("old request did not start");
      };
      mockFetchSplitPreview.mockImplementation(
        () =>
          new Promise((resolve) => {
            releaseOld = () => resolve(kfoldPreview);
          }),
      );
      const { rerender } = render(
        <FoldPreview enabled={true} cvKey="kfold-5" />,
      );
      await advance(500);
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("fold-preview-loading")).toBeInTheDocument();
      mockFetchSplitPreview.mockResolvedValue({
        strategy: "holdout",
        n_splits: 1,
        folds: kfoldPreview.folds.slice(0, 1),
      });
      rerender(<FoldPreview enabled={true} cvKey="holdout" />);
      expect(screen.getByTestId("fold-preview-loading")).toBeInTheDocument();
      await act(async () => releaseOld());
      await advance(499);
      expect(screen.getByTestId("fold-preview-loading")).toBeInTheDocument();
      expect(screen.queryByTestId("fold-preview")).toBeNull();
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
      await advance(1);
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(2);
      expect(screen.getByTestId("fold-summary")).toHaveTextContent(
        "Total: 1 folds (holdout)",
      );
    });

    it("stays loading if the key changes back during debounce", async () => {
      mockFetchSplitPreview.mockResolvedValue(kfoldPreview);
      const { rerender } = render(
        <FoldPreview enabled={true} cvKey="kfold-5" />,
      );
      await advance(500);
      expect(screen.getByTestId("fold-preview")).toBeInTheDocument();
      rerender(<FoldPreview enabled={true} cvKey="holdout" />);
      expect(screen.getByTestId("fold-preview-loading")).toBeInTheDocument();
      await advance(250);
      rerender(<FoldPreview enabled={true} cvKey="kfold-5" />);
      expect(screen.getByTestId("fold-preview-loading")).toBeInTheDocument();
      await advance(499);
      expect(screen.getByTestId("fold-preview-loading")).toBeInTheDocument();
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
      await advance(1);
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(2);
      expect(screen.getByTestId("fold-preview")).toBeInTheDocument();
    });

    it("shows empty after the request answers with no folds", async () => {
      mockFetchSplitPreview.mockResolvedValue({ ...kfoldPreview, folds: [] });
      render(<FoldPreview enabled={true} cvKey="kfold-5" />);
      await advance(500);
      expect(mockFetchSplitPreview).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("fold-preview-empty")).toBeInTheDocument();
      expect(screen.queryByTestId("fold-preview-loading")).toBeNull();
    });
  });
});
