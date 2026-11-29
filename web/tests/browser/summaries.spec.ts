import { createServer } from "node:http";
import { gunzipSync } from "node:zlib";
import { expect, test, type BrowserContext, type Page } from "@playwright/test";
import validateEvent from "../../src/contracts/event-validator.js";

test.use({ userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36" });

// First run is covered in onboarding.spec.ts; these specs start from a person whose choices the server already holds,
// saved and read back through PUT and GET /consent as the app does.
test.beforeEach(async ({ context }) => {
  let saved: unknown = { memory: true, deleted_drafts: true, state_inference: true };
  await context.route("**/consent", (route) => {
    if (route.request().method() === "PUT") saved = route.request().postDataJSON();
    return route.fulfill({ json: saved });
  });
});

const first = "550e8400-e29b-41d4-a716-446655440050";
const second = "550e8400-e29b-41d4-a716-446655440051";
const temporary = "550e8400-e29b-41d4-a716-446655440052";
type Sent = { event: string; properties: Record<string, unknown> };

async function watchEvents(context: BrowserContext) {
  const events: Sent[] = [];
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

const named = (events: Sent[], name: string) => events.filter(({ event }) => event === name);
const typing = ["backspace_rate", "burst_count", "composing_time", "key_gap_spread", "mean_key_gap", "pause_count"];
const shared = ["contracts_version", "device_class", "distinct_id", "event_id", "input_type", "layout_version", "name", "registry_version", "session_id", "timestamp", "token"];
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const text = (pattern: RegExp) => (value: unknown) => typeof value === "string" && pattern.test(value);
const oneOf = (...values: string[]) => (value: unknown) => typeof value === "string" && values.includes(value);
const count = (value: unknown) => Number.isInteger(value) && (value as number) >= 0;
const measure = (value: unknown) => value === null || (typeof value === "number" && Number.isFinite(value) && value >= 0);
const share = (value: unknown) => typeof value === "number" && value >= 0 && value <= 1;
const kinds = /^(casual|coding|writing|analysis|other|kind_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/;
/** The value each field of a summary may hold: closed values, ids, timestamps and typed measurements. Anything else, at any depth, fails. */
const values: Record<string, (value: unknown) => boolean> = {
  event_id: text(uuid),
  timestamp: text(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/),
  session_id: text(uuid),
  conversation_id: text(uuid),
  distinct_id: text(uuid),
  token: (value) => value === "phc_browser_test_key",
  contracts_version: (value) => value === 1,
  layout_version: (value) => Number.isInteger(value) && (value as number) >= 1,
  registry_version: (value) => Number.isInteger(value) && (value as number) >= 1,
  device_class: oneOf("desktop", "tablet"),
  input_type: oneOf("mouse", "touch", "pen", "none"),
  local_hour_bucket: oneOf("night", "morning", "afternoon", "evening"),
  day_type: oneOf("weekday", "weekend"),
  kinds: (value) => Array.isArray(value) && new Set(value).size === value.length && value.every((item) => typeof item === "string" && kinds.test(item)),
  duration: measure, active_time: measure, turns: count,
  "typing.composing_time": measure, "typing.mean_key_gap": measure, "typing.key_gap_spread": measure, "typing.backspace_rate": (value) => value === null || share(value),
  "typing.burst_count": count, "typing.pause_count": count,
  "reading.time_on_answer": measure, "reading.time_before_next_action": measure, "reading.furthest_point": share, "reading.scroll_backs": count,
  "pointer.distance_travelled": count, "pointer.hesitations": count, "pointer.misses_on_small_targets": count,
};

/** What may cross the wire: exactly these keys, nested groups included, and a valid value in each. */
function expectOnlyAllowed(properties: Record<string, unknown>, name: string, own: Record<string, string[]>, optional: string[] = []) {
  const keys = (value: unknown) => Object.keys(value as object).sort();
  const top = Object.keys(own).concat(shared).filter((key) => !(optional.includes(key) && !(key in properties))).sort();
  expect(keys(properties)).toEqual(top);
  for (const [group, allowed] of Object.entries(own)) if (allowed.length) expect(keys(properties[group])).toEqual(allowed);
  expect(properties.name).toBe(name);
  // The generated event validator checks the contract, wire types included. The two fields the SDK adds are not part of it.
  const { distinct_id: _distinct, token: _token, ...contract } = properties;
  expect((validateEvent as (event: unknown) => boolean)(contract), "the contract validator rejects the summary").toBe(true);
  const leaves = (value: unknown, path: string): [string, unknown][] => value !== null && typeof value === "object" && !Array.isArray(value)
    ? Object.entries(value).flatMap(([key, inner]) => leaves(inner, path ? `${path}.${key}` : key))
    : [[path, value]];
  for (const [path, value] of leaves(properties, "")) {
    if (path !== "name") expect(values[path]?.(value), `${path}: ${JSON.stringify(value)}`).toBe(true);
  }
}
const turnKeys = (extra: string[] = []) => ({ typing, reading: ["furthest_point", "scroll_backs", "time_before_next_action", "time_on_answer"], pointer: ["distance_travelled", "hesitations", "misses_on_small_targets"], ...Object.fromEntries(extra.map((key) => [key, []])) });
const sessionKeys = { typing, duration: [], active_time: [], turns: [], kinds: [], local_hour_bucket: [], day_type: [] };

async function stubConversations(page: Page) {
  await page.route("**/api/conversations", (route) => route.fulfill({ json: [
    { id: first, title: "First conversation" }, { id: second, title: "Second conversation" },
  ] }));
  await page.route("**/api/conversations/*", (route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-1);
    return route.fulfill({ json: { id, title: id === first ? "First conversation" : "Second conversation", messages: [] } });
  });
  await page.route("**/api/quota", (route) => route.fulfill({ json: { state: "unknown", windows: [], resets_at: null } }));
}

async function stubChat(page: Page, answer: string) {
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
}

test("real typing, reading and clicks become turn and session summaries with only the allowed keys and no content", async ({ context, page }) => {
  const prompt = "Zebra quartz private prompt";
  const answer = "Zebra quartz private answer.";
  const events = await watchEvents(context);
  await page.clock.install();
  await stubChat(page, answer);
  await page.goto("/chat.html");
  await expect(page.getByRole("heading", { name: "First conversation" })).toBeVisible();
  await page.getByRole("textbox", { name: "Message" }).click();
  await page.keyboard.type(prompt, { delay: 20 });
  await page.keyboard.press("Backspace");
  await page.keyboard.press("Enter");
  await expect(page.getByText(answer)).toBeVisible();
  await expect.poll(() => named(events, "answer_shown")).toHaveLength(1);
  await page.mouse.move(40, 40);
  await page.mouse.move(240, 340);
  await page.getByRole("button", { name: /Second conversation/ }).click();
  await expect.poll(() => named(events, "turn_summary")).toHaveLength(1);
  const [turn] = named(events, "turn_summary");
  expect(turn.properties).toMatchObject({
    conversation_id: first,
    typing: { backspace_rate: expect.closeTo(1 / (prompt.length + 1), 3), pause_count: 0 },
    reading: { scroll_backs: 0 },
  });
  expect((turn.properties.typing as { burst_count: number }).burst_count).toBeGreaterThan(0);
  expect((turn.properties.pointer as { distance_travelled: number }).distance_travelled).toBeGreaterThan(200);
  expectOnlyAllowed(turn.properties, "turn_summary", turnKeys(["conversation_id"]));

  await page.clock.fastForward("31:00");
  await expect.poll(() => named(events, "session_summary")).toHaveLength(1);
  const [session] = named(events, "session_summary");
  expect(session.properties).toMatchObject({ turns: 1, kinds: [], typing: { burst_count: (turn.properties.typing as { burst_count: number }).burst_count } });
  expectOnlyAllowed(session.properties, "session_summary", sessionKeys);
  for (const privateText of ["Zebra", "quartz", prompt, answer]) expect(JSON.stringify(events)).not.toContain(privateText);
});

test("a temporary chat sends no action or summary and measures nothing, across idle and a reload; ordinary chats still send both", async ({ context, page }) => {
  const events = await watchEvents(context);
  await page.clock.install();
  await stubChat(page, "An ordinary answer.");
  await page.route(`**/api/conversations/${temporary}`, (route) => route.request().method() === "DELETE" ? route.fulfill({ status: 204 }) : route.fallback());
  await page.route("**/api/conversations", (route) => route.request().method() === "POST"
    ? route.fulfill({ json: { id: temporary, title: "New chat", temporary: true } })
    : route.fallback());
  const send = async (text: string) => {
    await page.getByRole("textbox", { name: "Message" }).click();
    await page.keyboard.type(text, { delay: 20 });
    await page.keyboard.press("Enter");
    await expect(page.getByText("An ordinary answer.").last()).toBeVisible();
  };
  await page.goto("/chat.html");
  await expect(page.getByRole("heading", { name: "First conversation" })).toBeVisible();
  await send("Ordinary one");
  await expect.poll(() => named(events, "answer_shown")).toHaveLength(1);
  // Entering the temporary chat is the first action after the answer, so it ends the ordinary turn.
  await page.getByRole("button", { name: "Temporary chat" }).click();
  await expect(page.getByRole("heading", { name: "Temporary chat" })).toBeVisible();
  await expect.poll(() => named(events, "turn_summary")).toHaveLength(1);
  await expect.poll(() => named(events, "conversation_ended")).toHaveLength(1);
  const before = events.length;
  // What the page has measured for the session: the temporary chat must not change it.
  const measured = () => page.evaluate(() => [localStorage, sessionStorage].flatMap((store) => Object.keys(store).filter((key) => key.startsWith("implicity.session.record.")).map((key) => JSON.parse(store.getItem(key)!).summary ?? null)));
  const measuredBefore = await measured();
  expect(measuredBefore.some((summary) => summary?.typing.keys > 0)).toBe(true);
  // Typing, sending, reading, moving and clicking inside it, and then a long idle.
  await send("Temporary private words");
  await page.mouse.move(40, 40);
  await page.mouse.move(300, 400);
  await page.mouse.click(300, 400);
  await page.clock.fastForward("31:00");
  await page.waitForTimeout(500);
  expect(events.slice(before).map(({ event }) => event)).toEqual([]);
  expect(await measured()).toEqual(measuredBefore);
  // A reload from inside it leaves it and sends nothing for it.
  await page.reload();
  await expect(page.getByRole("heading", { name: "First conversation" })).toBeVisible();
  await expect.poll(() => named(events, "conversation_started")).toHaveLength(2);
  expect(events.some(({ properties }) => properties.conversation_id === temporary)).toBe(false);
  // Ordinary chats still make both summaries, counting only the ordinary turns.
  await send("Ordinary two");
  await page.getByRole("button", { name: /Second conversation/ }).click();
  await expect.poll(() => named(events, "turn_summary")).toHaveLength(2);
  await page.clock.fastForward("31:00");
  const turns = () => named(events, "session_summary").reduce((total, { properties }) => total + (properties.turns as number), 0);
  await expect.poll(turns).toBe(2);
  expect(named(events, "message_sent")).toHaveLength(2);
  expect(named(events, "turn_summary").every(({ properties }) => properties.conversation_id === first)).toBe(true);
  expect(JSON.stringify(events)).not.toContain("Temporary private words");
  expect(events.some(({ properties }) => properties.conversation_id === temporary)).toBe(false);
});

// The reading fixture is a 3,000 px answer in a 400 px scroll container, with 2,000 px of room after it.
async function read(page: Page, context: BrowserContext, query = "") {
  const events = await watchEvents(context);
  await page.clock.install();
  await page.goto(`/tests/browser/reading-fixture.html${query}`);
  const list = page.getByTestId("list");
  // Resolves once the browser has delivered the scroll event: several scrolls in one frame make one event.
  const scroll = (top: number) => list.evaluate((node, value) => new Promise<void>((resolve) => {
    node.addEventListener("scroll", () => resolve(), { once: true });
    node.scrollTop = value;
  }), top);
  const furthestAt = (top: number) => (top + 400) / 3000;
  return { events, scroll, furthestAt, send: () => page.getByRole("button", { name: "Send" }).click(), answer: () => page.getByRole("button", { name: "Answer" }).click(), finish: async () => {
    await page.getByTestId("outside").click();
    await expect.poll(() => named(events, "turn_summary")).toHaveLength(1);
    return named(events, "turn_summary")[0].properties as unknown as { reading: { time_on_answer: number | null; furthest_point: number; scroll_backs: number; time_before_next_action: number } };
  } };
}

test("reading a tall answer moves progress with the scroll while the share in view stays the same, and counts time only while it covers the container", async ({ context, page }) => {
  const reading = await read(page, context);
  await reading.send();
  await reading.scroll(3200);
  await reading.answer();
  // Not on screen yet: the answer is above the visible part of the container.
  await page.clock.runFor(4000);
  await reading.scroll(0);
  await page.clock.runFor(3000);
  await reading.scroll(1000);
  await page.clock.runFor(2000);
  await reading.scroll(2200);
  await page.clock.runFor(1000);
  await reading.scroll(3200);
  await page.clock.runFor(4000);
  const { reading: result } = await reading.finish();
  expect(result.furthest_point).toBeCloseTo(reading.furthestAt(2200), 1);
  expect(result.time_on_answer).toBeGreaterThanOrEqual(6);
  expect(result.time_on_answer).toBeLessThan(7);
  expect(result.scroll_backs).toBe(1);
  expect(result.time_before_next_action).toBeGreaterThanOrEqual(14);
});

for (const [name, query] of [["an outer box", "?clipped"], ["an outer box with a thick border", "?clipped&bordered"], ...["block", "inline-block", "inline-flex"].map((display) => [`a ${display} box with a thick border`, `?clipped&bordered&display=${display}`])]) test(`an answer clipped by ${name} is not on screen however its own container is scrolled`, async ({ context, page }) => {
  const reading = await read(page, context, query);
  await reading.send();
  await reading.answer();
  await page.clock.runFor(4000);
  await reading.scroll(1000);
  await page.clock.runFor(4000);
  const { reading: result } = await reading.finish();
  expect(result.time_on_answer).toBeLessThan(1);
});

for (const wrapper of ["inline", "contents"]) test(`an ${wrapper} wrapper with overflow hidden clips nothing`, async ({ context, page }) => {
  const reading = await read(page, context, `?wrapper=${wrapper}`);
  await reading.send();
  await reading.answer();
  await page.clock.runFor(4000);
  const { reading: result } = await reading.finish();
  expect(result.time_on_answer).toBeGreaterThanOrEqual(4);
});

test("a stopped partial answer never ends its turn: a key or press waits, and the next message sends it once with nothing read", async ({ context, page }) => {
  const events = await watchEvents(context);
  await page.clock.install();
  await stubConversations(page);
  // A stream that sends some text and then stays open until the person stops it.
  const server = createServer((_request, response) => {
    response.writeHead(200, { "content-type": "text/event-stream", "x-vercel-ai-ui-message-stream": "v1" });
    response.write([{ type: "start", messageId: "assistant" }, { type: "text-start", id: "text" }, { type: "text-delta", id: "text", delta: "Partial answer" }]
      .map((part) => `data: ${JSON.stringify(part)}\n\n`).join(""));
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
    await expect(page.getByText("Partial answer")).toBeVisible();
    await expect.poll(() => named(events, "generation_stopped")).toHaveLength(1);

    await page.clock.fastForward(1200);
    await page.keyboard.press("Shift");
    await page.mouse.click(300, 300);
    await page.clock.fastForward(5000);
    expect(named(events, "answer_shown")).toEqual([]);
    expect(named(events, "turn_summary")).toEqual([]);

    await page.getByRole("textbox", { name: "Message" }).fill("Another one");
    await page.getByRole("button", { name: "Submit" }).click();
    await expect.poll(() => named(events, "turn_summary")).toHaveLength(1);
    expect(named(events, "turn_summary")[0].properties).toMatchObject({ reading: { time_on_answer: null, furthest_point: 0, scroll_backs: 0, time_before_next_action: null } });

    await page.clock.fastForward("31:00");
    await expect.poll(() => named(events, "session_summary")).toHaveLength(1);
    expect(named(events, "turn_summary")).toHaveLength(2);
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
  }
});
