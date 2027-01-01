import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import { expect, it, vi } from "vitest";
import type { ValidationEntry } from "@/api/types";
import { type Config, page } from "@/test/replacementMocks";
import {
  BASE,
  button,
  endLock,
  freshPageForEachTest,
  openPage,
  openTab,
  perform,
  sent,
  settle,
  slowRead,
} from "@/test/replacementPage";
import {
  copy,
  hold,
  RUNNING,
  replaceContents,
  server,
} from "@/test/workspaceServer";

vi.mock("sonner", async () =>
  (await import("@/test/replacementMocks")).toastMock(),
);
vi.mock("@/api/workspace", async () =>
  (await import("@/test/replacementMocks")).workspaceMock(),
);
vi.mock("@/api/files", async () => {
  return (await import("@/test/workspaceServer")).filesApi;
});
vi.mock("@/components/ui/resizable", async () =>
  (await import("@/test/replacementMocks")).resizableMock(),
);
vi.mock("@/hooks/useConfigHistory", async (original) =>
  (await import("@/test/replacementMocks")).historyMock(await original()),
);
vi.mock("@/components/workspace/PlotlyChart", () => ({
  PlotlyChart: () => null,
}));
vi.mock("@/components/workspace/ResultsPanel", async () =>
  (await import("@/test/replacementMocks")).resultsPanelMock(),
);

freshPageForEachTest();

const withThreshold = (threshold: number) => ({
  ...BASE,
  tuning: {
    re_tune: {
      n_rounds: 2,
      expand_boundary: true,
      boundary_threshold: threshold,
    },
  },
});
const BAD = withThreshold(0);
const GOOD = withThreshold(0.05);
const THRESHOLD_ERROR: ValidationEntry = {
  path: "tuning.re_tune.boundary_threshold",
  message: "must be in (0.0, 0.5), got 0.0",
  severity: "error",
  suggested_fix: null,
};

const banner = () => screen.queryByTestId("tune-refusal-banner");
const threshold = () => screen.getByLabelText("Boundary threshold");

async function openTune(base: Config = BAD) {
  page.stored = copy;
  await openPage(base, base);
  // These tests only use the Results panel's job and lock callbacks.
  page.applied = null;
  await openTab("Tune");
}

async function clickRefused(kind: "Fit" | "Tune" = "Tune") {
  fireEvent.click(button(kind));
  await waitFor(() => expect(page.locked).toBe(false));
  await settle();
}

async function refuseTune() {
  server.refusal = [THRESHOLD_ERROR];
  await clickRefused();
}

function openRetune() {
  const trigger = button("Re-tune (multi-round)");
  if (trigger.getAttribute("aria-expanded") !== "true") {
    fireEvent.click(trigger);
  }
}

async function editThreshold(value: number) {
  openRetune();
  fireEvent.change(threshold(), { target: { value: String(value) } });
  await settle();
}

it("shows a refused Tune on its tab after unlocking", async () => {
  await openTune();
  await refuseTune();

  expect(
    screen.queryByTestId("tune-refusal-banner") !== null,
    "P-0140: the refusal is shown on the Tune tab",
  ).toBe(true);
  expect(sent("tune")).toHaveLength(1);
  expect(sent("tune")[0].body).toMatchObject({
    calibration: null,
    tuning: BAD.tuning,
  });
  expect(banner()).toHaveAttribute("role", "alert");
  expect(banner()).toHaveTextContent("The Tune was not started");
  expect(banner()).toHaveTextContent(
    `${THRESHOLD_ERROR.path}: ${THRESHOLD_ERROR.message}`,
  );
  expect(button("Tune")).toBeEnabled();
  expect(toast.error).toHaveBeenCalledTimes(1);

  await openTab("Fit");
  expect(banner()).not.toBeInTheDocument();
  expect(button("Fit")).toBeEnabled();
  await openTab("Tune");
  expect(banner()).toBeInTheDocument();
});

it("drops the refusal on edit and leaves it cleared through Undo", async () => {
  await openTune(GOOD);
  await editThreshold(0);
  expect(server.config.tuning).toEqual(BAD.tuning);
  await refuseTune();
  expect(banner()).toBeInTheDocument();

  await editThreshold(0.05);
  expect(server.config.tuning).toEqual(GOOD.tuning);
  expect(banner()).not.toBeInTheDocument();
  await perform("Undo");
  expect(server.config.tuning).toEqual(BAD.tuning);
  expect(banner()).not.toBeInTheDocument();

  await refuseTune();
  expect(banner()).toBeInTheDocument();
});

