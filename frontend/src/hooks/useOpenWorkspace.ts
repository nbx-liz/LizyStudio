import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import {
  dropWorkspaceCaches,
  readWorkspaceStatus,
  statusRequestOf,
  workspaceCacheContents,
} from "@/api/queries/useWorkspace";
import { queryKeys } from "@/api/queryKeys";
import type { WorkspaceStatus } from "@/api/workspace";

export function useOpenWorkspace() {
  const client = useQueryClient();
  const [opening, setOpening] = useState(0);
  const current = useRef(0);
  const [opened, setOpened] = useState<{
    key: number;
    status: WorkspaceStatus;
  } | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const open = async () => {
      let floor = 0;
      const status = await readWorkspaceStatus(controller.signal, (answer) => {
        const request = statusRequestOf(answer);
        if (request <= floor) return false;
        if (!answer.refit_running) return true;
        floor = request;
        return false;
      });
      if (controller.signal.aborted) return;
      const queryKey = queryKeys.workspaceStatus();
      if (workspaceCacheContents.get(client) !== status.contents_id) {
        await dropWorkspaceCaches(client);
      } else {
        // Even identical snapshots carry different status request numbers.
        client.removeQueries({ queryKey });
      }
      if (controller.signal.aborted) return;
      workspaceCacheContents.set(client, status.contents_id);
      client.setQueryData(queryKey, status);
      setOpened({ key: opening, status });
    };
    void open().catch((err) => {
      if (!controller.signal.aborted) console.warn("Workspace opening:", err);
    });
    return () => controller.abort();
  }, [client, opening]);

  const reopen = useCallback((key: number) => {
    if (current.current !== key) return;
    current.current += 1;
    toast.info(
      "The Workspace has changed. Showing its current data and settings.",
    );
    setOpening(current.current);
  }, []);

  return {
    opened: opened?.key === opening ? opened : null,
    reopen,
  };
}
