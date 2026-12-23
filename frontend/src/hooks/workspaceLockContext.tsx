import { createContext, type ReactNode, useContext } from "react";

/**
 * P-0129: what the Workspace lock means for a component below the page.
 *
 * Without a provider (the Jobs page, stories, isolated tests) nothing is
 * locked and the callbacks do nothing.
 */
export interface WorkspaceLockState {
  /** Config inputs, launches and automatic writes are off. */
  configLocked: boolean;
  /** Loading data is off. Unlike the config, data may be loaded while paused. */
  dataLocked: boolean;
  /** The lock holder is a paused Tune. */
  paused: boolean;
  /** A request was refused with `WORKSPACE_LOCKED`: ask for the holder. */
  onRefused: () => void;
  /** Hold the lock from a launch until a status sent after its answer. */
  trackLaunch: (launch: Promise<unknown>) => void;
}

const UNLOCKED: WorkspaceLockState = {
  configLocked: false,
  dataLocked: false,
  paused: false,
  onRefused: () => {},
  // The caller reports a failed launch itself.
  trackLaunch: (launch) => void launch.catch(() => {}),
};

const WorkspaceLockContext = createContext<WorkspaceLockState>(UNLOCKED);

export function WorkspaceLockProvider({
  lock,
  children,
}: {
  lock: WorkspaceLockState;
  children: ReactNode;
}) {
  return (
    <WorkspaceLockContext.Provider value={lock}>
      {children}
    </WorkspaceLockContext.Provider>
  );
}

export function useWorkspaceLockState(): WorkspaceLockState {
  return useContext(WorkspaceLockContext);
}
