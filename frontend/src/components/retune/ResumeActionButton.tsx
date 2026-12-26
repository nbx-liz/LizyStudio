import { PlayCircle } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { getErrorMessage } from "@/api/errors";
import { useResumeJob } from "@/api/queries";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { useWorkspaceLockState } from "@/hooks/workspaceLockContext";

export interface ResumeActionButtonProps {
  /** Parent Tune Job id (must be in `failed` state). */
  jobId: string;
  /**
   * When the failed job has no saved checkpoint the button renders
   * disabled with a tooltip explaining why.
   */
  hasCheckpoint?: boolean;
  /** Optional reason the action is disabled. */
  disabledReason?: string | null;
  /**
   * Called with the newly-created child job id as soon as the resume
   * POST succeeds. Used by the parent view to switch the Workspace
   * selection over to the child (H-0062).
   */
  onStarted?: (childJobId: string) => void;
}

export function ResumeActionButton({
  jobId,
  hasCheckpoint = true,
  disabledReason,
  onStarted,
}: ResumeActionButtonProps) {
  const [open, setOpen] = useState(false);

  // P-0129: the Workspace's lock; a page without one never locks here.
  const { configLocked, launch } = useWorkspaceLockState();
  const disabled = !hasCheckpoint || disabledReason != null || configLocked;
  const tooltip =
    disabledReason ??
    (hasCheckpoint
      ? undefined
      : "This failed job has no saved checkpoint to resume from");

  const mutation = useResumeJob();
  const handleStart = () => {
    if (configLocked) return;
    launch(() =>
      mutation.mutateAsync(
        { jobId, body: {} },
        {
          onSuccess: (res) => {
            toast.success(`Resume started (${res.job_id})`);
            setOpen(false);
            onStarted?.(res.job_id);
          },
        },
      ),
    ).catch((err: unknown) => {
      toast.error(`Resume failed: ${getErrorMessage(err)}`);
    });
  };

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button
          variant="default"
          size="sm"
          disabled={disabled}
          title={tooltip}
          aria-label="Resume tuning from checkpoint"
        >
          <PlayCircle className="mr-1 h-3 w-3" />
          Resume
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Resume this failed tune</DialogTitle>
          <DialogDescription>
            Continues the study of this Tune and runs the trials that are left.
            If every trial has already run, only the final training runs. A new
            job is created, so this failed job stays in the history.
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" onClick={() => setOpen(false)}>
            Cancel
          </Button>
          <Button
            disabled={mutation.isPending || configLocked}
            onClick={handleStart}
          >
            {mutation.isPending ? "Starting..." : "Start Resume"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
