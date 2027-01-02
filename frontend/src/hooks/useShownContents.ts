import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useLayoutEffect, useRef } from "react";
import { isWorkspaceReplaced } from "@/api/errors";
import { workspaceCacheContents } from "@/api/queries/useWorkspace";

export function useShownContents(initialId: string, reopen: () => void) {
  const client = useQueryClient();
  const shown = useRef(initialId);
  const mounted = useRef(false);
  const replaced = useRef(false);

  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const isMounted = useCallback(() => mounted.current, []);
  const ownsCache = useCallback(
    () => workspaceCacheContents.get(client) === shown.current,
    [client],
  );
  const stillCurrent = useCallback(
    (loadedId?: string) => {
      const cached = workspaceCacheContents.get(client);
      // The load's own handover can leave the cache unnamed.
      return (
        cached === shown.current ||
        (loadedId !== undefined &&
          (cached === undefined || cached === loadedId))
      );
    },
    [client],
  );
  const adopt = useCallback(
    (id: string) => {
      if (!mounted.current) return;
      shown.current = id;
      workspaceCacheContents.set(client, id);
    },
    [client],
  );
  const send = useCallback(
    async <T>(request: (id: string) => Promise<T>): Promise<T> => {
      try {
        return await request(shown.current);
      } catch (err) {
        if (isWorkspaceReplaced(err)) {
          replaced.current = true;
          if (mounted.current) reopen();
        }
        throw err;
      }
    },
    [reopen],
  );

  return { shown, isMounted, ownsCache, stillCurrent, replaced, adopt, send };
}
