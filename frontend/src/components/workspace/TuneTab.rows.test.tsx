import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  screen,
  within,
} from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeAll, expect, it, vi } from "vitest";
import { queryKeys } from "@/api/queryKeys";
import type { UiSchema } from "@/api/types";
import { renderWithQuery } from "@/test/helpers";
import { TuneTab } from "./TuneTab";

afterEach(cleanup);

beforeAll(() => {
  window.HTMLElement.prototype.scrollIntoView = vi.fn();
});

const fixed = { type: "fixed" };
const explicit = { type: "float", low: 0.2, high: 0.8, log: true };
const range = { type: "float", low: 0.01, high: 0.1, log: false };
const modelRange = { ...range, category: "model" };

function rangeRow(
  key: string,
  defaultRange: { low: number; high: number; log: boolean } = range,
) {
  return {
    key,
    title: key,
    paramType: "number",
    modes: ["fixed", "range"],
    default_mode: "range",
    default_range: defaultRange,
    default: 0.1,
  };
}

const catalog = [
  rangeRow("learning_rate"),
  rangeRow("lambda_l1"),
  rangeRow("lambda_l2"),
];

const maxDepth = {
  ...rangeRow("max_depth", { low: 3, high: 9, log: false }),
  paramType: "integer",
};
const maxBin = {
  key: "max_bin",
  title: "Max Bin",
  paramType: "integer",
  modes: ["fixed", "choice"],
  default_mode: "choice",
  default_choices: [15, 63, 127, 255, 511],
  default: 511,
};
const maxBinChoice = {
  type: "categorical",
  choices: ["15", "63", "127", "255", "511"],
  category: "model",
};
const seed = {
  ...rangeRow("seed"),
  paramType: "integer",
  modes: ["fixed"],
  default_mode: "fixed",
  default: 1120,
};
const metric = {
  key: "metric",
  title: "Metric",
  paramType: "string",
  modes: ["fixed", "choice"],
};
const earlyStopping = {
  key: "early_stopping.enabled",
  title: "Early Stopping",
  paramType: "boolean",
  modes: ["fixed", "choice"],
  default: true,
};

function configWith(
  space: Record<string, unknown> = {},
  params: Record<string, unknown> = {},
) {
  return {
    model: { name: "lgbm", params },
    training: { seed: 5, early_stopping: { enabled: false } },
    tuning: { optuna: { params: { n_trials: 10 }, space } },
  };
}

function mount(
  initial: ReturnType<typeof configWith>,
  schema: UiSchema,
  { late = false, staleSnapshot = false } = {},
) {
  const sent = vi.fn<(config: Record<string, unknown>) => void>();
  const client = new QueryClient();
  if (staleSnapshot) {
    client.setQueryData(queryKeys.tuningSnapshot(), {
      tuning_defaults: { evaluation_metrics: [] },
      tuning_effective: { user_set_paths: [] },
    });
  }
  function Editor() {
    const [config, setConfig] = useState<Record<string, unknown>>(initial);
    const [loaded, setLoaded] = useState(!late);
    return (
      <>
        {late && (
          <button type="button" onClick={() => setLoaded(true)}>
            Load schema
          </button>
        )}
        <TuneTab
          config={config}
          onChange={(next) => {
            sent(next);
            setConfig(next);
          }}
          task={null}
          uiSchema={loaded ? schema : undefined}
        />
      </>
    );
  }

  renderWithQuery(
    <QueryClientProvider client={client}>
      <Editor />
    </QueryClientProvider>,
  );
  return sent;
}

function mountUnanswered(
  initial: ReturnType<typeof configWith>,
  schema: UiSchema,
) {
  const sent = vi.fn<(config: Record<string, unknown>) => void>();
  const pending: Array<(saved: boolean) => void> = [];

  function Editor() {
    const [config, setConfig] = useState<Record<string, unknown>>(initial);
    return (
      <TuneTab
        config={config}
        onChange={(next) => {
          sent(next);
          return new Promise<boolean>((resolve) => {
            pending.push((saved) => {
              if (saved) setConfig(next);
              resolve(saved);
            });
          });
        }}
        task={null}
        uiSchema={schema}
      />
    );
  }

  renderWithQuery(<Editor />);

  async function answer(saved: boolean) {
    await act(async () => {
      pending.shift()?.(saved);
    });
  }

  return { sent, answer };
}

function row(key: string): HTMLElement {
  return screen.getByText(key).closest<HTMLElement>('[role="button"]')!;
}

function setMode(key: string, name: "Fixed" | "Range" | "Choice") {
  fireEvent.click(within(row(key)).getByRole("radio", { name }));
}

