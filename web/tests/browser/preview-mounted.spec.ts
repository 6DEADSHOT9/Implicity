import { expect, test } from "@playwright/test";

// A preview says itself when it has mounted the entry and state it was asked for, and with which settings, so a frame
// that never mounts can be told from one that is slow, and a placeholder is never mistaken for a skeleton.
const settings = (look: string, mode: string) => `${look}|${mode}|desktop|comfortable|3|ReviewPanel/plain`;

test("a preview reports the entry, state and settings it mounted with, and again after they change", async ({ page }) => {
  await page.goto("/tests/browser/gallery.html");
  const frame = page.locator("iframe[title='ReviewPanel · plain']");
  // During a reload the frame has no document element yet: that is still pending, not an error.
  const read = (name: "previewMounted" | "previewFailed") => frame.evaluate((element, key) => (element as HTMLIFrameElement).contentDocument?.documentElement?.dataset[key] ?? "", name);
  await page.getByLabel("Look").selectOption("notebook");
  await page.getByLabel("Mode").selectOption("dark");
  await expect.poll(() => read("previewMounted")).toBe(settings("notebook", "dark"));
  await page.getByLabel("Look").selectOption("focused");
  await expect.poll(() => read("previewMounted")).toBe(settings("focused", "dark"));
  await frame.evaluate((element) => (element as HTMLIFrameElement).contentWindow!.location.reload());
  await expect.poll(() => read("previewMounted")).toBe(settings("focused", "dark"));
  expect(await read("previewFailed")).toBe("");
});

for (const [name, from, to] of [["an entry that does not exist", "entry=ReviewPanel", "entry=Missing"], ["a state it does not declare", "state=plain", "state=nope"]]) {
  test(`${name} is reported as failed, never as mounted`, async ({ page }) => {
    await page.goto("/tests/browser/gallery.html");
    const frame = page.locator("iframe[title='ReviewPanel · plain']");
    const read = (key: "previewMounted" | "previewFailed") => frame.evaluate((element, name) => (element as HTMLIFrameElement).contentDocument?.documentElement?.dataset[name] ?? "", key);
    await expect.poll(() => read("previewMounted")).toBe(settings("default", "light"));
    await frame.evaluate((element, [before, after]) => { (element as HTMLIFrameElement).src = (element as HTMLIFrameElement).src.replace(before, after); }, [from, to]);
    await expect.poll(() => read("previewFailed")).toBe("unavailable");
    expect(await read("previewMounted")).toBe("");
  });
}
