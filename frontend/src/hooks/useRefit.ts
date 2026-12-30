import { useQueryClient } from "@tanstack/react-query";
import { useLayoutEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import {
  getErrorCode,
  getErrorMessage,
  getValidationErrors,
  isWorkspaceLocked,
  summarizeValidationErrors,
} from "@/api/errors";
import { dropWorkspaceCaches } from "@/api/queries/useWorkspace";
import { loadJobIntoWorkspace } from "@/api/workspace";
import { LOCKED_MESSAGE } from "@/hooks/surfaceWriteFailure";
import { runRefit, whenWorkspaceWorkEnds } from "@/lib/workspace-work";

type Step = "idle" | "loading" | "confirming" | "replacing";

export function useRefit(jobId: string) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const mounted = useRef(false);
  const stepRef = useRef<Step>("idle");
  const [step, setStep] = useState<Step>("idle");

  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const moveTo = (next: Step) => {
    stepRef.current = next;
    if (mounted.current) setStep(next);
  };

  const load = async (replace: boolean) => {
    if (stepRef.current !== (replace ? "confirming" : "idle")) return;
    moveTo(replace ? "replacing" : "loading");
    try {
      await whenWorkspaceWorkEnds();
      if (!mounted.current) return;
      const answer = await runRefit(async () => {
        try {
          return await loadJobIntoWorkspace(jobId, replace);
        } finally {
          await dropWorkspaceCaches(client);
        }
      });
      if (answer.data === "loaded_changed") {
        toast.warning("The data has changed since this job ran.");
      }
      if (mounted.current) navigate("/");
    } catch (err) {
      if (
        !replace &&
        mounted.current &&
        getErrorCode(err) === "WORKSPACE_NOT_EMPTY"
      ) {
        moveTo("confirming");
        return;
      }
      moveTo("idle");
      if (isWorkspaceLocked(err)) {
        toast.info(LOCKED_MESSAGE);
        return;
      }
      const errors = getValidationErrors(err);
      const reason =
        errors !== null
          ? summarizeValidationErrors(errors)
          : getErrorMessage(err);
      toast.error(`Re-fit failed: ${reason}`);
    }
  };

  return {
    pending: step === "loading" || step === "replacing",
    confirming: step === "confirming" || step === "replacing",
    start: () => load(false),
    confirm: () => load(true),
    cancel: () => {
      if (stepRef.current === "confirming") moveTo("idle");
    },
  };
}
