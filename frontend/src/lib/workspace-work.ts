const workspaceWork = new Set<Promise<void>>();
const refitListeners = new Set<() => void>();
let runningRefits = 0;

/** Keep work from a departing Workspace visible until it settles. */
export function trackWorkspaceWork(promise: Promise<unknown>): void {
  const finish = () => {
    workspaceWork.delete(settled);
  };
  const settled: Promise<void> = promise.then(finish, finish);
  workspaceWork.add(settled);
}

export async function whenWorkspaceWorkEnds(): Promise<void> {
  while (workspaceWork.size > 0) {
    await Promise.all(workspaceWork);
  }
}

export async function runRefit<T>(refit: () => Promise<T>): Promise<T> {
  runningRefits += 1;
  try {
    for (const listener of refitListeners) listener();
    return await refit();
  } finally {
    runningRefits -= 1;
    for (const listener of refitListeners) listener();
  }
}

export function isRefitRunning(): boolean {
  return runningRefits > 0;
}

export function subscribeRefit(listener: () => void): () => void {
  refitListeners.add(listener);
  return () => {
    refitListeners.delete(listener);
  };
}
