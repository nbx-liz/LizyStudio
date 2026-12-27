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

it("exempts hook factories only in the configured test paths", () => {
  const directory = mkdtempSync(join(tmpdir(), "biome-config-"));
  try {
    for (const file of ["biome.json", "package.json"]) {
      copyFileSync(join(frontend, file), join(directory, file));
    }
    for (const file of [
      "src/test/x.tsx",
      "src/a/x.test.tsx",
      "src/a/x.tsx",
      "src/hooks/example.ts",
      "src/hooks/example.test.ts",
    ]) {
      const path = join(directory, file);
      mkdirSync(dirname(path), { recursive: true });
      writeFileSync(path, hookFactory);
    }

    const result = spawnSync(
      join(frontend, "node_modules/.bin/biome"),
      ["lint", "src", "--reporter=json"],
      { cwd: directory, encoding: "utf8" },
    );
    if (result.error) throw result.error;
    const report = JSON.parse(result.stdout) as {
      diagnostics: { category: string; location: { path: string } }[];
    };
    const files = report.diagnostics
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
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});
