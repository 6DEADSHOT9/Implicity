import { defineConfig } from "@playwright/test";

// Stage 1 acceptance (make acceptance). The checks run against a stack that is already up, so no web server is started here (the engine demo spec starts its own).
// No retries: a check that fails and then passes is a bug to file, not to hide.
export default defineConfig({
  testDir: "./tests/acceptance",
  retries: 0,
  workers: 1,
  reporter: "list",
  use: { baseURL: process.env.ACCEPTANCE_WEB_URL, browserName: "chromium", viewport: { width: 1201, height: 900 } },
});
