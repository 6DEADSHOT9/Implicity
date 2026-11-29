import { expect, test } from "@playwright/test";

// Stage 1 check 4 (docs/stage-1-spec.md): behaviour events appear in PostHog with no message content (rule 2:
// no message text, file names or which keys were pressed). This uses the stack's own PostHog, not a stand-in.
const posthog = process.env.ACCEPTANCE_POSTHOG_URL!;
const project = process.env.ACCEPTANCE_POSTHOG_PROJECT!;
const key = process.env.ACCEPTANCE_POSTHOG_KEY!;

// Words nobody types by accident, so finding one in an event proves what was typed got through. Ids are hex, so no digits alone.
const typed = "zebra-quartz-7741";

// PostHog's browser SDK drops events from a browser that looks automated, so this one must not.
test.use({ userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36" });
test.beforeEach(({ context }) => context.addInitScript(() => {
  Object.defineProperty(navigator, "webdriver", { get: () => false });
  Object.defineProperty(navigator, "userAgentData", { get: () => undefined });
}));

test("a real chat sends closed events to the stack's PostHog and none holds what was typed", async ({ page, request }) => {
  test.setTimeout(240_000);
  expect(posthog && project && key, "ACCEPTANCE_POSTHOG_URL, _PROJECT and _KEY name the stack's PostHog").toBeTruthy();
  const since = new Date(Date.now() - 60_000).toISOString().slice(0, 19).replace("T", " ");

  await page.goto("/chat.html");
  const welcome = page.getByRole("heading", { name: "Welcome to Implicity" });
  const newChat = page.getByRole("button", { name: "New chat", exact: true }).first();
  await expect(welcome.or(newChat)).toBeVisible();
  if (await welcome.isVisible()) {
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("button", { name: "Start" }).click();
  }
  await newChat.click();
  await expect(page.getByRole("heading", { name: "New chat", level: 1 })).toBeVisible();

  const input = page.getByRole("textbox", { name: "Message" });
  // The composer is replaced once while the new chat loads, which drops anything typed before then.
  await expect(async () => {
    await input.fill("");
    await input.pressSequentially(`Remember ${typed}`);
    await expect(input).toHaveValue(`Remember ${typed}`, { timeout: 1000 });
  }).toPass();
  await expect(input).toHaveValue(`Remember ${typed}`);
  const chatRequest = page.waitForRequest((request) => new URL(request.url()).pathname === "/api/chat");
  await page.getByRole("button", { name: "Submit" }).click();
  await chatRequest;
  // The turn ends with an answer, or with an error when Hermes is signed out; events are sent either way.
  const reply = page.getByRole("article", { name: "Message" }).or(page.getByRole("alert"));
  await expect(reply.first()).toBeVisible({ timeout: 120_000 });
  const shown = await page.getByRole("article", { name: "Message" }).allInnerTexts();

  type Captured = { event: string; properties: Record<string, unknown> };
  let events: Captured[] = [];
  await expect.poll(async () => {
    const response = await request.post(`${posthog}/api/projects/${project}/query/`, {
      headers: { Authorization: `Bearer ${key}` },
      data: { query: { kind: "HogQLQuery", query: `SELECT event, properties FROM events WHERE timestamp >= toDateTime('${since}') AND ${Date.now()} > 0 ORDER BY timestamp` } },
    });
    expect(response.ok(), await response.text()).toBe(true);
    const { results } = await response.json() as { results: [string, string | Record<string, unknown>][] };
    events = results.map(([event, properties]) => ({ event, properties: typeof properties === "string" ? JSON.parse(properties) : properties }));
    return ["session_started", "conversation_started", "message_sent"].every((name) => events.some((entry) => entry.event === name));
  }, { timeout: 150_000, intervals: [2000, 5000] }).toBe(true);

  console.log(`PostHog holds ${events.length} events: ${[...new Set(events.map((entry) => entry.event))].join(", ")}`);
  const everything = JSON.stringify(events);
  for (const secret of [typed, "zebra", "quartz", ...shown.filter((text) => text.length > 3)]) {
    expect(everything, `an event holds "${secret}"`).not.toContain(secret);
  }
  // Only Implicity's own closed events are sent: no autocapture, page views or recordings.
  expect(events.map((entry) => entry.event).filter((name) => !/^[a-z]+(_[a-z]+)*$/.test(name))).toEqual([]);
  const sent = events.find((entry) => entry.event === "message_sent")!;
  expect(sent.properties).toMatchObject({ length_bucket: expect.any(String), attachment_count: 0 });
});
