import { createServer } from "node:http";
import { gunzipSync } from "node:zlib";
import { expect, test, type BrowserContext, type Page } from "@playwright/test";

test.use({ userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36" });

const first = "550e8400-e29b-41d4-a716-446655440050";
const second = "550e8400-e29b-41d4-a716-446655440051";

async function watchEvents(context: BrowserContext) {
  const events: { event: string; properties: Record<string, unknown> }[] = [];
  await context.addInitScript(() => {
    Object.defineProperty(navigator, "webdriver", { get: () => false });
    Object.defineProperty(navigator, "userAgentData", { get: () => undefined });
  });
  await context.route("http://posthog.invalid/**", async (route) => {
    const request = route.request();
    const body = request.postDataBuffer();
    if (body && new URL(request.url()).pathname === "/e/") {
      const payload = JSON.parse((body[0] === 0x1f && body[1] === 0x8b ? gunzipSync(body) : body).toString());
      events.push(...payload.batch);
    }
    await route.fulfill({ json: { status: 1 }, headers: {
      "access-control-allow-origin": request.headers().origin ?? "*",
      "access-control-allow-credentials": "true",
    } });
  });
  return events;
}

async function stubConversations(page: Page, messages: { id: string; role: "assistant"; content: string }[] = []) {
  await page.route("**/api/conversations", (route) => route.fulfill({ json: [
    { id: first, title: "First conversation" }, { id: second, title: "Second conversation" },
  ] }));
  await page.route("**/api/conversations/*", (route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-1);
    return route.fulfill({ json: { id, title: id === first ? "First conversation" : "Second conversation", messages: id === first ? messages : [] } });
  });
  await page.route("**/api/quota", (route) => route.fulfill({ json: { state: "unknown", windows: [], resets_at: null } }));
}

test("real chat navigation sends closed events and shares the message's session id", async ({ context, page }) => {
  const draft = "A private draft long enough to count when it is cleared.";
  const prompt = "A private prompt";
  const answer = "A private answer.\n\n```python\nprint(2)\n```\n\n| A | B |\n| --- | --- |\n| 1 | 2 |";
  const events = await watchEvents(context);
  await stubConversations(page);
  await page.route("**/api/chat", (route) => route.fulfill({
    status: 200, headers: { "content-type": "text/event-stream", "x-vercel-ai-ui-message-stream": "v1" },
    body: [
      { type: "start", messageId: "assistant" },
      { type: "text-start", id: "text" },
      { type: "text-delta", id: "text", delta: answer },
      { type: "text-end", id: "text" },
      { type: "finish" },
    ].map((part) => `data: ${JSON.stringify(part)}\n\n`).join("") + "data: [DONE]\n\n",
  }));
  await page.goto("/chat.html");
  await expect(page.getByRole("heading", { name: "First conversation" })).toBeVisible();
  const input = page.getByRole("textbox", { name: "Message" });
  await input.fill(draft);
  await input.fill("");
  await input.fill(prompt);
  const request = page.waitForRequest((request) => new URL(request.url()).pathname === "/api/chat");
  await page.getByRole("button", { name: "Submit" }).click();
  const body = (await request).postDataJSON();
  expect(body.id).toBe(first);
  expect(body.session_id).toMatch(/^[0-9a-f-]{36}$/);
  expect(body.session_id).not.toBe(first);

  const rendered = page.getByRole("article", { name: "Message" });
  await expect(rendered.getByText("A private answer.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Stop" })).toHaveCount(0);
  const copy = async (selector: string) => {
    await rendered.locator(selector).first().evaluate((node) => window.getSelection()!.selectAllChildren(node));
    await page.keyboard.press("ControlOrMeta+c");
    await page.evaluate(() => window.getSelection()?.removeAllRanges());
  };
  await copy("p");
  await copy("pre");
  await page.getByRole("button", { name: /Second conversation/ }).click();
  await expect(page.getByRole("heading", { name: "Second conversation" })).toBeVisible();

  await expect.poll(() => events.filter(({ event }) => event === "conversation_started")).toHaveLength(2);
  const own = (event: string, conversationId: string, extra = {}) => expect.objectContaining({
    event, properties: expect.objectContaining({ session_id: body.session_id, conversation_id: conversationId, ...extra }),
  });
  expect(events).toEqual(expect.arrayContaining([
    expect.objectContaining({ event: "session_started", properties: expect.objectContaining({ session_id: body.session_id }) }),
    own("conversation_started", first),
    own("draft_deleted", first, { length_bucket: "short" }),
    own("message_sent", first, { length_bucket: "short", attachment_count: 0 }),
    own("answer_shown", first, { length_bucket: "short", has_code: true, has_table: true, has_reasoning: false }),
    own("answer_copied", first, { share_bucket: "most" }),
    own("code_copied", first, { share_bucket: "all" }),
    own("conversation_ended", first),
    own("conversation_started", second),
  ]));
  for (const event of ["draft_deleted", "message_sent", "answer_shown", "answer_copied", "code_copied", "conversation_ended"]) {
    expect(events.filter((entry) => entry.event === event)).toHaveLength(1);
  }
  for (const privateText of [draft, prompt, "A private answer.", "print(2)"]) {
    expect(JSON.stringify(events)).not.toContain(privateText);
  }
});

