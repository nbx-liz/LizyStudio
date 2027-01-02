/** P-0143: loading data hands over the new contents before input resumes. */
import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { beforeEach, expect, it, vi } from "vitest";
import { queryKeys } from "@/api/queryKeys";
import { fetchColumns, fetchPreview } from "@/api/workspace";
import { page } from "@/test/replacementMocks";
import {
  BASE,
  button,
  freshPageForEachTest,
  mountWorkspaceRoutes,
  queryClient,
  settle,
} from "@/test/replacementPage";
import { copy, hold, replaceContents, server } from "@/test/workspaceServer";

vi.mock("sonner", async () =>
  (await import("@/test/replacementMocks")).toastMock(),
);
vi.mock("@/api/workspace", async () => {
  const workspace = (await import("@/test/replacementMocks")).workspaceMock();
  return {
    ...workspace,
    fetchColumns: vi.fn(workspace.fetchColumns),
    fetchPreview: vi.fn(workspace.fetchPreview),
  };
});
vi.mock(
  "@/api/jobs",
  async () => (await import("@/test/workspaceServer")).jobsApi,
);
vi.mock("@/api/websocket", () => ({ connectJobProgress: () => () => {} }));
vi.mock("@/components/workspace/PlotlyChart", () => ({
  PlotlyChart: () => null,
}));
vi.mock("@/components/ui/resizable", async () =>
  (await import("@/test/replacementMocks")).resizableMock(),
);

freshPageForEachTest();
beforeEach(() => {
  server.config = copy(BASE);
  page.stored = copy;
  page.suggested.y = "binary";
});

const pathField = () => screen.getByPlaceholderText("/path/to/data.csv");
const leaves = () => screen.getByLabelText("Leaves");
const target = () => screen.getByRole("combobox", { name: "Target column" });
const notice =
  "The Workspace has changed. Showing its current data and settings.";
const requests = (call: string) => server.sent.filter((r) => r.call === call);
const focus = () =>
  act(async () => {
    window.dispatchEvent(new Event("focus"));
  });

async function open() {
  mountWorkspaceRoutes();
  await waitFor(() => expect(leaves()).toBeEnabled());
}

function load(path = "/own.csv") {
  fireEvent.change(pathField(), { target: { value: path } });
  fireEvent.click(button("Load"));
}

function edit(value: string) {
  fireEvent.change(leaves(), { target: { value } });
}

async function pickTarget() {
  const user = userEvent.setup();
  await user.click(target());
  await user.click(await screen.findByRole("option", { name: "y" }));
  await waitFor(() => expect(target()).toBeEnabled());
}

function shortcut(shiftKey: boolean) {
  const region = screen.getByRole("region", { name: "Data region" });
  region.focus();
  expect(region).toHaveFocus();
  fireEvent.keyDown(region, { key: "Enter", ctrlKey: true, shiftKey });
}

async function expectHandover() {
  await waitFor(() => expect(pathField()).toBeEnabled());
  expect(pathField()).toHaveValue("/own.csv");
  expect(toast.success).toHaveBeenCalledTimes(1);
  expect(toast.info).toHaveBeenCalledTimes(0);
  expect(toast.warning).toHaveBeenCalledTimes(0);
  expect(toast.error).toHaveBeenCalledTimes(0);
}

it("keeps the first path load within the config and columns read budget", async () => {
  server.hasData = false;
  server.config = {};
  mountWorkspaceRoutes();
  await userEvent.click(await screen.findByRole("radio", { name: "Path" }));
  await waitFor(() => expect(pathField()).toBeEnabled());
  await settle();
  const before = server.configReads;
  const columnsBefore = vi.mocked(fetchColumns).mock.calls.length;
  const previewsBefore = vi.mocked(fetchPreview).mock.calls.length;

  load();
  await expectHandover();
  await settle();

  expect
    .soft(
      vi.mocked(fetchColumns).mock.calls.length - columnsBefore,
      "P-0143: a first load reads the columns at most twice",
    )
    .toBeLessThanOrEqual(2);
  expect(
    server.configReads - before,
    "P-0143: a first load reads the config once",
  ).toBe(1);
  expect(
    vi.mocked(fetchPreview).mock.calls.length - previewsBefore,
    "P-0143: a first load reads the preview once",
  ).toBe(1);
});

