import { RotateCcw } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useRefit } from "@/hooks/useRefit";

interface RefitActionButtonProps {
  jobId: string;
  jobNumber: number;
}

export function RefitActionButton({
  jobId,
  jobNumber,
}: RefitActionButtonProps) {
  const { pending, confirming, start, confirm, cancel } = useRefit(jobId);
  return (
    <Dialog open={confirming} onOpenChange={(open) => !open && cancel()}>
      <Button variant="outline" size="sm" onClick={start} disabled={pending}>
        <RotateCcw className="mr-1 h-3 w-3" />
        Re-fit
      </Button>
      <DialogContent showCloseButton={false}>
        <DialogHeader>
          <DialogTitle>Replace the Workspace?</DialogTitle>
          <DialogDescription>
            This replaces the Workspace data and settings with those of Job #
            {jobNumber}. Undo cannot bring them back. The Tune tab settings
            stay.
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" onClick={cancel} disabled={pending}>
            Cancel
          </Button>
          <Button variant="destructive" onClick={confirm} disabled={pending}>
            {pending ? "Replacing..." : "Replace"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
