import { defineConfig } from "vitest/config";
import fixedPorts from "./ports.json" with { type: "json" };

const ports = { host: Number(process.env.DEMO_HOST_PORT ?? fixedPorts.host), app: Number(process.env.DEMO_APP_PORT ?? fixedPorts.app) };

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
