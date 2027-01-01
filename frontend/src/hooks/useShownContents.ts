import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useLayoutEffect, useRef } from "react";
import { isWorkspaceReplaced } from "@/api/errors";
import { workspaceCacheContents } from "@/api/queries/useWorkspace";

export function useShownContents(initialId: string, reopen: () => void) {
  const client = useQueryClient();
  const shown = useRef(initialId);
  const mounted = useRef(false);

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
        if (mounted.current && isWorkspaceReplaced(err)) reopen();
        throw err;
      }
    },
    [reopen],
  );

  return { shown, isMounted, ownsCache, adopt, send };
}