test("native copy measures the rendered answer and code without presentation controls", async ({ context, page }) => {
  const small = "Private short copy sentinel.";
  const large = "Private long copy sentinel. ".repeat(120).trim();
  const code = "print('private code sentinel')";
  const events = await watchEvents(context);
  await stubConversations(page, [{ id: "assistant", role: "assistant", content: [
    small, large, "```python\n" + code + "\n```", "| One | Two |\n| --- | --- |\n| 1 | 2 |",
  ].join("\n\n") }]);
  await page.goto("/chat.html");
  await page.getByRole("button", { name: "Show more" }).click();
  const answer = page.getByRole("article", { name: "Message" });
  await expect(answer.getByRole("button", { name: "Show less" })).toBeVisible();
  await expect(answer.getByRole("table")).toBeVisible();

  const copied = () => events.filter(({ event }) => event === "answer_copied" || event === "code_copied")
    .map(({ event, properties }) => [event, properties.share_bucket]);
  async function copy(selection: "full" | "small" | "large" | "code") {
    await answer.evaluate((node, selection) => {
      const [short, long] = [...node.querySelectorAll("p")];
      const range = document.createRange();
      if (selection === "full") {
        range.setStartBefore(short);
        range.setEndAfter(node.querySelector("table")!);
      } else {
        range.selectNodeContents(selection === "small" ? short : selection === "large" ? long : node.querySelector("pre")!);
      }
      window.getSelection()?.removeAllRanges();
      window.getSelection()?.addRange(range);
    }, selection);
    await page.keyboard.press("ControlOrMeta+c");
    await page.evaluate(() => window.getSelection()?.removeAllRanges());
  }
  const expected: string[][] = [];
  for (const [selection, event, bucket] of [
    ["full", "answer_copied", "all"],
    ["small", "answer_copied", "some"],
    ["large", "answer_copied", "most"],
    ["code", "code_copied", "all"],
  ] as const) {
    await copy(selection);
    expected.push([event, bucket]);
    await expect.poll(copied).toEqual(expected);
  }
  expect(JSON.stringify(events)).not.toContain("copy sentinel");
  expect(JSON.stringify(events)).not.toContain(code);
});

test("stopping a displayed stream sends its elapsed seconds", async ({ context, page }) => {
  const events = await watchEvents(context);
  await stubConversations(page);
  const server = createServer((_request, response) => {
    response.writeHead(200, { "content-type": "text/event-stream", "x-vercel-ai-ui-message-stream": "v1" });
    response.write([
      { type: "start", messageId: "assistant" },
      { type: "text-start", id: "text" },
      { type: "text-delta", id: "text", delta: "Partial answer" },
    ].map((part) => `data: ${JSON.stringify(part)}

`).join(""));
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  try {
    const address = server.address();
    if (!address || typeof address === "string") throw new Error("Test stream server did not start");
    await page.route("**/api/chat", (route) => route.continue({ url: `http://127.0.0.1:${address.port}/api/chat` }));
    await page.goto("/chat.html");
    await page.getByRole("textbox", { name: "Message" }).fill("Start the stream");
    await page.getByRole("button", { name: "Submit" }).click();
    await expect(page.getByText("Partial answer")).toBeVisible();
    await page.getByRole("button", { name: "Stop" }).click();
    await expect(page.getByRole("button", { name: "Stop" })).toHaveCount(0);

    await expect.poll(() => events.filter(({ event }) => event === "generation_stopped")).toHaveLength(1);
    const stopped = events.find(({ event }) => event === "generation_stopped")!;
    const sent = events.find(({ event }) => event === "message_sent")!;
    expect(stopped.properties).toMatchObject({ conversation_id: first, session_id: sent.properties.session_id });
    const seconds = stopped.properties.seconds_since_answer;
    expect(typeof seconds).toBe("number");
    expect(Number(seconds)).toBeGreaterThanOrEqual(0);
    expect(Number(seconds) * 10).toBeCloseTo(Math.round(Number(seconds) * 10));
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
  }
});
