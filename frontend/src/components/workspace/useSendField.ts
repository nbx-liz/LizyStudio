import { useCallback, useRef } from "react";

/** The displayed value can be stale while a save of the field is unanswered. */
export function useSendField() {
  const unanswered = useRef(new Map<string, number>());

  return useCallback((field: string, changed: boolean, send: () => unknown) => {
    const saves = unanswered.current;
    if (!changed && !saves.has(field)) return;

    const result = send();
    if (!(result instanceof Promise)) return;

    saves.set(field, (saves.get(field) ?? 0) + 1);
    const settle = () => {
      const remaining = (saves.get(field) ?? 0) - 1;
      if (remaining > 0) saves.set(field, remaining);
      else saves.delete(field);
    };
    void result.then(settle, settle);
  }, []);
}
