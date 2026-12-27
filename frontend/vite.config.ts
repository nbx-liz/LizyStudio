import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import tsconfigPaths from "vite-tsconfig-paths";

export default defineConfig({
  plugins: [react(), tsconfigPaths(), tailwindcss()],
  build: {
    outDir: "../src/lizystudio/static",
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://localhost:8501",
        // Preserve the browser Host for the server's same-origin check.
        changeOrigin: false,
      },
      "/ws": {
        target: "ws://localhost:8501",
        ws: true,
      },
    },
  },
});
