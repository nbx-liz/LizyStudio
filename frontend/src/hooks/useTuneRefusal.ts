import { useCallback, useLayoutEffect, useRef, useState } from "react";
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
  const configRef = useRef(config);
  useLayoutEffect(() => {
    configRef.current = config;
  }, [config]);

  const [refusal, setRefusal] = useState<{
    entries: ValidationEntry[];
    sentJson: string;
    configAtRefusal: Record<string, unknown> | undefined;
  } | null>(null);
  const refuse = useCallback(
    (entries: ValidationEntry[], sent: Record<string, unknown>) => {
      // The page may still hold the pre-launch config until the unlock read.
      setRefusal({
        entries,
        sentJson: configJson(sent),
        configAtRefusal: configRef.current,
      });
    },
    [],
  );
  const clear = useCallback(() => setRefusal(null), []);

  let entries: ValidationEntry[] | null = null;
  const waitingForConfig =
    locked && config !== undefined && config === refusal?.configAtRefusal;
  if (refusal && !waitingForConfig) {
    if (!config || configJson(config) !== refusal.sentJson) {
      // A changed or missing config clears the refusal even while locked.
      setRefusal(null);
    } else if (!locked) {
      entries = refusal.entries;
    }
  }
  return { entries, refuse, clear };
}
