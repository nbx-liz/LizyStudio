import { hashKey, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { queryKeys } from "@/api/queryKeys";
import type { ValidationEntry } from "@/api/types";

function configJson(config: Record<string, unknown>) {
  return JSON.stringify(config, (_key, value: unknown) => {
    if (value === null || typeof value !== "object" || Array.isArray(value)) {
      return value;
    }
    const object = value as Record<string, unknown>;
    const keys = Object.keys(object).sort();
    return Object.fromEntries(keys.map((key) => [key, object[key]]));
  });
}

export function useTuneRefusal(
  config: Record<string, unknown> | undefined,
  locked: boolean,
) {
  const queryClient = useQueryClient();
  const [refusal, setRefusal] = useState<{
    entries: ValidationEntry[];
    sentJson: string;
  } | null>(null);
  const readAfterRefusal = useRef(false);

  useEffect(() => {
    const configHash = hashKey(queryKeys.config());
    // The cache keeps its object for an equal answer, and two answers can
    // share a render. Compare successful cache updates as they arrive.
    return queryClient.getQueryCache().subscribe((event) => {
      if (event.type !== "updated" || event.query.queryHash !== configHash) {
        return;
      }
      if (event.action.type === "fetch") {
        readAfterRefusal.current = true;
      }
      // A read sent before the refusal can still return the pre-Tune config.
      if (
        event.action.type === "success" &&
        (event.action.manual || readAfterRefusal.current)
      ) {
        const cached = event.query.state.data as Record<string, unknown>;
        const json = configJson(cached);
        setRefusal((current) => (current?.sentJson === json ? current : null));
      }
    });
  }, [queryClient]);

  const refuse = useCallback(
    (entries: ValidationEntry[], sent: Record<string, unknown>) => {
      readAfterRefusal.current = false;
      setRefusal({ entries, sentJson: configJson(sent) });
    },
    [],
  );
  const clear = useCallback(() => setRefusal(null), []);

  let entries: ValidationEntry[] | null = null;
  if (refusal && !locked) {
    if (config && configJson(config) === refusal.sentJson) {
      entries = refusal.entries;
    } else {
      setRefusal(null);
    }
  }
  return { entries, refuse, clear };
}