function openRow(key: string) {
  fireEvent.click(screen.getByText(key));
}

function editNumber(name: string, value: string) {
  const input = screen.getByRole("textbox", { name });
  fireEvent.change(input, { target: { value } });
}

function selectOption(trigger: HTMLElement, name: string) {
  fireEvent.keyDown(trigger, { key: "ArrowDown" });
  const option = screen.getByRole("option", { name });
  fireEvent.keyDown(option, { key: "Enter" });
}

it("sends only the edited row", () => {
  const onChange = mount(configWith(), {
    search_space_catalog: catalog,
  } as never);
  openRow("learning_rate");
  editNumber("learning_rate min", "0.05");

  expect(onChange).toHaveBeenCalledTimes(1);
  const config = onChange.mock.calls[0][0] as ReturnType<typeof configWith>;
  const sent = config.tuning.optuna.space;
  expect(Object.keys(sent).length, "P-0123: number of rows sent").toBe(1);
  expect(sent.learning_rate).toEqual({
    type: "float",
    low: 0.05,
    high: 0.1,
    log: false,
    category: "model",
  });
});

it.each([
  {
    edit: "mode",
    key: "extra",
    change: () => setMode("extra", "Range"),
    expected: { type: "float", low: 0, high: 1, log: false, category: "model" },
  },
  {
    edit: "minimum",
    key: "learning_rate",
    change: () => {
      openRow("learning_rate");
      editNumber("learning_rate min", "0.05");
    },
    expected: {
      type: "float",
      low: 0.05,
      high: 0.1,
      log: false,
      category: "model",
    },
  },
  {
    edit: "maximum",
    key: "learning_rate",
    change: () => {
      openRow("learning_rate");
      editNumber("learning_rate max", "0.3");
    },
    expected: {
      type: "float",
      low: 0.01,
      high: 0.3,
      log: false,
      category: "model",
    },
  },
  {
    edit: "distribution",
    key: "learning_rate",
    change: () => {
      openRow("learning_rate");
      selectOption(
        screen.getByRole("combobox", { name: "learning_rate distribution" }),
        "Log-uniform",
      );
    },
    expected: {
      type: "float",
      low: 0.01,
      high: 0.1,
      log: true,
      category: "model",
    },
  },
  {
    edit: "step",
    key: "max_depth",
    change: () => {
      openRow("max_depth");
      editNumber("max_depth step", "2");
    },
    expected: {
      type: "int",
      low: 3,
      high: 9,
      log: false,
      step: 2,
      category: "model",
    },
  },
  {
    edit: "choices",
    key: "max_bin",
    change: () => {
      openRow("max_bin");
      fireEvent.click(screen.getByRole("button", { name: "15" }));
    },
    expected: {
      type: "categorical",
      choices: ["63", "127", "255", "511"],
      category: "model",
    },
  },
])("sends only the changed row for $edit", ({ key, change, expected }) => {
  const initial = configWith({ lambda_l1: explicit });
  const onChange = mount(initial, {
    search_space_catalog: [
      ...catalog,
      maxDepth,
      maxBin,
      { ...rangeRow("extra"), default_mode: "fixed", default_range: undefined },
    ],
  } as never);
  change();
  expect(onChange).toHaveBeenCalledTimes(1);
  expect(onChange.mock.calls[0][0]).toEqual(
    configWith({ lambda_l1: explicit, [key]: expected }),
  );
});

it("does not send unchanged range, Fixed number, or precision edits", () => {
  const onChange = mount(configWith({}, { metric: ["precision_at_k"] }), {
    search_space_catalog: [...catalog, seed, metric],
    special_search_space_fields: { metric: "metric" },
  } as never);
  openRow("learning_rate");
  const seedInput = within(row("seed")).getByRole("textbox");
  expect(seedInput).toHaveValue("1120");
  const kInput = within(row("metric").parentElement!).getByRole("textbox");
  expect(kInput).toHaveValue("10");

  for (const input of [
    screen.getByRole("textbox", { name: "learning_rate min" }),
    seedInput,
    kInput,
  ]) {
    fireEvent.focus(input);
    fireEvent.blur(input);
  }
  expect(onChange).toHaveBeenCalledTimes(0);
});

const precisionAtK = { metric: ["precision_at_k"] };