it.each([
  { key: "Ctrl+Enter", label: "Fit", call: "fit", shift: false },
  { key: "Ctrl+Shift+Enter", label: "Tune", call: "tune", shift: true },
])("refuses $key during the load and sends it after handover", async (way) => {
  await open();
  edit("31");
  await waitFor(() => expect(requests("PUT /config")).toHaveLength(1));
  await waitFor(() => expect(button("Import YAML")).toBeEnabled());
  edit("63");
  await waitFor(() => expect(button("Undo")).toBeEnabled());
  if (way.shift) {
    await userEvent.click(screen.getByRole("tab", { name: "Tune" }));
    await waitFor(() => expect(button("Tune")).toBeEnabled());
  } else {
    expect(button("Fit")).toBeEnabled();
  }

  const release = hold("load answer");
  load();
  try {
    await waitFor(() => expect(requests("load")).toHaveLength(1));
    expect(pathField()).toBeDisabled();
    expect(target()).toBeDisabled();
    expect(button("Undo")).toBeDisabled();
    expect(button("Redo")).toBeDisabled();
    expect(button("Import YAML")).toBeDisabled();
    expect(button("Load")).toBeDisabled();
    expect(button(way.label)).toBeDisabled();
    const otherTab = way.shift ? "Fit" : "Tune";
    await userEvent.click(screen.getByRole("tab", { name: otherTab }));
    expect(button(otherTab)).toBeDisabled();
    shortcut(way.shift);
    await act(async () => {});
    expect(requests(way.call)).toHaveLength(0);
    fireEvent.keyDown(pathField(), { key: "Enter" });
    expect(requests("load")).toHaveLength(1);
  } finally {
    await act(async () => release());
  }

  await expectHandover();
  await pickTarget();
  expect(requests(way.call)).toHaveLength(0);
  expect(requests(way.shift ? "fit" : "tune")).toHaveLength(0);
  shortcut(way.shift);
  await waitFor(() => expect(requests(way.call)).toHaveLength(1));
  expect(server.named.at(-1)).toEqual({
    call: way.call,
    shown: server.contentsId,
  });
});

it.each(["during", "late at the floor"] as const)(
  "does not reopen for a status %s the load",
  async (when) => {
    await open();
    const reads = server.statusReads;
    let floor = reads;
    const before = server.contentsId;
    if (when === "during") {
      const release = hold("load answer");
      load();
      await waitFor(() => expect(server.contentsId).not.toBe(before));
      await focus();
      await waitFor(() => expect(server.statusReads).toBeGreaterThan(reads));
      expect(pathField()).toBeDisabled();
      expect(toast.info).toHaveBeenCalledTimes(0);
      floor = server.statusReads;
      await act(async () => release());
    } else {
      const release = hold("load");
      load();
      await waitFor(() => expect(requests("load")).toHaveLength(1));
      const old = hold("status answer");
      await focus();
      await waitFor(() => expect(server.statusReads).toBeGreaterThan(reads));
      hold("status answer")();
      floor = server.statusReads;
      await act(async () => release());
      await expectHandover();
      await act(async () => old());
    }
    await expectHandover();
    await waitFor(() => expect(server.statusReads).toBeGreaterThan(floor));
    await waitFor(() =>
      expect(
        queryClient().getQueryData(queryKeys.workspaceStatus()),
      ).toMatchObject({
        contents_id: server.contentsId,
      }),
    );
    expect(requests("load")).toHaveLength(1);
  },
);