it.each(["equal", "different"])("clears on a %s import", async (kind) => {
  await openTune();
  await refuseTune();
  expect(banner()).toBeInTheDocument();
  page.file =
    kind === "equal"
      ? copy(server.config)
      : { ...server.config, tuning: GOOD.tuning };
  await perform("Import");

  expect(sent("import")).toHaveLength(1);
  expect(server.config).toEqual(page.file);
  expect(banner()).not.toBeInTheDocument();
});

it("clears when a Fit starts with the same config", async () => {
  await openTune();
  await refuseTune();
  expect(banner()).toBeInTheDocument();
  const config = copy(server.config);
  server.refusal = null;
  await openTab("Fit");
  fireEvent.click(button("Fit"));
  await waitFor(() => expect(page.locked).toBe(true));
  await endLock();

  expect(sent("fit")).toHaveLength(1);
  expect(server.config).toEqual(config);
  await openTab("Tune");
  expect(banner()).not.toBeInTheDocument();
});

it("clears at the start and after the end of a new Tune", async () => {
  await openTune();
  await refuseTune();
  expect(banner()).toBeInTheDocument();

  server.refusal = null;
  fireEvent.click(button("Tune"));
  expect(banner()).not.toBeInTheDocument();
  await waitFor(() => expect(page.locked).toBe(true));
  await endLock();

  expect(sent("tune")).toHaveLength(2);
  expect(banner()).not.toBeInTheDocument();
});

it("drops the refusal on reset during another tab's job", async () => {
  await openTune();
  await refuseTune();
  expect(banner()).toBeInTheDocument();

  server.active = RUNNING;
  await act(async () => (page.results.onJobDone as () => void)());
  await waitFor(() => expect(page.locked).toBe(true));
  expect(banner()).not.toBeInTheDocument();
  replaceContents({ path: null });
  server.config = {};
  await endLock();

  expect(banner()).not.toBeInTheDocument();
});

it("shows a toast for a refused Fit", async () => {
  await openTune();
  await openTab("Fit");
  server.refusal = [THRESHOLD_ERROR];
  await clickRefused("Fit");

  expect(sent("fit")).toHaveLength(1);
  expect(toast.error).toHaveBeenCalledTimes(1);
  expect(banner()).not.toBeInTheDocument();
  await openTab("Tune");
  expect(banner()).not.toBeInTheDocument();
});

it("shows only toasts for a refused Tune sent without a config", async () => {
  await openTune();
  server.afterRefusal = GOOD;
  server.configReadsToFail = 1;
  await refuseTune();

  expect(sent("tune")).toHaveLength(1);
  expect(sent("tune")[0].body).toBeUndefined();
  expect(toast.error).toHaveBeenCalledTimes(1);
  expect(toast.warning).toHaveBeenCalledTimes(1);
  expect(banner()).not.toBeInTheDocument();
});

it("drops the refusal when another tab repairs the config", async () => {
  await openTune();
  server.afterRefusal = GOOD;
  await refuseTune();

  expect(sent("tune")).toHaveLength(1);
  expect(sent("tune")[0].body).toMatchObject({ tuning: BAD.tuning });
  expect(server.config.tuning).toEqual(GOOD.tuning);
  expect(banner()).not.toBeInTheDocument();
});

it("stays cleared when a repair is undone during the unlock", async () => {
  await openTune();
  await refuseTune();
  expect(banner()).toBeInTheDocument();
  openRetune();
  const bad = copy(server.config);

  server.active = RUNNING;
  await act(async () => (page.results.onJobDone as () => void)());
  await waitFor(() => expect(page.locked).toBe(true));

  server.config = { ...bad, tuning: GOOD.tuning };
  server.active = null;
  const first = hold("GET /config");
  const reads = server.configReads;
  await act(async () => (page.results.onJobDone as () => void)());
  await waitFor(() => expect(server.configReads).toBe(reads + 1));

  const second = hold("GET /config");
  first();
  await waitFor(() => {
    expect(server.configReads).toBe(reads + 2);
    expect(threshold()).toHaveValue(0.05);
  });
  expect(page.locked).toBe(true);

  server.config = bad;
  second();
  await waitFor(() => expect(page.locked).toBe(false));
  await settle();
  expect(threshold()).toHaveValue(0);
  expect(
    screen.queryByTestId("tune-refusal-banner") === null,
    "P-0140: a dropped refusal stays dropped",
  ).toBe(true);

  await refuseTune();
  expect(banner()).toBeInTheDocument();
});

