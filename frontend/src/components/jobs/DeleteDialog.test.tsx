import {
  QueryClient,
  QueryClientProvider,
  useQuery,
} from "@tanstack/react-query";
import {
  cleanup,
  render as renderComponent,
  screen,
} from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/api/client";
import { queryKeys } from "@/api/queryKeys";
import { DeleteDialog } from "./DeleteDialog";

vi.mock("@/api/jobs", () => ({ deleteJob: vi.fn() }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const defaultProps = {
  open: true,
  onOpenChange: vi.fn(),
  jobId: "job-abc",
  jobNumber: 3,
  onDeleted: vi.fn(),
};

let queryClient: QueryClient;

function render(component: ReactElement) {
  return renderComponent(
    <QueryClientProvider client={queryClient}>{component}</QueryClientProvider>,
  );
}

describe("DeleteDialog", () => {
  beforeEach(() => {
    queryClient = new QueryClient();
  });
  afterEach(() => {
    cleanup();
    queryClient.clear();
    vi.clearAllMocks();
  });

  it('shows dialog title "Delete Job #3?" when open=true and jobNumber=3', () => {
    render(<DeleteDialog {...defaultProps} />);
    expect(screen.getByText("Delete Job #3?")).toBeInTheDocument();
  });

  it("shows warning text about action being irreversible", () => {
    render(<DeleteDialog {...defaultProps} />);
    expect(
      screen.getByText(/this action cannot be undone/i),
    ).toBeInTheDocument();
  });

  it("shows Cancel and Delete buttons", () => {
    render(<DeleteDialog {...defaultProps} />);
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Delete" })).toBeInTheDocument();
  });

  it("does not render content when open=false", () => {
    render(<DeleteDialog {...defaultProps} open={false} />);
    expect(screen.queryByText("Delete Job #3?")).not.toBeInTheDocument();
  });

  it("calls deleteJob and onDeleted on successful delete", async () => {
    const { deleteJob } = await import("@/api/jobs");
    (deleteJob as ReturnType<typeof vi.fn>).mockResolvedValue(undefined);

    render(<DeleteDialog {...defaultProps} />);
    const deleteButton = screen.getByRole("button", { name: "Delete" });

    const { fireEvent, waitFor } = await import("@testing-library/react");
    fireEvent.click(deleteButton);

    await waitFor(() => {
      expect(deleteJob).toHaveBeenCalledWith("job-abc");
      expect(defaultProps.onDeleted).toHaveBeenCalledTimes(1);
      expect(defaultProps.onOpenChange).toHaveBeenCalledWith(false);
    });
  });

  const stoppingMessage =
    "Job job-abc is still stopping, so nothing was deleted. Try again in a moment.";

  it.each([
    [
      new ApiError(409, {
        error: { code: "JOB_STOPPING", message: stoppingMessage },
      }),
      stoppingMessage,
    ],
    [new ApiError(500, null), "Failed to delete job"],
  ])("shows error toast on delete failure (%s)", async (error, message) => {
    const { deleteJob } = await import("@/api/jobs");
    (deleteJob as ReturnType<typeof vi.fn>).mockRejectedValue(error);
    const { toast } = await import("sonner");
    const invalidate = vi.spyOn(queryClient, "invalidateQueries");
    const fetchJobs = vi.fn(async () => []);

    function JobsListObserver() {
      useQuery({ queryKey: queryKeys.jobs(), queryFn: fetchJobs });
      return null;
    }

    render(
      <>
        <JobsListObserver />
        <DeleteDialog {...defaultProps} />
      </>,
    );
    const deleteButton = screen.getByRole("button", { name: "Delete" });

    const { fireEvent, waitFor } = await import("@testing-library/react");
    await waitFor(() => {
      expect(queryClient.getQueryData(queryKeys.jobs())).toEqual([]);
      expect(fetchJobs).toHaveBeenCalledTimes(1);
    });
    fireEvent.click(deleteButton);

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith(message);
      expect(toast.error).toHaveBeenCalledTimes(1);
      expect(fetchJobs).toHaveBeenCalledTimes(2);
      expect(queryClient.getQueryState(queryKeys.jobs())?.fetchStatus).toBe(
        "idle",
      );
      expect(invalidate).toHaveBeenCalledWith({ queryKey: queryKeys.jobs() });
      expect(invalidate).toHaveBeenCalledTimes(1);
    });
    expect(defaultProps.onDeleted).toHaveBeenCalledTimes(0);
    expect(defaultProps.onOpenChange).toHaveBeenCalledTimes(0);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("calls onOpenChange(false) when Cancel is clicked", async () => {
    render(<DeleteDialog {...defaultProps} />);
    const cancelButton = screen.getByRole("button", { name: "Cancel" });

    const { fireEvent } = await import("@testing-library/react");
    fireEvent.click(cancelButton);

    expect(defaultProps.onOpenChange).toHaveBeenCalledWith(false);
  });

  it("shows success toast with job number on successful delete", async () => {
    const { deleteJob } = await import("@/api/jobs");
    (deleteJob as ReturnType<typeof vi.fn>).mockResolvedValue(undefined);
    const { toast } = await import("sonner");

    render(<DeleteDialog {...defaultProps} />);
    const deleteButton = screen.getByRole("button", { name: "Delete" });

    const { fireEvent, waitFor } = await import("@testing-library/react");
    fireEvent.click(deleteButton);

    await waitFor(() => {
      expect(toast.success).toHaveBeenCalledWith("Job #3 deleted");
    });
  });

  // ---------------------------------------------------------------
  // H-0067: cascade checkbox for deleting descendants.
  // ---------------------------------------------------------------

  it("hides the cascade checkbox when descendantCount is 0", () => {
    render(<DeleteDialog {...defaultProps} descendantCount={0} />);
    expect(
      screen.queryByRole("checkbox", { name: /cascade/i }),
    ).not.toBeInTheDocument();
  });

  it("shows the cascade checkbox when descendantCount is > 0", () => {
    render(<DeleteDialog {...defaultProps} descendantCount={2} />);
    expect(
      screen.getByText(/also delete 2 descendant jobs \(cascade\)/i),
    ).toBeInTheDocument();
  });

  it("shows the singular form when descendantCount is 1", () => {
    render(<DeleteDialog {...defaultProps} descendantCount={1} />);
    expect(
      screen.getByText(/also delete 1 descendant job \(cascade\)/i),
    ).toBeInTheDocument();
  });

  it("calls deleteJob without cascade option when checkbox unchecked", async () => {
    const { deleteJob } = await import("@/api/jobs");
    (deleteJob as ReturnType<typeof vi.fn>).mockResolvedValue({});

    render(<DeleteDialog {...defaultProps} descendantCount={2} />);
    const { fireEvent, waitFor } = await import("@testing-library/react");
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));

    await waitFor(() => {
      expect(deleteJob).toHaveBeenCalledWith("job-abc");
    });
  });

  it("calls deleteJob with cascade=true when checkbox checked", async () => {
    const { deleteJob } = await import("@/api/jobs");
    (deleteJob as ReturnType<typeof vi.fn>).mockResolvedValue({
      removed_job_ids: ["job-abc", "job-child-1", "job-child-2"],
    });

    render(<DeleteDialog {...defaultProps} descendantCount={2} />);
    const { fireEvent, waitFor } = await import("@testing-library/react");
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));

    await waitFor(() => {
      expect(deleteJob).toHaveBeenCalledWith("job-abc", { cascade: true });
    });
  });

  it("shows cascade success toast with descendant count", async () => {
    const { deleteJob } = await import("@/api/jobs");
    (deleteJob as ReturnType<typeof vi.fn>).mockResolvedValue({
      removed_job_ids: ["job-abc", "job-child-1", "job-child-2"],
    });
    const { toast } = await import("sonner");

    render(<DeleteDialog {...defaultProps} descendantCount={2} />);
    const { fireEvent, waitFor } = await import("@testing-library/react");
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));

    await waitFor(() => {
      expect(toast.success).toHaveBeenCalledWith(
        "Job #3 and 2 descendant(s) deleted",
      );
    });
  });
});
