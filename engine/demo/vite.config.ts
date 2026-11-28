import { defineConfig } from "vitest/config";
import ports from "./ports.json" with { type: "json" };

export default defineConfig({
  server: {
    host: "127.0.0.1",
    port: ports.app,
    strictPort: true,
    proxy: {
      "/state": `http://127.0.0.1:${ports.host}`,
      "/notices": `http://127.0.0.1:${ports.host}`,
      "/decisions": `http://127.0.0.1:${ports.host}`,
      "/demo": `http://127.0.0.1:${ports.host}`,
    },
  },
  test: { environment: "jsdom", include: ["tests/**/*.test.tsx"] },
});
