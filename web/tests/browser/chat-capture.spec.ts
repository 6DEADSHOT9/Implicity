import { createServer } from "node:http";
import { gunzipSync } from "node:zlib";
import { expect, test, type BrowserContext, type Locator, type Page } from "@playwright/test";

test.use({ userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36" });

// The first-run screen is covered in onboarding.spec.ts; these specs start from a person whose answer the server already holds.
test.beforeEach(({ context }) => context.route("**/consent", (route) => route.fulfill({ json: { memory: true, deleted_drafts: true, state_inference: true } })));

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

async function stubTemporary(context: BrowserContext, page: Page) {
  const events = await watchEvents(context);
  const temporary = "550e8400-e29b-41d4-a716-446655440052";
  await stubConversations(page);
  const created: unknown[] = [];
  const deleted: string[] = [];
  // Watched as a request, because one sent as the page unloads may never get an answer.
  page.on("request", (request) => { if (request.method() === "DELETE") deleted.push(new URL(request.url()).pathname.split("/").at(-1)!); });
  await page.route(`**/api/conversations/${temporary}`, (route) => route.request().method() === "DELETE" ? route.fulfill({ status: 204 }) : route.fallback());
  await page.route("**/api/conversations", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    created.push(route.request().postDataJSON());
    return route.fulfill({ json: { id: temporary, title: "New chat", temporary: true } });
  });
  await page.route("**/api/chat", (route) => route.fulfill({
    status: 200, headers: { "content-type": "text/event-stream", "x-vercel-ai-ui-message-stream": "v1" },
    body: [
      { type: "start", messageId: "assistant" },
      { type: "text-start", id: "text" },
      { type: "text-delta", id: "text", delta: "A private answer." },
      { type: "text-end", id: "text" },
      { type: "finish" },
    ].map((part) => `data: ${JSON.stringify(part)}\n\n`).join("") + "data: [DONE]\n\n",
  }));
  return { events, created, deleted, temporary };
}

test("a temporary chat sends no event, then events resume in a stored chat", async ({ context, page }) => {
  const { events, created, deleted, temporary } = await stubTemporary(context, page);
  await page.goto("/chat.html");
  await expect(page.getByRole("heading", { name: "First conversation" })).toBeVisible();
  await expect.poll(() => events.filter(({ event }) => event === "conversation_started")).toHaveLength(1);
  await page.getByRole("button", { name: "Temporary chat" }).click();
  await expect(page.getByRole("heading", { name: "Temporary chat" })).toBeVisible();
  const input = page.getByRole("textbox", { name: "Message" });
  await input.fill("A private draft long enough to count when it is cleared.");
  await input.fill("");
  await input.fill("A private prompt");
  await page.getByRole("button", { name: "Submit" }).click();
  await expect(page.getByRole("article", { name: "Message" }).getByText("A private answer.")).toBeVisible();
  await page.getByRole("button", { name: /Second conversation/ }).click();
  await expect.poll(() => events.filter(({ event }) => event === "conversation_started")).toHaveLength(2);
  const names = events.map(({ event }) => event);
  // Between leaving the first chat and entering the second, the temporary chat sent nothing.
  expect(names.slice(names.indexOf("conversation_ended"))).toEqual(expect.not.arrayContaining(["message_sent", "draft_deleted", "answer_shown"]));
  expect(events.some(({ properties }) => properties.conversation_id === temporary)).toBe(false);
  expect(created).toEqual([{ temporary: true }]);
  // Leaving it for a stored chat deleted it.
  expect(deleted).toEqual([temporary]);
  // Going into a temporary chat and back is one session: same id, one start.
  const started = events.filter(({ event }) => event === "conversation_started");
  expect(started[1].properties.session_id).toBe(started[0].properties.session_id);
  expect(events.filter(({ event }) => event === "session_started")).toHaveLength(1);
  expect(names.slice(names.indexOf("conversation_ended")).filter((name) => name !== "component_shown" && name !== "component_seen")).toEqual(["conversation_ended", "conversation_started"]);
});

test("reloading from a temporary chat deletes it, keeps the session and sends nothing for it", async ({ context, page }) => {
  const { events, temporary } = await stubTemporary(context, page);
  await context.addInitScript(() => {
    const send = window.fetch;
    window.fetch = (...args) => {
      const init = args[1] as RequestInit | undefined;
      if (init?.method === "DELETE") sessionStorage.setItem("left-temporary", JSON.stringify([...JSON.parse(sessionStorage.getItem("left-temporary") ?? "[]"), { url: String(args[0]), keepalive: init.keepalive }]));
      return send(...args);
    };
  });
  await page.goto("/chat.html");
  await expect(page.getByRole("heading", { name: "First conversation" })).toBeVisible();
  await expect.poll(() => events.filter(({ event }) => event === "conversation_started")).toHaveLength(1);
  await page.getByRole("button", { name: "Temporary chat" }).click();
  await expect(page.getByRole("heading", { name: "Temporary chat" })).toBeVisible();
  const input = page.getByRole("textbox", { name: "Message" });
  await input.fill("A private prompt");
  await page.getByRole("button", { name: "Submit" }).click();
  await expect(page.getByRole("article", { name: "Message" }).getByText("A private answer.")).toBeVisible();
  await page.reload();
  // Reloading leaves the temporary chat, so the page asks for it to be deleted as it unloads. The
  // browser tooling cannot see a request sent while a page unloads, so the call is recorded in the
  // page; the server's side of it is covered by the API tests and compose-access-smoke.
  expect(JSON.parse((await page.evaluate(() => sessionStorage.getItem("left-temporary")))!)).toEqual([{ url: `/api/conversations/${temporary}`, keepalive: true }]);
  await expect(page.getByRole("heading", { name: "First conversation" })).toBeVisible();
  await expect.poll(() => events.filter(({ event }) => event === "conversation_started")).toHaveLength(2);
  const started = events.filter(({ event }) => event === "conversation_started");
  expect(started[1].properties.session_id).toBe(started[0].properties.session_id);
  expect(events.filter(({ event }) => event === "session_started")).toHaveLength(1);
  expect(events.some(({ properties }) => properties.conversation_id === temporary)).toBe(false);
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

const dragShapes: Record<string, string> = {
  paragraphs: "First private paragraph.\n\nSecond private paragraph.\n\nThird private paragraph.",
  "ending with a list": "Intro private paragraph.\n\n- alpha private item\n- beta private item",
  "starting with a list": "- alpha private item\n- beta private item\n\nOutro private paragraph.",
  "list only": "- alpha private item\n- beta private item\n- gamma private item",
  "table only": "| One | Two |\n| --- | --- |\n| 1 | 2 |",
  "code only": "```python\nprint('private code sentinel')\nprint('second private line')\n```",
};

async function openAnswer(page: Page, content: string) {
  await stubConversations(page, [{ id: "assistant", role: "assistant", content }]);
  await page.goto("/chat.html");
  const answer = page.getByRole("article", { name: "Message" });
  await expect(answer).toBeVisible();
  // A mouse drag uses measured coordinates, so wait until fonts are loaded and the answer has stopped moving.
  await answer.evaluate(async (node) => {
    await document.fonts.ready;
    const left = () => Math.round(node.getBoundingClientRect().left * 10);
    for (let stable = 0, last = left(); stable < 20;) {
      await new Promise(requestAnimationFrame);
      const now = left();
      stable = now === last ? stable + 1 : 0;
      last = now;
    }
  });
  return answer;
}

// Drags the real mouse from the first character of one visible text block to the last character of another.
async function dragAnswer(page: Page, answer: Locator, from = 0, to = -1) {
  const points = await answer.evaluate((root, [from, to]) => {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const nodes: Text[] = [];
    for (let node = walker.nextNode() as Text | null; node; node = walker.nextNode() as Text | null) {
      if (node.data.trim() && !node.parentElement?.closest('button, caption, [data-slot="code-block-header"]')) nodes.push(node);
    }
    const rect = (node: Text, offset: number) => {
      const range = document.createRange();
      range.setStart(node, offset);
      range.setEnd(node, offset + 1);
      return range.getBoundingClientRect();
    };
    const start = nodes.at(from)!;
    const end = nodes.at(to)!;
    const a = rect(start, start.data.search(/\S/));
    const b = rect(end, end.data.trimEnd().length - 1);
    return { startX: a.left + 1, startY: a.top + a.height / 2, endX: b.right - 1, endY: b.top + b.height / 2 };
  }, [from, to]);
  await page.mouse.move(points.startX, points.startY);
  await page.mouse.down();
  await page.mouse.move(points.endX, points.endY, { steps: 10 });
  await page.mouse.up();
  await page.keyboard.press("ControlOrMeta+c");
  await page.evaluate(() => window.getSelection()?.removeAllRanges());
}

for (const [shape, content] of Object.entries(dragShapes)) {
  test(`a real mouse drag over a whole answer of ${shape} records all`, async ({ context, page }) => {
    const events = await watchEvents(context);
    await dragAnswer(page, await openAnswer(page, content));
    const code = shape === "code only";
    await expect.poll(() => events.filter(({ event }) => event.endsWith("_copied")).map(({ event, properties }) => [event, properties.share_bucket]))
      .toEqual([[code ? "code_copied" : "answer_copied", "all"]]);
    expect(JSON.stringify(events)).not.toContain("private");
  });
}

test("a real mouse drag over part of an answer follows the half threshold", async ({ context, page }) => {
  const events = await watchEvents(context);
  const answer = await openAnswer(page, "aaaaaaaaaaaaaaaaaaaa\n\nbbbbbbbbbbbbbbbbbbbb\n\ncccccccccccccccccccc");
  await dragAnswer(page, answer, 0, 0);
  await dragAnswer(page, answer, 0, 1);
  await expect.poll(() => events.filter(({ event }) => event === "answer_copied").map(({ properties }) => properties.share_bucket))
    .toEqual(["some", "most"]);
});

test("selecting only the table caption or only whitespace records nothing", async ({ context, page }) => {
  const events = await watchEvents(context);
  const answer = await openAnswer(page, "Intro paragraph.\n\n- alpha\n- beta\n\n| One | Two |\n| --- | --- |\n| 1 | 2 |");
  for (const target of ["caption", "whitespace"] as const) {
    await answer.evaluate((root, target) => {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      let node = walker.nextNode() as Text | null;
      while (node && !(target === "caption" ? node.parentElement?.closest("caption") : !node.data.trim() && !node.parentElement?.closest("pre"))) node = walker.nextNode() as Text | null;
      if (!node) throw new Error(`no ${target} text`);
      const range = document.createRange();
      range.setStart(node, 0);
      range.setEnd(node, node.length);
      window.getSelection()?.removeAllRanges();
      window.getSelection()?.addRange(range);
    }, target);
    await page.keyboard.press("ControlOrMeta+c");
  }
  await dragAnswer(page, answer);
  await expect.poll(() => events.filter(({ event }) => event.endsWith("_copied")).map(({ event, properties }) => [event, properties.share_bucket]))
    .toEqual([["answer_copied", "all"]]);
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
