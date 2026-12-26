import { useRef, useState } from "react";
import { toast } from "sonner";
import { getErrorMessage, isWorkspaceLocked } from "@/api/errors";
import { lastStatusRequest } from "@/api/queries/useWorkspace";
import type { ColumnInfo } from "@/api/types";
import {
  fetchColumns,
  fetchPreview,
  loadDataFromPath,
  uploadData,
} from "@/api/workspace";
import type { SourceType } from "./useDataPanel.types";
import { useWorkspaceLockState } from "./workspaceLockContext";

interface UseDataLoadParams {
  onDataChanged: () => void;
  onTaskChanged?: (task: string | null) => void;
  onColumnsLoaded: (columns: ColumnInfo[], allNames: string[]) => void;
  onReset: () => void;
}

export type HydrationOutcome = "shown" | "failed" | "replaced";

/** What the status tells about the server's data. */
export interface ServerData {
  filename: string;
  shape: number[];
}

const sameData = (a: ServerData, b: ServerData) =>
  a.filename === b.filename &&
  a.shape[0] === b.shape[0] &&
  a.shape[1] === b.shape[1];

export function useDataLoad({
  onDataChanged,
  onTaskChanged,
  onColumnsLoaded,
  onReset,
}: UseDataLoadParams) {
  const [sourceType, setSourceType] = useState<SourceType>("upload");
  const [dataPath, setDataPath] = useState("");
  // P-0129: `dataPath` is the text of the field, which need not be loaded.
  // This is the path of the data on the page, the one a config may save.
  const [loadedPath, setLoadedPathState] = useState("");
  const loadedPathRef = useRef("");
  /** The last path the page put into the field or successfully loaded. */
  const fieldPathRef = useRef("");
  /** P-0131: whether the text of the field was kept over a replaced config. */
  const keptRef = useRef(false);
  const putPath = (path: string) => {
    fieldPathRef.current = path;
    keptRef.current = false;
    setDataPath(path);
  };
  const editPath = (path: string) => {
    fieldPathRef.current = "";
    keptRef.current = false;
    setDataPath(path);
  };
  const setLoadedPath = (path: string) => {
    loadedPathRef.current = path;
    setLoadedPathState(path);
  };
  const [shape, setShapeState] = useState<[number, number] | null>(null);
  /** Whether the panel shows anything of a dataset. Every load and every
   * hydration, also one that fails later, sets the shape first. */
  const filledRef = useRef(false);
  const setShape = (value: [number, number] | null) => {
    filledRef.current = value !== null;
    setShapeState(value);
  };
  const [preview, setPreview] = useState<{
    columns: string[];
    data: Record<string, unknown>[];
  } | null>(null);
  const [loading, setLoading] = useState(false);

  // P-0129. A ref, because a load asks again after its awaits.
  const lock = useWorkspaceLockState();
  const lockRef = useRef(lock);
  lockRef.current = lock;
  const loadingIsOff = () =>
    lockRef.current.dataLocked || lockRef.current.replacing;

  // Loads of the user begun, running and done, for `hydrateFromServer`.
  const loadsRef = useRef({ begun: 0, running: 0, done: 0 });
  const hydrationsRef = useRef(0);
  /** The last data the server took from this page, shown or not, and the
   * number of the last status request sent before that answer. */
  const acceptedRef = useRef<
    (ServerData & { path: string; request: number }) | null
  >(null);
  /** The data on the page, or about to be. */
  const shownRef = useRef<ServerData | null>(null);
  const accept = (data: ServerData, path: string) => {
    acceptedRef.current = {
      filename: data.filename,
      shape: data.shape,
      path,
      request: lastStatusRequest(),
    };
  };
  const showAccepted = (path: string) => {
    shownRef.current = acceptedRef.current;
    // An unlock during the load put the path before it into the field.
    const before = loadedPathRef.current;
    setDataPath((text) => (text === before ? path : text));
    fieldPathRef.current = path;
    setLoadedPath(path);
    loadsRef.current.done += 1;
  };
  /** The path the last failed hydration put into the field. */
  const failedPathRef = useRef<string | null>(null);

  /** New data starts a new selection, unless the config is locked: only the
   * data was loaded, and the unlock shows the selection of the config. */
  const startNewSelection = () => {
    if (lockRef.current.configLocked) return;
    onReset();
    onTaskChanged?.(null);
  };

  const reportFailure = (label: string, err: unknown) => {
    if (isWorkspaceLocked(err)) lockRef.current.onRefused();
    toast.error(`${label}: ${getErrorMessage(err)}`);
  };

  const handleLoadPathByValue = async (path: string) => {
    if (!path.trim() || loadingIsOff()) return;
    keptRef.current = false;
    loadsRef.current.begun += 1;
    loadsRef.current.running += 1;
    setLoading(true);
    try {
      const res = await loadDataFromPath(path);
      accept(res.data_ref, path);
      setShape(res.data_ref.shape);
      const prev = await fetchPreview(5);
      setPreview(prev);
      const cols = await fetchColumns();
      onColumnsLoaded(
        cols.columns,
        cols.columns.map((c) => c.name),
      );
      startNewSelection();
      showAccepted(path);
      onDataChanged();
      toast.success(
        `Data loaded: ${res.data_ref.shape[0]} rows x ${res.data_ref.shape[1]} columns`,
      );
    } catch (err) {
      reportFailure("Failed to load data", err);
    } finally {
      loadsRef.current.running -= 1;
      setLoading(false);
    }
  };

  /**
   * Issue #363: hydrate the local UI from server-side persisted state
   * after a page reload. Differs from ``handleLoadPathByValue`` in
   * that it skips the POST /api/workspace/data/path round-trip — the
   * server already knows the data, we just want to mirror its state
   * into local React state. Falls back to a normal load if the
   * preview/columns calls fail (e.g. a stale path no longer
   * accessible after a server restart).
   *
   * P-0129: after a failure the caller tries again, and meanwhile the user
   * can load data. An attempt never writes over such a load or over a later
   * attempt ("replaced"), nor over what is being typed.
   *
   * @param source The server's data as told by the status request `asOf`.
   *   `newPath`: `path` comes from another tab's config.
   */
  const hydrateFromServer = async (
    configPath: string,
    initialShape: [number, number],
    // ``target`` is accepted for symmetry with ``handleLoadPathByValue``
    // but intentionally NOT forwarded to ``fetchColumns`` — see the
    // inline comment below.
    _target: string | null,
    source?: ServerData & { asOf: number; newPath: boolean },
  ): Promise<HydrationOutcome> => {
    if (!configPath.trim()) return "shown";
    const loads = loadsRef.current;
    const accepted = acceptedRef.current;
    if (loads.running > 0) return "failed";
    // The status is older than the last load: wait for the next one.
    if (source && accepted && accepted.request >= source.asOf) return "failed";
    // A load the page could not show leaves its path out of the config.
    const path =
      source && !source.newPath && accepted && sameData(source, accepted)
        ? accepted.path
        : configPath;
    hydrationsRef.current += 1;
    const hydration = hydrationsRef.current;
    const overtaken = () =>
      loads.done !== done || hydrationsRef.current !== hydration;
    const shownBefore = shownRef.current;
    shownRef.current = source ?? null;
    const { begun, done } = loads;
    const showSource = () => {
      setSourceType("path");
      putPath(path);
      setShape(initialShape);
    };
    if (failedPathRef.current !== path) showSource();
    try {
      const prev = await fetchPreview(5);
      // Issue #363: fetch ALL columns (no ``target`` arg) so the
      // Target combobox can render the previously-selected target as
      // a selectable option. Passing ``target`` here would have the
      // server exclude it from the response, leaving the Select
      // bound to a value that isn't present in its options.
      const cols = await fetchColumns();
      if (overtaken()) return "replaced";
      // Read around a load that is running or failed: whose data is unclear.
      if (loads.begun !== begun) {
        shownRef.current = shownBefore;
        return "failed";
      }
      failedPathRef.current = null;
      showSource();
      setLoadedPath(path);
      setPreview(prev);
      onColumnsLoaded(
        cols.columns,
        cols.columns.map((c) => c.name),
      );
      // ``onDataChanged`` flips ``hasData=true`` in WorkspacePage so
      // the rest of the panels (CV, model params) start consuming
      // the cached config. ``onReset`` is intentionally NOT called
      // here — that would clear target/task which we want to keep.
      onDataChanged();
      return "shown";
    } catch (err) {
      // If hydration fetches fail (e.g. CSV moved on disk between
      // sessions), surface the error but do NOT toast — the user
      // hasn't taken any action and a noisy toast would be confusing.
      // The Workspace ends up in its empty default state, which is
      // correct fallback behaviour.
      console.warn("Workspace hydration failed:", err);
      if (overtaken()) return "replaced";
      shownRef.current = shownBefore;
      failedPathRef.current = path;
      return "failed";
    }
  };

  const handleUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file || loadingIsOff()) return;
    loadsRef.current.begun += 1;
    loadsRef.current.running += 1;
    setLoading(true);
    try {
      const res = await uploadData(file);
      accept(res.data_ref, res.data_ref.path);
      setShape(res.data_ref.shape);
      putPath(res.data_ref.path);
      const prev = await fetchPreview(5);
      setPreview(prev);
      const cols = await fetchColumns();
      onColumnsLoaded(
        cols.columns,
        cols.columns.map((c) => c.name),
      );
      startNewSelection();
      showAccepted(res.data_ref.path);
      onDataChanged();
      toast.success(`Uploaded: ${file.name}`);
    } catch (err) {
      reportFailure("Upload failed", err);
    } finally {
      loadsRef.current.running -= 1;
      setLoading(false);
    }
  };

  /** Whether the page shows the data the status tells of. */
  const showsData = (data: ServerData) =>
    shownRef.current === null || sameData(shownRef.current, data);

  /** Put the path of the data on the page back into the field, unless its text
   * was kept and is still the same. */
  const resetField = () => {
    if (loadedPathRef.current && !keptRef.current) {
      putPath(loadedPathRef.current);
    }
  };
  const keepField = () => {
    keptRef.current = true;
  };

  /**
   * Show no data, as the status request `asOf` found none on the server. False
   * when the page has loaded data since, or is loading it.
   */
  const clearData = (asOf: number): boolean => {
    if (loadsRef.current.running > 0) return false;
    if (acceptedRef.current && acceptedRef.current.request >= asOf) {
      return false;
    }
    if (!filledRef.current) return true;
    hydrationsRef.current += 1; // one that is still reading shows nothing
    acceptedRef.current = null;
    shownRef.current = null;
    failedPathRef.current = null;
    const known = fieldPathRef.current;
    setDataPath((text) => (text === known ? "" : text));
    setLoadedPath("");
    setShape(null);
    setPreview(null);
    onColumnsLoaded([], []);
    onReset();
    onTaskChanged?.(null);
    return true;
  };

  return {
    clearData,
    loadedPath,
    showsData,
    resetField,
    keepField,
    sourceType,
    setSourceType,
    dataPath,
    setDataPath: editPath,
    shape,
    preview,
    loading,
    handleLoadPathByValue,
    handleUpload,
    hydrateFromServer,
  };
}
