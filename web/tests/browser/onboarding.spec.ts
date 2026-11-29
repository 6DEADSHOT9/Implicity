import { expect, test } from "@playwright/test";

test("first run shows the intro and the consent screen once, then the chat", async ({ page }) => {
  await page.route("**/api/quota", (route) => route.fulfill({ json: { state: "ok", windows: [], resets_at: null } }));
  await page.route("**/api/conversations", (route) => route.fulfill({ json: [] }));
  await page.goto("/chat.html");
  await expect(page.getByRole("heading", { name: "Welcome to Implicity" })).toBeVisible();
  await page.getByRole("button", { name: "Continue" }).click();
  const switches = page.getByRole("switch");
  await expect(switches).toHaveCount(3);
  for (const item of await switches.all()) await expect(item).toBeChecked();
  // It asks nothing else: the keyboard visits the three switches and Start, and nothing editable is there.
  const visited: string[] = [];
  for (let stop = 0; stop < 5; stop += 1) {
    await page.keyboard.press("Tab");
    visited.push(await page.evaluate(() => {
      const focused = document.activeElement!;
      if (focused === document.body) return "body";
      const label = focused.id ? document.querySelector(`label[for="${focused.id}"]`)?.textContent : null;
      return `${focused.getAttribute("role") ?? focused.tagName.toLowerCase()}:${focused.getAttribute("aria-label") || label || focused.textContent}`;
    }));
  }
  expect(visited.slice(0, 4)).toEqual(["switch:Memory", "switch:Deleted drafts", "switch:State inference", "button:Start"]);
  expect(visited[4]).toBe("body");
  expect(await page.locator("input, select, textarea, [contenteditable]:not([contenteditable=false]), [role=textbox], [role=radio], [role=checkbox], [role=combobox]").count()).toBe(0);
  await expect(page.getByText("A typing profile is kept")).toBeVisible();
  await page.getByRole("button", { name: "Start" }).click();
  await expect(page.getByRole("heading", { name: "Implicity", exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Welcome to Implicity" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Temporary chat" }).first()).toBeVisible();
});
