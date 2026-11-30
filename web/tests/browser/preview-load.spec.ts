import { expect, test, type Page } from "@playwright/test";
import { selectGallerySettings } from "./gallery-test-helpers";
import { holdPreviewDocuments, lateReport } from "../acceptance/preview-load";
import { watchPreviewRequests } from "../acceptance/preview-requests";

// The acceptance gallery check loads the preview frames a few at a time, each with its own deadline, so that a busy
// server slows the check down without making frames miss a deadline that only the queue behind them used up. A frame
// that does miss its own deadline fails the check, with what it was waiting for, whatever it does afterwards.
const DEADLINE = 3_000;

async function openOnTablet(page: Page) {
  const requests = watchPreviewRequests(page);
  const previews = await holdPreviewDocuments(page);
  await page.goto("/");
  await expect(page.locator("article[data-skeleton]").first()).toBeVisible();
  await selectGallerySettings(page, { "Screen size": "tablet" });
  await page.waitForFunction(() => [...document.querySelectorAll("iframe.gallery-preview-frame")].every((frame) => (frame as HTMLElement).dataset.deviceClass === "tablet"));
  return { requests, previews };
}

test("every preview loads once, no more than a few at a time, and mounts", async ({ page }) => {
  let served = 0;
  page.on("requestfinished", (request) => { if (new URL(request.url()).pathname === "/preview.html") served++; });
  const { requests, previews } = await openOnTablet(page);
  const outcome = await previews.release(requests);
  expect(lateReport("tablet", outcome)).toBeUndefined();
  const frames = await page.locator("iframe.gallery-preview-frame").count();
  expect(frames).toBeGreaterThan(100);
  const unmounted = await page.locator("iframe.gallery-preview-frame").evaluateAll((all) => all.filter((frame) => !(frame as HTMLIFrameElement).contentDocument?.documentElement.dataset.previewMounted).length);
  expect(unmounted).toBe(0);
  expect(previews.loading.peak).toBeGreaterThan(1);
  expect(previews.loading.peak).toBeLessThanOrEqual(12);
  // The desktop frames the screen size replaced were never loaded: one document each for the frames that are left.
  expect(served).toBe(frames);
});

test("a gallery whose modules never answer fails when it stalls, naming the module and the previews", async ({ page }) => {
  // The shared entry module of every preview: none of them can mount.
  await page.route("**/src/preview-entry.ts*", () => undefined);
  const { requests, previews } = await openOnTablet(page);
  const started = Date.now();
  const outcome = await previews.release(requests, { deadline: DEADLINE });
  const report = lateReport("tablet", outcome, DEADLINE);
  // The first 12 time out together; the other previews are never started, so the wait is one deadline, not one per group.
  expect(Date.now() - started).toBeLessThan(DEADLINE * 2);
  expect(report).toContain("12 previews missed their mount deadline");
  expect(report).toContain("still waiting for /src/preview-entry.ts");
  expect(report).toMatch(/\n[A-Za-z]+\/[a-z-]+: no mount within 3 s/);
  expect(outcome.notStarted.length).toBeGreaterThan(100);
});

test("a preview that mounts after its own deadline has still failed", async ({ page }) => {
  // The Card modules arrive after the deadline: Card's previews mount late, once the module is let through.
  await page.route("**/src/registry/Card/Card.tsx*", async (route) => { await new Promise((resolve) => setTimeout(resolve, DEADLINE + 2_000)); await route.fallback(); });
  const { requests, previews } = await openOnTablet(page);
  const outcome = await previews.release(requests, { deadline: DEADLINE });
  const report = lateReport("tablet", outcome, DEADLINE);
  expect(report).toContain("Card/empty: no mount within 3 s");
  // It does mount in the end, and that does not undo the verdict.
  const card = page.locator("iframe[title='Card · empty']");
  await expect.poll(() => card.evaluate((frame) => (frame as HTMLIFrameElement).contentDocument?.documentElement.dataset.previewMounted ?? "")).not.toBe("");
  expect(lateReport("tablet", outcome, DEADLINE)).toBeDefined();
});
