const workspaceWork = new Set<Promise<void>>();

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