it.each([
  [
    "range minimum",
    {
      getInput: () => {
        openRow("learning_rate");
        return screen.getByRole("textbox", { name: "learning_rate min" });
      },
      first: "0.05",
      returned: "0.01",
      initial: configWith(),
      expected: configWith({ learning_rate: modelRange }),
    },
  ],
  [
    "Fixed seed",
    {
      getInput: () => within(row("seed")).getByRole("textbox"),
      first: "5",
      returned: "1120",
      initial: configWith(),
      expected: configWith({}, { seed: 1120 }),
    },
  ],
  [
    "precision_at_k",
    {
      getInput: () => within(row("metric").parentElement!).getByRole("textbox"),
      first: "7",
      returned: "10",
      initial: configWith({}, precisionAtK),
      expected: configWith({}, { ...precisionAtK, _precision_at_k_k: 10 }),
    },
  ],
])(
  "sends a value set back before the save has answered (%s)",
  async (_, { getInput, first, returned, initial, expected }) => {
    const { sent, answer } = mountUnanswered(initial, {
      search_space_catalog: [...catalog, seed, metric],
      special_search_space_fields: { metric: "metric" },
    } as never);
    const input = getInput();
    fireEvent.change(input, { target: { value: first } });
    fireEvent.change(input, { target: { value: returned } });

    expect(
      sent.mock.calls.length,
      "P-0123: saves of a change and its return",
    ).toBe(2);
    expect(sent.mock.calls[1][0]).toEqual(expected);

    await answer(true);
    await answer(true);
    expect(input).toHaveValue(returned);
    fireEvent.focus(input);
    fireEvent.blur(input);
    expect(sent).toHaveBeenCalledTimes(2);
  },
);

it("sends the original minimum while a second save is still unanswered", async () => {
  const { sent, answer } = mountUnanswered(configWith(), {
    search_space_catalog: catalog,
  } as never);
  openRow("learning_rate");
  editNumber("learning_rate min", "0.05");
  editNumber("learning_rate min", "0.07");
  await answer(false);
  editNumber("learning_rate min", "0.01");

  // Both edits and the return to the original minimum each need a save.
  expect(sent).toHaveBeenCalledTimes(3);
  expect(sent).toHaveBeenLastCalledWith(
    configWith({ learning_rate: modelRange }),
  );
  await answer(true);
  await answer(true);
});

it("sends no unchanged edit after refused saves", async () => {
  const { sent, answer } = mountUnanswered(configWith(), {
    search_space_catalog: catalog,
  } as never);
  openRow("learning_rate");
  editNumber("learning_rate min", "0.05");
  editNumber("learning_rate min", "0.01");
  await answer(false);
  await answer(false);

  fireEvent.blur(screen.getByRole("textbox", { name: "learning_rate min" }));
  expect(sent).toHaveBeenCalledTimes(2);
});

it("leaves the other fields of a row alone while a save is unanswered", () => {
  const { sent } = mountUnanswered(configWith(), {
    search_space_catalog: catalog,
  } as never);
  openRow("learning_rate");
  editNumber("learning_rate min", "0.05");

  const max = screen.getByRole("textbox", { name: "learning_rate max" });
  fireEvent.focus(max);
  fireEvent.blur(max);
  expect(sent).toHaveBeenCalledTimes(1);
});

it("keeps a row explicit when a value returns to its default", () => {
  const onChange = mount(configWith(), {
    search_space_catalog: catalog,
  } as never);
  openRow("learning_rate");
  editNumber("learning_rate min", "0.05");
  editNumber("learning_rate min", "0.01");
  fireEvent.blur(screen.getByRole("textbox", { name: "learning_rate min" }));

  expect(onChange).toHaveBeenCalledTimes(2);
  expect(onChange.mock.calls[1][0]).toEqual(
    configWith({ learning_rate: modelRange }),
  );
});

it("leaves choices alone when their content stays the same", () => {
  const onChange = mount(
    configWith({ custom: { type: "categorical", choices: ["one"] } }),
    {
      search_space_catalog: [{ ...metric, key: "custom" }],
    } as never,
  );
  openRow("custom");
  const input = screen.getByPlaceholderText("Type a value and press Enter");
  fireEvent.change(input, { target: { value: "one" } });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(onChange).toHaveBeenCalledTimes(0);
});

it("passes on a click on the displayed Fixed boolean", () => {
  const onChange = mount(configWith(), {
    search_space_catalog: [earlyStopping],
  } as never);
  const button = within(row("early_stopping.enabled")).getByRole("button", {
    name: "True",
  });
  expect(button).toHaveAttribute("data-active", "true");
  fireEvent.click(button);
  expect(onChange).toHaveBeenCalledTimes(1);
  expect(onChange.mock.calls[0][0]).toEqual(
    configWith({}, { "early_stopping.enabled": true }),
  );
});

