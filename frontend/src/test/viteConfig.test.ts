import { describe, expect, it } from "vitest";

const configs = import.meta.glob("../../vite.config.ts", {
  eager: true,
  import: "default",
});

describe("development API proxy", () => {
  it("preserves the browser authority", () => {
    expect(configs["../../vite.config.ts"]).toMatchObject({
      server: {
        proxy: {
          "/api": { target: "http://localhost:8501", changeOrigin: false },
        },
      },
    });
  });
});
