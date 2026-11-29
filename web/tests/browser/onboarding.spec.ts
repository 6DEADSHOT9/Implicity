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
  // It asks nothing else: the whole set of controls is the three switches and Start.
  expect(await page.locator("button, input, select, textarea, a[href], [tabindex]").evaluateAll((controls) => controls.map((control) => control.getAttribute("role") ?? control.tagName.toLowerCase()))).toEqual(["switch", "switch", "switch", "button"]);
  await expect(page.getByText("A typing profile is kept")).toBeVisible();
  await page.getByRole("button", { name: "Start" }).click();
  await expect(page.getByRole("heading", { name: "Implicity", exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Welcome to Implicity" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Temporary chat" }).first()).toBeVisible();
});
