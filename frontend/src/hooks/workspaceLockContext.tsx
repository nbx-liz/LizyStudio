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
  /**
   * No job holds the workspace, but the page could not take over what the
   * server holds. The config stays locked; loading data is the way out when
   * the server cannot show its data at all.
   */
  unread: boolean;
  /** The lock holder is a paused Tune. */
  paused: boolean;
  /** A request was refused with `WORKSPACE_LOCKED`: ask for the holder. */
  onRefused: () => void;
  /**
   * Start a job: writes the page has begun are saved first, and the lock holds
   * from now until a status sent after the answer.
   */
  launch: <T>(send: () => Promise<T>) => Promise<T>;
}

const UNLOCKED: WorkspaceLockState = {
  configLocked: false,
  dataLocked: false,
  unread: false,
  paused: false,
  onRefused: () => {},
  launch: (send) => send(),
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
