import { spawn, type ChildProcess } from "node:child_process";
import { once } from "node:events";
import { createServer } from "node:net";
import { fileURLToPath } from "node:url";
import { expect, test } from "@playwright/test";

// Stage 1 check 5 (docs/stage-1-spec.md): the engine's demo app adapts one toy dimension from canned counts, with a working Undo.
// This drives the real demo: the Python host runs the real engine over canned counts, and the real React package shows the notice.
// Undo is permanent, so every run starts the demo afresh: a second run on the same host would find nothing left to adapt.
let demo: ChildProcess;
let url: string;

async function freePort() {
  const server = createServer().listen(0, "127.0.0.1");
  await once(server, "listening");
  const { port } = server.address() as { port: number };
  server.close();
  await once(server, "close");
  return port;
}

test.beforeEach(async ({ request }) => {
  const [host, app] = [await freePort(), await freePort()];
  url = `http://127.0.0.1:${app}/`;
  demo = spawn(process.execPath, [fileURLToPath(new URL("../../../engine/demo/start.mjs", import.meta.url))], {
    stdio: "ignore", env: { ...process.env, DEMO_HOST_PORT: String(host), DEMO_APP_PORT: String(app) },
  });
  for (const ready of [`http://127.0.0.1:${host}/state?kind=coding`, url]) {
    await expect.poll(async () => (await request.get(ready).catch(() => undefined))?.status(), { timeout: 60_000 }).toBe(200);
  }
});

test.afterEach(async () => {
  if (demo.exitCode === null) {
    demo.kill("SIGTERM");
    await once(demo, "exit");
  }
});

test("the demo adapts its toy dimension from canned counts and Undo restores it", async ({ page }) => {
  await page.goto(url);
  const setting = page.getByText("Long answers:").locator("strong");
  await expect(setting).toHaveText("folded");

  await page.getByRole("button", { name: "Run next session" }).click();
  await expect(setting).toHaveText("open");
  const notice = page.getByRole("status");
  await expect(notice).toContainText("Long answers changed to open");

  await notice.getByRole("button", { name: "Undo" }).click();
  await expect(setting).toHaveText("folded");
  await expect(page.getByRole("status")).toHaveCount(0);
  await page.reload();
  await expect(setting).toHaveText("folded");
  await expect(page.getByRole("status")).toHaveCount(0);
});