it("shows a Fixed mark immediately and restores catalog defaults", () => {
  const onChange = mount(
    configWith(),
    { search_space_catalog: [...catalog, maxBin] } as never,
    { staleSnapshot: true },
  );
  setMode("learning_rate", "Fixed");
  const saved = onChange.mock.calls[0][0];
  expect(saved).toEqual(configWith({ learning_rate: fixed }));
  expect(
    within(row("learning_rate")).getByRole("radio", { name: "Fixed" }),
  ).toBeChecked();
  const badge = "search-space-row-modified-";
  expect(screen.getByTestId(`${badge}learning_rate`)).toBeVisible();
  expect(screen.queryByTestId(`${badge}lambda_l1`)).toBeNull();
  setMode("learning_rate", "Range");
  expect(onChange.mock.calls[1][0]).toEqual(
    configWith({ learning_rate: modelRange }),
  );
  setMode("max_bin", "Fixed");
  expect(onChange.mock.calls[2][0]).toEqual(
    configWith({ learning_rate: modelRange, max_bin: fixed }),
  );
  setMode("max_bin", "Choice");
  expect(onChange.mock.calls[3][0]).toEqual(
    configWith({ learning_rate: modelRange, max_bin: maxBinChoice }),
  );
  expect(onChange).toHaveBeenCalledTimes(4);
});

it("keeps the row name in an element of its own", () => {
  mount(configWith(), {
    search_space_catalog: [metric],
  } as never);
  setMode("metric", "Choice");

  expect(screen.getByTestId("search-space-row-modified-metric")).toBeVisible();
  const spans = Array.from(row("metric").querySelectorAll("span"));
  const count = spans.filter((span) => span.textContent === "metric").length;
  expect(count, "P-0123: spans that hold only the row's name").toBe(1);
});

it("removes the stored row when it has no catalog search default", () => {
  const onChange = mount(configWith({ lambda_l1: explicit, extra: explicit }), {
    search_space_catalog: [
      ...catalog,
      { ...rangeRow("extra"), default_mode: "fixed" },
    ],
  } as never);
  setMode("extra", "Fixed");
  expect(onChange).toHaveBeenCalledTimes(1);
  const saved = onChange.mock.calls[0][0];
  expect(saved).toEqual(configWith({ lambda_l1: explicit }));
});

const additionalSchema = {
  search_space_catalog: catalog,
  additional_params: ["extra"],
} as never;

it("adds a row without writing until its search mode changes", () => {
  const onChange = mount(configWith(), additionalSchema);
  selectOption(
    screen.getByRole("combobox", { name: "Add parameter to search space" }),
    "extra",
  );
  const input = within(row("extra")).getByRole("textbox");
  expect(input).toHaveValue("");
  fireEvent.focus(input);
  fireEvent.blur(input);
  expect(onChange).toHaveBeenCalledTimes(0);

  setMode("extra", "Range");
  expect(onChange).toHaveBeenCalledTimes(1);
  expect(onChange.mock.calls[0][0]).toEqual(
    configWith({
      extra: { type: "float", low: 0, high: 1, log: false, category: "model" },
    }),
  );
});

it.each([false, true])("shows a Fixed added row (late schema %s)", (late) => {
  const onChange = mount(configWith({ extra: fixed }), additionalSchema, {
    late,
  });
  if (late) {
    expect(screen.queryByText("extra")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Load schema" }));
  }
  const fixedMode = within(row("extra")).getByRole("radio", { name: "Fixed" });
  expect(fixedMode).toBeChecked();
  expect(screen.getByTestId("search-space-row-modified-extra")).toBeVisible();
  expect(onChange).toHaveBeenCalledTimes(0);
});

it.each([true, false])("uses Fixed owner values for visibility (%s)", (on) => {
  mount(
    configWith(
      { auto_num_leaves: fixed, "early_stopping.enabled": fixed },
      { auto_num_leaves: on, "early_stopping.enabled": on },
    ),
    {
      search_space_catalog: [
        { ...earlyStopping, key: "auto_num_leaves" },
        earlyStopping,
        rangeRow("num_leaves_ratio"),
        rangeRow("num_leaves"),
        rangeRow("early_stopping.rounds"),
        rangeRow("validation_ratio"),
        rangeRow("inner_valid"),
      ],
      conditional_visibility: {
        num_leaves_ratio: { auto_num_leaves: true },
        num_leaves: { auto_num_leaves: false },
        "early_stopping.rounds": { "early_stopping.enabled": true },
        validation_ratio: { "early_stopping.enabled": true },
        inner_valid: { "early_stopping.enabled": true },
      },
    } as never,
  );
  for (const key of [
    "num_leaves_ratio",
    "early_stopping.rounds",
    "validation_ratio",
    "inner_valid",
  ]) {
    expect(screen.queryByText(key) !== null).toBe(on);
  }
  expect(screen.queryByText("num_leaves") !== null).toBe(!on);
});
