import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { expect, it, vi } from "vitest";
import { workspaceCacheContents } from "@/api/queries/useWorkspace";
import { workspaceReplacedProblem } from "@/test/problemDetails";
import { useShownContents } from "./useShownContents";

function setup() {
  const client = new QueryClient();
  workspaceCacheContents.set(client, "old");
  const reopen = vi.fn();
  const hook = renderHook(() => useShownContents("old", reopen), {
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  });
  return { ...hook, client, reopen };
}

it("reopens for a refusal while mounted", async () => {
  const { result, reopen } = setup();
  const refusal = workspaceReplacedProblem();
  const request = vi.fn().mockRejectedValue(refusal);
  await expect(result.current.send(request)).rejects.toBe(refusal);
  expect(request).toHaveBeenCalledTimes(1);
  expect(request).toHaveBeenCalledWith("old");
  expect(reopen).toHaveBeenCalledTimes(1);
});

it("keeps a departed queue's name and leaves the new cache alone", async () => {
  const { result, client, reopen, unmount } = setup();
  const left = result.current;
  unmount();
  workspaceCacheContents.set(client, "new");
  const refusal = workspaceReplacedProblem();
  const request = vi.fn().mockRejectedValue(refusal);
  await expect(left.send(request)).rejects.toBe(refusal);
  expect(request).toHaveBeenCalledTimes(1);
  expect(request).toHaveBeenCalledWith("old");
  expect(left.ownsCache()).toBe(false);
  expect(reopen).toHaveBeenCalledTimes(0);
});
