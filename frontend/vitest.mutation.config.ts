import { defineConfig } from "vitest/config";
import baseConfig from "./vitest.config";

export default defineConfig({
  ...baseConfig,
  test: {
    ...baseConfig.test,
    // Run only the focal module's tests to keep nightly mutation testing bounded.
    include: [
      "src/hooks/useConfigWriteFunnel.test.ts",
      "src/hooks/useConfigWriteFunnel.pbt.test.ts",
      "src/hooks/useConfigWriteFunnel.hold.test.ts",
      "src/hooks/useConfigWriteFunnel.strict.test.tsx",
    ],
  },
});
