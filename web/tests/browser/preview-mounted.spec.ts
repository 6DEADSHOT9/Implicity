import { expect, test } from "@playwright/test";

// The gallery's tests used to infer that a preview had mounted from its look attribute and a non-empty root. A preview
// now says so itself, with the settings it mounted under, so a frame that never mounts can be told from one that is slow.
test("a preview reports the settings it mounted with, and again after they change", async ({ page }) => {
  await page.goto("/tests/browser/gallery.html");
  const frame = page.locator("iframe[title='ReviewPanel · plain']");
  const mounted = () => frame.evaluate((element) => (element as HTMLIFrameElement).contentDocument?.documentElement.dataset.previewMounted ?? "");
  await page.getByLabel("Look").selectOption("notebook");
  await page.getByLabel("Mode").selectOption("dark");
  await expect.poll(mounted).toBe("notebook|dark|desktop|comfortable|3");
  await page.getByLabel("Look").selectOption("focused");
  await expect.poll(mounted).toBe("focused|dark|desktop|comfortable|3");
  await frame.evaluate((element) => (element as HTMLIFrameElement).contentWindow!.location.reload());
  await expect.poll(mounted).toBe("focused|dark|desktop|comfortable|3");
});