it("stays cleared when the first read equals the config from before the Tune", async () => {
  await openTune(GOOD);
  openRetune();
  const before = copy(server.config);
  server.config = { ...before, tuning: BAD.tuning };
  server.refusal = [THRESHOLD_ERROR];
  server.afterRefusal = before;

  const answer = hold("tune");
  fireEvent.click(button("Tune"));
  await waitFor(() => expect(sent("tune")).toHaveLength(1));
  const body = sent("tune")[0].body as Config;
  expect(body).toMatchObject({ tuning: BAD.tuning });
  expect(threshold()).toHaveValue(0.05);

  const first = hold("GET /config");
  const reads = server.configReads;
  answer();
  await waitFor(() => expect(server.configReads).toBe(reads + 1));

  const second = hold("GET /config");
  first();
  await waitFor(() => expect(server.configReads).toBe(reads + 2));
  expect(page.locked).toBe(true);

  server.config = copy(body);
  second();
  await waitFor(() => expect(page.locked).toBe(false));
  await settle();
  expect(threshold()).toHaveValue(0);
  expect(
    screen.queryByTestId("tune-refusal-banner") === null,
    "P-0140: an equal first read still counts",
  ).toBe(true);

  server.afterRefusal = null;
  await refuseTune();
  expect(banner()).toBeInTheDocument();
});

it("keeps a new refusal when an answer from before the Tune arrives late", async () => {
  await openTune();
  expect(server.config).not.toHaveProperty("calibration");
  const early = await slowRead("config");
  server.refusal = [THRESHOLD_ERROR];
  const status = hold("status");
  fireEvent.click(button("Tune"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
  early();
  await settle();
  expect(page.locked).toBe(true);

  status();
  await waitFor(() => expect(page.locked).toBe(false));
  await settle();
  expect(
    screen.queryByTestId("tune-refusal-banner") !== null,
    "P-0140: an answer from before the Tune does not count",
  ).toBe(true);
});

it("counts a read during a later lock before the unlock begins", async () => {
  await openTune();
  await refuseTune();
  expect(banner()).toBeInTheDocument();
  const bad = copy(server.config);

  server.active = RUNNING;
  await act(async () => (page.results.onJobDone as () => void)());
  await waitFor(() => expect(page.locked).toBe(true));
  server.config = { ...bad, tuning: GOOD.tuning };
  (await slowRead("config"))();
  await settle();

  server.config = bad;
  await endLock();
  expect(banner()).not.toBeInTheDocument();
});

it.each([
  {
    name: "an inverted range",
    space: { learning_rate: { type: "float", low: 0.5, high: 0.01 } },
    entry: {
      path: "tuning.optuna.space.learning_rate",
      message: "The lower bound must be strictly less than the upper bound.",
      suggested_fix: "Swap Min and Max for 'learning_rate'.",
    },
  },
  {
    name: "no searched row",
    space: { learning_rate: { type: "fixed" } },
    entry: {
      path: "tuning.optuna.space",
      message: "This config searches no row.",
      suggested_fix: "Set a row that this config uses to Range or Choice.",
    },
  },
])("shows the suggestion for $name", async ({ space, entry }) => {
  await openTune({
    ...GOOD,
    tuning: { ...GOOD.tuning, optuna: { space } },
  });
  server.refusal = [{ ...entry, severity: "error" }];
  await clickRefused();

  expect(banner()).toHaveTextContent(`${entry.path}: ${entry.message}`);
  expect(banner()).toHaveTextContent(`Suggestion: ${entry.suggested_fix}`);
  expect(button("Tune")).toBeEnabled();
  await openTab("Fit");
  expect(banner()).not.toBeInTheDocument();
  expect(button("Fit")).toBeEnabled();
});

it("restores two rounds and the threshold when enabled again", async () => {
  await openTune();
  openRetune();
  const toggle = screen.getByRole("switch", {
    name: "Enable Re-tune (multi-round)",
  });
  fireEvent.change(screen.getByLabelText("Number of rounds"), {
    target: { value: "1" },
  });
  await settle();
  expect(toggle).not.toBeChecked();

  fireEvent.click(toggle);
  await settle();
  expect(toggle).toBeChecked();
  expect(server.config.tuning).toEqual(BAD.tuning);
  expect(threshold()).toHaveValue(0);
});