it("rejects a late config read from before the load", async () => {
  await open();
  const reads = server.configReads;
  const releaseRead = hold("config answer");
  await act(async () => {
    void queryClient().resetQueries({ queryKey: queryKeys.config() });
  });
  await waitFor(() => expect(server.configReads).toBeGreaterThan(reads));
  expect(queryClient().getQueryData(queryKeys.config())).toBeUndefined();
  hold("config answer")();

  const releaseLoad = hold("load answer");
  load();
  await waitFor(() => expect(requests("load")).toHaveLength(1));
  server.config = {
    ...copy(BASE),
    split: { method: "kfold", n_splits: 8, shuffle: true },
  };
  const stored = copy(server.config);
  await act(async () => releaseLoad());
  await expectHandover();
  await act(async () => releaseRead());

  expect(queryClient().getQueryData(queryKeys.config())).toEqual(stored);
  expect(target()).not.toHaveTextContent(/^y$/);
  expect(requests("PUT /config")).toHaveLength(0);
});

it("clears Undo and selection before a new pick uses the new id", async () => {
  await open();
  edit("31");
  await waitFor(() => expect(requests("PUT /config")).toHaveLength(1));
  await waitFor(() => expect(button("Import YAML")).toBeEnabled());
  edit("63");
  await waitFor(() => expect(requests("PUT /config")).toHaveLength(2));
  await waitFor(() => expect(button("Undo")).toBeEnabled());
  load();
  await expectHandover();
  expect(button("Undo")).toBeDisabled();
  expect(button("Redo")).toBeDisabled();
  expect(target()).not.toHaveTextContent(/^y$/);
  expect(requests("PUT /config")).toHaveLength(2);

  await pickTarget();
  const nextWrites = requests("PUT /config").slice(2);
  expect(nextWrites[0]?.body).toMatchObject({
    data: { path: "/own.csv", target: "y" },
  });
  expect(server.named[2]).toEqual({
    call: "PUT /config",
    shown: server.contentsId,
  });
  expect(server.named.slice(2).map(({ shown }) => shown)).toEqual(
    nextWrites.map(() => server.contentsId),
  );
});

it("waits for the edit made just before Load", async () => {
  await open();
  const release = hold("PUT /config");
  edit("45");
  load();
  expect(requests("load")).toHaveLength(0);
  await waitFor(() => expect(requests("PUT /config")).toHaveLength(1));
  expect(requests("load")).toHaveLength(0);
  await act(async () => release());
  await expectHandover();
  expect(server.sent.map(({ call }) => call)).toEqual(["PUT /config", "load"]);
});

it("waits for a target selection's held columns read", async () => {
  await open();
  page.suggested.a = "binary";
  const release = hold("columns");
  const user = userEvent.setup();
  await user.click(target());
  await user.click(await screen.findByRole("option", { name: "a" }));
  load();
  expect(server.sent).toEqual([]);
  await act(async () => release());
  await expectHandover();
  expect(server.sent.map(({ call }) => call)).toEqual(["PUT /config", "load"]);
});

it.each(["ok", "fails", "never"] as const)(
  "finds a load whose answer was lost with first post-load status %s",
  async (firstStatus) => {
    await open();
    const reads = server.statusReads;
    const release = hold("load answer");
    server.loadErrorAfterSave = true;
    load();
    await waitFor(() => expect(requests("load")).toHaveLength(1));
    server.status = firstStatus;
    await act(async () => release());
    await waitFor(() => expect(server.statusReads).toBeGreaterThan(reads));
    server.status = "ok";
    await waitFor(() => expect(toast.info).toHaveBeenCalledTimes(1), {
      timeout: 3500,
    });
    await waitFor(() => expect(pathField()).toHaveValue("/own.csv"));
    expect(toast.info).toHaveBeenCalledWith(notice);
    expect(requests("load")).toHaveLength(1);
  },
  8000,
);

it("reopens when another client replaces data mid-handover", async () => {
  await open();
  const release = hold("load answer");
  load();
  await waitFor(() => expect(requests("load")).toHaveLength(1));
  replaceContents({ path: "/theirs.csv", firstCell: 904 });
  await act(async () => release());
  expect(await screen.findByRole("cell", { name: "904" })).toBeVisible();
  await waitFor(() => expect(pathField()).toHaveValue("/theirs.csv"));
  expect(toast.info).toHaveBeenCalledTimes(1);
  expect(toast.info).toHaveBeenCalledWith(notice);
  expect(requests("load")).toHaveLength(1);
});

