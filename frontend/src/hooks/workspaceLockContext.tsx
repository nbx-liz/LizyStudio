import { createContext, type ReactNode, useContext } from "react";
import type { uploadConfig } from "@/api/workspace";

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
  /**
   * P-0131: an operation is replacing the whole config, until the page shows
   * it. Inputs and automatic writes are off; unlike under the lock, a launch
   * is possible and waits.
   */
  replacing: boolean;
  /** P-0143: Fit and Tune are also off during a data load. */
  loadingData?: boolean;
  loadData?: (load: () => Promise<void>) => Promise<void>;
  takeLoadedConfig?: (contentsId: string) => Promise<boolean>;
  /** Counts successful data handovers, which discard the undo history. */
  loadedDataNumber?: number;
  importConfig?: typeof uploadConfig;
  isMounted?: () => boolean;
  stillCurrent?: (loadedId?: string) => boolean;
  /** P-0131: run such an operation (see `useConfigReplacement`). */
  replaceConfig: <T>(write: () => Promise<T>) => Promise<T>;
  /**
   * P-0131: the page takes over a config the server holds: an `answer`, which
   * is cached first, or the `cached` one. False without a page to do it.
   */
  showConfig: (
    config: Record<string, unknown>,
    source: "answer" | "cached",
  ) => boolean;
  /**
   * P-0131: counts the configs `showConfig` took over. What a component keeps
   * beside the config (typed text, added rows, drafts) belongs to one of them.
   */
  configNumber: number;
}

const UNLOCKED: WorkspaceLockState = {
  configLocked: false,
  dataLocked: false,
  unread: false,
  paused: false,
  onRefused: () => {},
  launch: (send) => send(),
  replacing: false,
  replaceConfig: (write) => write(),
  showConfig: () => false,
  configNumber: 0,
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
