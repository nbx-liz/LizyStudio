import { spawnSync } from "node:child_process";
import {
  copyFileSync,
  mkdirSync,
  mkdtempSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { expect, it } from "vitest";

const frontend = join(import.meta.dirname, "../..");
const hookFactory = `import { useState } from "react";
export function makeHook() { return function useThing() { const [a] = useState(0); return a; }; }
`;

function withBiomeConfig(run: (directory: string) => void) {
  const directory = mkdtempSync(join(tmpdir(), "biome-config-"));
  try {
    for (const file of [
      "biome.json",
      "package.json",
      "biome-plugins/no-bare-called.grit",
    ]) {
      mkdirSync(dirname(join(directory, file)), { recursive: true });
      copyFileSync(join(frontend, file), join(directory, file));
    }
    run(directory);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
}

function writeSource(directory: string, file: string, source: string) {
  const path = join(directory, file);
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, source);
}

function lint(directory: string) {
  const result = spawnSync(
    join(frontend, "node_modules/.bin/biome"),
    ["lint", "src", "--reporter=json"],
    { cwd: directory, encoding: "utf8" },
  );
  if (result.error) throw result.error;
  const report = JSON.parse(result.stdout) as {
    diagnostics: {
      category: string;
      location: { path: string; start: { line: number } };
    }[];
  };
  return { diagnostics: report.diagnostics, status: result.status };
}

it("exempts hook factories only in the configured test paths", () => {
  withBiomeConfig((directory) => {
    for (const file of [
      "src/test/x.tsx",
      "src/a/x.test.tsx",
      "src/a/x.tsx",
      "src/hooks/example.ts",
      "src/hooks/example.test.ts",
    ]) {
      writeSource(directory, file, hookFactory);
    }

    const result = lint(directory);
    const files = result.diagnostics
      .filter(
        (diagnostic) =>
          diagnostic.category === "lint/correctness/noComponentHookFactories",
      )
      .map((diagnostic) => diagnostic.location.path)
      .sort();
    expect(files).toEqual([
      "src/a/x.tsx",
      "src/hooks/example.test.ts",
      "src/hooks/example.ts",
    ]);
    expect(result.status).toBe(1);
  });
});

const matchers = ["toHaveBeenCalled", "toBeCalled"];
const allowed = [
  'expect(logger).toHaveBeenCalledWith("Replace .toBeCalled() with an exact call count");',
  "expect(a).not.toHaveBeenCalled(); // A bare .toHaveBeenCalled() would assert the opposite.",
  'expect(logger).toHaveBeenCalledWith("\\".toHaveBeenCalled() // text");',
  "expect(logger).toBeCalledWith('\\'.toBeCalled() // text');",
  "expect(logger).toBeCalledWith(`\\`.toHaveBeenCalled() /* text */`);",
  "/* don't invoke .toBeCalled() */ expect(a).toBeCalledTimes(1);",
  '/* " */ expect(a).not.toBeCalled(); // .toBeCalled()',
  // The maintainer accepts optional chaining, bracket access and explicit suppression.
  "expect(spy)?.toHaveBeenCalled();",
  '// biome-ignore lint/complexity/useLiteralKeys: Exercise bracket access.\nexpect(spy)["toHaveBeenCalled"]();',
  "// biome-ignore lint/plugin: Explicitly permitted by the maintainer.\nexpect(spy).toHaveBeenCalled();",
  ...matchers.flatMap((matcher) => [
    `expect(a).not.${matcher}();`,
    `expect(a)\n  .not.${matcher}();`,
    `expect(a)\n  .not\n  .${matcher}();`,
    `expect(a).${matcher}Times(1);`,
    `expect(a).${matcher}With(1);`,
  ]),
].join("\n");

const refused = (matcher: string) =>
  [
    `expect(spy).${matcher}();`,
    `expect(logger).${matcher}With(expect.stringMatching(/\\/api\\//)); expect(spy).${matcher}();`,
    `render(<p>Don't save</p>); expect(spy).${matcher}(); render(<p>Can't save</p>);`,
    `expect(logger).${matcher}With(\`saved \${expect(spy).${matcher}()}\`);`,
    `expect(spy).\n  ${matcher}();`,
    `expect(spy).resolves.${matcher}();`,
    `expect(a).not.${matcher}(); expect(b).${matcher}();`,
    `expect(a).${matcher}Times(1); expect(b).${matcher}();`,
    `expect(a).${matcher}With("text"); expect(b).${matcher}();`,
    `expect(a).${matcher}(); // don't care`,
    `expect(f("http://x")).${matcher}();`,
    `expect(a).${matcher}(); /* " */`,
    `expect(a).${matcher}With("// .${matcher}()"); expect(b).${matcher}(); expect(c).${matcher}With("text");`,
    `/* .${matcher}() */ expect(b).${matcher}(); /* another comment */`,
  ].join("\n");

function pluginFindings(result: ReturnType<typeof lint>) {
  return result.diagnostics
    .filter((diagnostic) => diagnostic.category === "plugin")
    .map(({ location }) => `${location.path}:${location.start.line}`)
    .sort();
}

it("requires exact call counts for bare matchers", () => {
  withBiomeConfig((directory) => {
    const missing = lint(directory);
    expect(missing.status).toBe(1);
    expect(missing.diagnostics.map(({ category }) => category)).toContain(
      "fs/cantRead",
    );

    writeSource(directory, "src/test/allowed.tsx", allowed);
    const clean = lint(directory);
    expect(pluginFindings(clean)).toEqual([]);
    expect(clean.status).toBe(0);

    const expected = matchers.flatMap((matcher) => {
      const file = `src/test/${matcher}.test.tsx`;
      writeSource(directory, file, refused(matcher));
      return [1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 13, 14, 15].map(
        (line) => `${file}:${line}`,
      );
    });
    for (const file of [
      "src/components/ui/x.test.ts",
      "src/api/generated/x.test.tsx",
    ]) {
      writeSource(
        directory,
        file,
        matchers.map((matcher) => `expect(spy).${matcher}();`).join("\n"),
      );
      expected.push(`${file}:1`, `${file}:2`);
    }
    const result = lint(directory);
    expect(pluginFindings(result)).toEqual(expected.sort());
    expect(result.status).toBe(1);
  });
});
