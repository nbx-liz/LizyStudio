/** P-0131: when the write of an operation that replaces the config ends. */
import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { useConfigReplacement } from "./useConfigReplacement";
import type { ConfigWriteFunnel } from "./useConfigWriteFunnel";

function setup() {
  const page = new AbortController();
  /** What the page showed at each release: true while still replacing. */
  const releases: boolean[] = [];
  let holds = 0;
  let shown = false;
  const funnel = {
    holdPending: () => {
      holds += 1;
      return () => releases.push(shown);
    },
    lifetime: () => page.signal,
  } as unknown as ConfigWriteFunnel;
  const funnelRef = { current: funnel };
  const view = renderHook(() => {
    const replacement = useConfigReplacement(funnelRef);
    shown = replacement.replacing;
    return replacement;
  });
  return { ...view, page, releases, holds: () => holds };
}

describe("useConfigReplacement", () => {
  it.each([
    { name: "an answer", end: () => Promise.resolve("saved") },
    { name: "a failure", end: () => Promise.reject(new Error("offline")) },
  ])("$name ends the write once the page has rendered it", async ({ end }) => {
    const { result, releases, holds } = setup();
    let finish = () => {};
    const sent = new Promise<void>((resolve) => {
      finish = resolve;
    });
    let done: Promise<unknown> = Promise.resolve();
    await act(async () => {
      done = result.current.replaceConfig(() => sent.then(end)).catch(() => {});
    });
    expect(result.current.replacing).toBe(true);
    expect([holds(), releases]).toEqual([1, []]);
    await act(async () => {
      finish();
      await done;
      expect(releases).toEqual([]);
    });
    expect(result.current.replacing).toBe(false);
    expect(releases).toEqual([false]);
  });

  it("a write that needs no request ends too", async () => {
    const { result, releases } = setup();
    await act(async () => {
      await result.current.replaceConfig(async () => true);
    });
    expect(result.current.replacing).toBe(false);
    expect(releases).toEqual([false]);
  });

  it("a write that outlives the page ends without it", async () => {
    const { result, releases, unmount, page } = setup();
    let finish = () => {};
    let done: Promise<void> = Promise.resolve();
    await act(async () => {
      done = result.current.replaceConfig(
        () =>
          new Promise<void>((resolve) => {
            finish = resolve;
          }),
      );
    });
    unmount();
    page.abort();
    finish();
    await done;
    expect(releases).toHaveLength(1);
  });
});
