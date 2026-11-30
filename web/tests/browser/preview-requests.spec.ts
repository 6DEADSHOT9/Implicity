import { expect, test } from "@playwright/test";
import { watchPreviewRequests } from "../acceptance/preview-requests";

// A preview that never mounts has to be explained by what the browser could not load for it. The preview document is
// the first of those loads, and the frame has no address of its own yet when that one fails.
const preview = { entry: "Card", state: "empty" };

test("a preview document that fails before its frame has an address is named", async ({ page }) => {
  const watch = watchPreviewRequests(page);
  await page.route(`**/preview.html?entry=${preview.entry}&state=${preview.state}`, (route) => route.abort());
  await page.goto("/");
  await expect.poll(() => watch.about([preview])).toContain(`net::ERR_FAILED /preview.html?entry=${preview.entry}&state=${preview.state}`);
  // Another preview is not blamed for it (it may still be loading, which is not a failure).
  expect(watch.about([{ entry: "Card", state: "default" }]).filter((line) => line.startsWith("net::"))).toEqual([]);
});

test("a preview document the server never answers is named as still waiting", async ({ page }) => {
  const watch = watchPreviewRequests(page);
  await page.route(`**/preview.html?entry=${preview.entry}&state=${preview.state}`, () => undefined);
  await page.goto("/");
  await expect.poll(() => watch.about([preview])).toContain(`still waiting for /preview.html?entry=${preview.entry}&state=${preview.state}`);
});
