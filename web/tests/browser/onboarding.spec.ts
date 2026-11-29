import { expect, test, type BrowserContext } from "@playwright/test";

type Choices = { memory: boolean; deleted_drafts: boolean; state_inference: boolean };

// The server keeps the one answer; both browsers below talk to the same one.
function consentServer() {
  const server = { saved: undefined as Choices | undefined, puts: 0, failNextPut: false };
  return { server, install: async (context: BrowserContext) => {
    await context.route("**/consent", (route) => {
      if (route.request().method() === "PUT") {
        server.puts += 1;
        if (server.failNextPut) { server.failNextPut = false; return route.fulfill({ status: 500, json: { detail: "broken" } }); }
        server.saved = route.request().postDataJSON();
        return route.fulfill({ json: server.saved });
      }
      return server.saved ? route.fulfill({ json: server.saved }) : route.fulfill({ status: 404, json: { detail: "Consent has not been given" } });
    });
    await context.route("**/api/quota", (route) => route.fulfill({ json: { state: "ok", windows: [], resets_at: null } }));
    await context.route("**/api/conversations", (route) => route.fulfill({ json: [] }));
  } };
}

test("a failed save keeps onboarding open, and a second browser is not asked again once it succeeds", async ({ browser }) => {
  const { server, install } = consentServer();
  const first = await browser.newContext();
  await install(first);
  const page = await first.newPage();
  await page.goto("/chat.html");
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByRole("switch", { name: "Memory" }).click();
  server.failNextPut = true;
  await page.getByRole("button", { name: "Start" }).click();
  await expect(page.getByRole("alert")).toContainText("could not be saved");
  await expect(page.getByRole("switch", { name: "Memory" })).not.toBeChecked();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Welcome to Implicity" })).toBeVisible();
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByRole("button", { name: "Start" }).click();
  await expect(page.getByRole("button", { name: "Temporary chat" }).first()).toBeVisible();
  expect(server.saved).toEqual({ memory: true, deleted_drafts: true, state_inference: true });
  // A different browser, with its own empty storage, opens the chat without being asked.
  const second = await browser.newContext();
  await install(second);
  const other = await second.newPage();
  await other.goto("/chat.html");
  await expect(other.getByRole("button", { name: "Temporary chat" }).first()).toBeVisible();
  await expect(other.getByRole("heading", { name: "Welcome to Implicity" })).toHaveCount(0);
  await first.close();
  await second.close();
});

test("first run shows the intro and the consent screen once, then the chat", async ({ context, page }) => {
  await consentServer().install(context);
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
