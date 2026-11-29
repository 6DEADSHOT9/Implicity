import { defineConfig } from "@playwright/test";
import ports from "../engine/demo/ports.json" with { type: "json" };

// Stage 1 acceptance (make acceptance). The checks run against a stack that is already up, so no web server is started here.
// No retries: a check that fails and then passes is a bug to file, not to hide.
export default defineConfig({
  testDir: "./tests/acceptance",
  retries: 0,
  workers: 1,
  reporter: "list",
  // The engine demo (check 5) needs no stack: its host runs the real engine on canned counts.
  webServer: { command: "node ../engine/demo/start.mjs", url: `http://127.0.0.1:${ports.app}`, reuseExistingServer: false, timeout: 120_000 },
  use: { baseURL: process.env.ACCEPTANCE_WEB_URL, browserName: "chromium", viewport: { width: 1201, height: 900 } },
});