it("loads under a paused Tune with the job and lock intact", async () => {
  server.active = { job_id: "job_tuned", status: "paused" };
  server.jobs.job_tuned.status = "paused";
  server.currentJobId = "job_tuned";
  mountWorkspaceRoutes();
  expect(await screen.findByTestId("paused-info-bar")).toBeVisible();
  await waitFor(() => expect(pathField()).toBeEnabled());
  const results = within(
    screen.getByRole("region", { name: "Results region" }),
  );
  expect(await results.findByText(/^Tune #/)).toBeVisible();

  load();
  await expectHandover();
  expect(results.getByText(/^Tune #/)).toBeVisible();
  expect(target()).toBeDisabled();
  expect(leaves()).toBeDisabled();
  expect(button("Fit")).toBeDisabled();
  expect(server.sent).toEqual([{ call: "load", body: "/own.csv" }]);
});

it("hands over a CSV upload and names it when a target is picked", async () => {
  await open();
  const original = server.contentsId;
  await userEvent.click(screen.getByRole("radio", { name: "Upload" }));
  const input = screen.getByLabelText("Drop CSV/Parquet or click to upload");
  await userEvent.upload(input, new File(["x,y\n1,0"], "new.csv"));
  await waitFor(() => expect(input).toBeEnabled());
  expect(toast.success).toHaveBeenCalledTimes(1);
  expect(toast.info).toHaveBeenCalledTimes(0);
  await pickTarget();
  expect(server.contentsId).not.toBe(original);
  expect(server.named.at(-1)).toEqual({
    call: "PUT /config",
    shown: server.contentsId,
  });
  expect(requests("PUT /config").at(-1)?.body).toMatchObject({
    data: { path: "/new.csv", target: "y" },
  });
});

it("ignores a departed load in the new opening's cache", async () => {
  await open();
  const release = hold("load answer");
  load();
  await waitFor(() => expect(requests("load")).toHaveLength(1));
  fireEvent.click(screen.getByRole("link", { name: "Jobs" }));
  const stored = { ...copy(BASE), data: { path: "/theirs.csv", target: "y" } };
  replaceContents({
    path: "/theirs.csv",
    config: stored,
    columns: ["a", "theirs_only", "y"],
    firstCell: 904,
  });
  fireEvent.click(screen.getByRole("link", { name: "Workspace" }));
  expect(await screen.findByRole("cell", { name: "904" })).toBeVisible();
  await waitFor(() => expect(pathField()).toBeEnabled());
  await act(async () => release());
  expect(pathField()).toHaveValue("/theirs.csv");
  expect(queryClient().getQueryData(queryKeys.config())).toEqual(stored);
  expect(toast.success).toHaveBeenCalledTimes(0);
  expect(toast.info).toHaveBeenCalledTimes(0);
});

it("protects the new cache during handover", async () => {
  await open();
  const releaseEdit = hold("write answer");
  edit("45");
  await waitFor(() => expect(requests("PUT /config")).toHaveLength(1));
  fireEvent.click(screen.getByRole("link", { name: "Jobs" }));
  fireEvent.click(screen.getByRole("link", { name: "Workspace" }));
  await waitFor(() => expect(leaves()).toBeEnabled());

  let finishTuneRead = () => {};
  page.slowSnapshot = new Promise<void>((resolve) => {
    finishTuneRead = resolve;
  });
  const releaseLoad = hold("load answer");
  load();
  await waitFor(() => expect(requests("load")).toHaveLength(1));
  const stored = { ...copy(BASE), split: { method: "kfold", n_splits: 8 } };
  server.config = stored;
  await act(async () => releaseLoad());
  try {
    await waitFor(() =>
      expect(queryClient().getQueryData(queryKeys.config())).toEqual(stored),
    );
    expect(pathField()).toBeDisabled();
    await act(async () => releaseEdit());
    expect(queryClient().getQueryData(queryKeys.config())).toEqual(stored);
  } finally {
    await act(async () => finishTuneRead());
  }
  await expectHandover();
  expect(queryClient().getQueryData(queryKeys.config())).toEqual(stored);
});
