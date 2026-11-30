import { expect, test } from "@playwright/test";
import { selectGallerySettings } from "./gallery-test-helpers";
import { holdPreviewDocuments } from "../acceptance/preview-load";

// The acceptance gallery check loads the preview frames a few at a time, each with its own deadline, so that a busy
// server slows the check down without making frames miss a deadline that only the queue behind them used up.
test("every preview loads once, no more than a few at a time, and mounts", async ({ page }) => {
  let served = 0;
  page.on("requestfinished", (request) => { if (new URL(request.url()).pathname === "/preview.html") served++; });
  const previews = await holdPreviewDocuments(page);
  await page.goto("/");
  await expect(page.locator("article[data-skeleton]").first()).toBeVisible();
  await selectGallerySettings(page, { "Screen size": "tablet" });
  await page.waitForFunction(() => [...document.querySelectorAll("iframe.gallery-preview-frame")].every((frame) => (frame as HTMLElement).dataset.deviceClass === "tablet"));
  await previews.release();
  const frames = await page.locator("iframe.gallery-preview-frame").count();
  expect(frames).toBeGreaterThan(100);
  const unmounted = await page.locator("iframe.gallery-preview-frame").evaluateAll((all) => all.filter((frame) => !(frame as HTMLIFrameElement).contentDocument?.documentElement.dataset.previewMounted).length);
  expect(unmounted).toBe(0);
  expect(previews.loading.peak).toBeGreaterThan(1);
  expect(previews.loading.peak).toBeLessThanOrEqual(12);
  // The desktop frames the screen size replaced were never loaded: one document each for the frames that are left.
  expect(served).toBe(frames);
});
