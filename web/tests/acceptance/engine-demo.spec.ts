import { expect, test } from "@playwright/test";
import ports from "../../../engine/demo/ports.json" with { type: "json" };

// Stage 1 check 5 (docs/stage-1-spec.md): the engine's demo app adapts one toy setting from canned counts, with a working Undo.
// This drives the real demo: the Python host runs the real engine over canned counts, and the real React package shows the notice.
test("the demo adapts its toy setting from canned counts and Undo restores it", async ({ page, request }) => {
  await expect.poll(async () => (await request.get(`http://127.0.0.1:${ports.host}/state?kind=coding`).catch(() => undefined))?.status(), { timeout: 60_000 }).toBe(200);
  await page.goto(`http://127.0.0.1:${ports.app}/`);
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
