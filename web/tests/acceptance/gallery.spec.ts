import { expect, test } from "@playwright/test";
import defaultLook from "../../../contracts/looks/default.json" with { type: "json" };
import focusedLook from "../../../contracts/looks/focused.json" with { type: "json" };
import notebookLook from "../../../contracts/looks/notebook.json" with { type: "json" };
import { selectGallerySettings } from "../browser/gallery-test-helpers";

// Stage 1 check 3 (docs/stage-1-spec.md): the gallery shows all 39 component skeletons in three looks, on desktop and tablet.
const SKELETONS = 39;
const looks = [defaultLook, focusedLook, notebookLook];
const devices = ["desktop", "tablet"] as const;

for (const look of looks) {
  for (const device of devices) {
    test(`all ${SKELETONS} skeletons render in the ${look.id} look on ${device}`, async ({ page }) => {
      test.setTimeout(180_000);
      await page.goto("/");
      await selectGallerySettings(page, { Look: look.id, "Screen size": device });
      const cards = page.locator("article[data-skeleton]");
      await expect(cards.first()).toBeVisible();
      const skeletons = await cards.evaluateAll((nodes) => [...new Set(nodes.map((node) => node.getAttribute("data-skeleton")))]);
      expect(skeletons, "the registry should expose exactly the documented skeletons").toHaveLength(SKELETONS);

      // A preview is done when its own document carries this look and device, shows content, and did not fail.
      const unfinished = () => page.locator("iframe.gallery-preview-frame").evaluateAll((frames, expected) => (frames as HTMLIFrameElement[]).flatMap((frame) => {
        const document = frame.contentDocument;
        const html = document?.documentElement;
        const root = document?.getElementById("root");
        const problems: string[] = [];
        if (html?.dataset.look !== expected.look) problems.push("look");
        if (html?.dataset.deviceClass !== expected.device) problems.push("device");
        if (html && getComputedStyle(html).getPropertyValue("--background").trim() !== expected.background) problems.push("background token");
        if (!root?.childElementCount) problems.push("empty");
        if (root?.querySelector("[role='alert']")?.textContent?.includes("preview failed")) problems.push("failed");
        if (frame.width !== String(expected.device === "desktop" ? 1440 : 800)) problems.push("width");
        return problems.length ? [`${frame.title}: ${problems.join(", ")}`] : [];
      }), { look: look.id, device, background: look.light.background });
      await expect.poll(unfinished, { timeout: 150_000, intervals: [500, 1000, 2000] }).toEqual([]);
      expect(await page.locator("iframe.gallery-preview-frame").count()).toBeGreaterThanOrEqual(SKELETONS);
    });
  }
}
