import { useCallback, useState } from "react";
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
  const [refusal, setRefusal] = useState<{
    entries: ValidationEntry[];
    sentJson: string;
  } | null>(null);
  const refuse = useCallback(
    (entries: ValidationEntry[], sent: Record<string, unknown>) => {
      setRefusal({ entries, sentJson: configJson(sent) });
    },
    [],
  );
  const clear = useCallback(() => setRefusal(null), []);

  let entries: ValidationEntry[] | null = null;
  if (!locked && refusal) {
    if (config && configJson(config) === refusal.sentJson) {
      entries = refusal.entries;
    } else {
      // Forget the refusal on the first unlocked render with a changed config.
      setRefusal(null);
    }
  }
  return { entries, refuse, clear };
}
