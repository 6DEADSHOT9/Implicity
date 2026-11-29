import { mkdirSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";
import { expect, test } from "@playwright/test";

// Stage 1 check 4 (docs/stage-1-spec.md): behaviour events reach the event store with no message content (rule 2).
// This drives a real chat in a real browser and records which session and chat it was; the acceptance runner then
// reads that session's stored events back and checks them against the event contract (scripts/acceptance.py).
// What it exercises: typed text, the keys pressed while typing, the send, the answer or its failure, and (for a
// completed answer) the turn's summary, which the next action sends. Stage 1
// chat has attachments off, so no file name reaches the composer here; file-name and key stripping are covered
// by the capture tests, and the file-enabled Composer fixture exercises a real attachment.
const runFile = process.env.ACCEPTANCE_RUN_FILE!;
const typed = process.env.ACCEPTANCE_TYPED ?? "zebra-quartz-7741";

// The browser SDK drops events from a browser that looks automated, so this one must not.
test.use({ userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36" });
test.beforeEach(({ context }) => context.addInitScript(() => {
  Object.defineProperty(navigator, "webdriver", { get: () => false });
  Object.defineProperty(navigator, "userAgentData", { get: () => undefined });
}));

test("a real chat sends its events from a known session and chat", async ({ page }) => {
  test.setTimeout(240_000);
  expect(runFile, "ACCEPTANCE_RUN_FILE says where to record the run").toBeTruthy();

  // The page lists the chats, then opens the first. A new chat started before that would be replaced by the late answer.
  const listed = new Promise<{ json(): Promise<unknown[]> }>((resolve) => page.on("response", (response) => {
    if (response.request().method() === "GET" && new URL(response.url()).pathname === "/api/conversations") resolve(response);
  }));
  await page.goto("/chat.html");
  const welcome = page.getByRole("heading", { name: "Welcome to Implicity" });
  const sidebarNewChat = page.getByRole("button", { name: "New chat", exact: true }).first();
  await expect(welcome.or(sidebarNewChat)).toBeVisible();
  if (await welcome.isVisible()) {
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("button", { name: "Start" }).click();
  }
  const existing = (await (await listed).json()).length;
  // An empty message list has no height, so it counts as there, not as visible.
  if (existing) await expect(page.getByRole("list", { name: "Conversation messages" })).toBeAttached();
  // The page swaps in the new chat, and a fresh composer, when the server answers; anything typed before then is lost.
  await sidebarNewChat.click();
  await expect(page.getByRole("region", { name: "Chats" }).getByRole("listitem")).toHaveCount(existing + 1);

  const input = page.getByRole("textbox", { name: "Message" });
  await input.pressSequentially(`Remember ${typed}`);
  await expect(input).toHaveValue(`Remember ${typed}`);
  const chatRequest = page.waitForRequest((request) => new URL(request.url()).pathname === "/api/chat");
  await page.getByRole("button", { name: "Submit" }).click();
  const sent = (await chatRequest).postDataJSON() as { id: string; session_id: string };

  // The turn ends with an answer, or with an error when Hermes cannot answer. Wait for it to end, not just to begin.
  const answer = page.getByRole("article", { name: "Message" });
  await expect(answer.or(page.getByRole("alert")).first()).toBeVisible({ timeout: 120_000 });
  await expect(page.getByRole("button", { name: "Stop" })).toHaveCount(0, { timeout: 120_000 });
  await expect(page.getByRole("button", { name: "Submit" })).toBeVisible();
  const completedReply = (await page.getByRole("alert").count()) === 0 && (await answer.count()) > 0;
  // The first action after a finished answer ends its turn and sends the turn's summary.
  if (completedReply) await page.mouse.click(2, 2);
  const shown = (await answer.allInnerTexts()).filter((text) => text.trim().length > 3);

  mkdirSync(dirname(runFile), { recursive: true });
  writeFileSync(runFile, JSON.stringify({ conversationId: sent.id, sessionId: sent.session_id, completedReply, shown }));
});
