// @vitest-environment jsdom
import { act, render, screen } from "@testing-library/react";
import posthog from "posthog-js";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import actions from "../../../contracts/actions.json" with { type: "json" };
import { BrowserCaptureProvider, useCapture, type CaptureRegistry } from "./capture";

vi.mock("posthog-js", () => ({ default: { init: vi.fn(), capture: vi.fn() } }));

const registry: CaptureRegistry = { version: 7, entries: new Map() };
const idle = actions.session_idle_milliseconds;
/** An event as the SDK received it. The statistics are only read on the summaries that carry them. */
type Sent = { name: string; session_id: string; timestamp: string; turns: number; kinds: string[]; typing: Record<string, number | null>; reading: Record<string, number | null>; pointer: Record<string, number> };

function Probe() {
  const { emit } = useCapture<"message_sent" | "answer_shown">();
  return <>
    <textarea data-signal="typing" aria-label="Message" />
    <button onClick={() => emit("message_sent", { length_bucket: "short", attachment_count: 0 })}>Send</button>
    <button onClick={() => emit("answer_shown", { length_bucket: "short", has_code: false, has_table: false, has_reasoning: false })}>Answer</button>
    <div data-slot="answer-content" style={{ height: 400 }}>An answer</div>
  </>;
}

async function sent(): Promise<Sent[]> {
  await act(async () => {
    await vi.dynamicImportSettled();
    for (let tick = 0; tick < 5; tick += 1) await Promise.resolve();
  });
  return vi.mocked(posthog.capture).mock.calls.map(([name, properties]) => ({ name, ...(properties as object) }) as Sent);
}
const named = (events: Sent[], name: string) => events.filter((event) => event.name === name);

function mount(props: Partial<Parameters<typeof BrowserCaptureProvider>[0]> = {}) {
  return render(<BrowserCaptureProvider registry={registry} {...props}><Probe /></BrowserCaptureProvider>);
}
const wait = (milliseconds: number) => vi.setSystemTime(Date.now() + milliseconds);
const field = () => screen.getByLabelText("Message");
const press = (name: string) => act(() => { screen.getByRole("button", { name }).click(); });

/** Records which parts of an input event the page reads: a key identity or text must never be among them. */
const reads: string[] = [];
function keystroke(inputType: string, gap = 0, target: Element = field()) {
  wait(gap);
  const down = new KeyboardEvent("keydown", { bubbles: true });
  const input = new InputEvent("input", { bubbles: true, inputType });
  for (const [event, names] of [[down, ["key", "code", "keyCode"]], [input, ["data"]]] as const) {
    for (const name of names) Object.defineProperty(event, name, { get() { reads.push(name); return "q"; } });
  }
  act(() => { target.dispatchEvent(down); target.dispatchEvent(input); });
}
const insert = (gap?: number) => keystroke("insertText", gap);
const remove = (gap?: number) => keystroke("deleteContentBackward", gap);

function pointer(type: string, target: Element, x = 0, y = 0, pointerType = "mouse") {
  const event = new MouseEvent(type, { bubbles: true, clientX: x, clientY: y });
  Object.defineProperty(event, "pointerType", { value: pointerType });
  act(() => { target.dispatchEvent(event); });
}

type Entry = Partial<IntersectionObserverEntry>;
const observers: { callback: IntersectionObserverCallback; targets: Element[] }[] = [];
function intersect(target: Element, entry: { ratio: number; visibleBottom: number; top?: number; height?: number }) {
  const { ratio, visibleBottom, top = 0, height = 400 } = entry;
  const detail = { target, intersectionRatio: ratio, isIntersecting: ratio > 0, boundingClientRect: { top, height, bottom: top + height }, intersectionRect: { top, bottom: visibleBottom, height: visibleBottom - top }, rootBounds: { height: 800 } } as unknown as Entry;
  act(() => { for (const observer of observers) if (observer.targets.includes(target)) observer.callback([detail as IntersectionObserverEntry], {} as IntersectionObserver); });
}
function scrollTo(target: Element, top: number) {
  Object.defineProperty(target, "scrollTop", { value: top, configurable: true });
  act(() => { target.dispatchEvent(new Event("scroll", { bubbles: false })); });
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
  vi.setSystemTime(new Date(2026, 10, 28, 9, 0, 0));
  vi.stubEnv("VITE_POSTHOG_API_KEY", "test-project-token");
  vi.stubEnv("VITE_POSTHOG_HOST", "http://posthog.test");
  vi.mocked(posthog.capture).mockClear();
  sessionStorage.clear();
  localStorage.clear();
  reads.length = 0;
  observers.length = 0;
  vi.stubGlobal("IntersectionObserver", class {
    callback: IntersectionObserverCallback;
    targets: Element[] = [];
    constructor(callback: IntersectionObserverCallback) { this.callback = callback; observers.push(this); }
    observe(target: Element) { this.targets.push(target); }
    unobserve() {}
    disconnect() { this.targets = []; }
    takeRecords() { return []; }
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("what never leaves the page", () => {
  it("sends no key, key identity or text from a typed message, and never reads them", async () => {
    mount();
    // Outside React's root, so nothing but our own listeners can read this field's value.
    const typing = document.createElement("textarea");
    typing.dataset.signal = "typing";
    document.body.append(typing);
    const canary = "hunter2-canary";
    let valueReads = 0;
    Object.defineProperty(typing, "value", { get() { valueReads += 1; return canary; }, set() {} });
    for (let index = 0; index < 5; index += 1) keystroke("insertText", index === 3 ? 3000 : 100, typing);
    keystroke("deleteContentBackward", 100, typing);
    typing.remove();
    press("Send");
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    act(() => { vi.advanceTimersByTime(idle); });
    const events = await sent();
    expect(named(events, "turn_summary")).toHaveLength(1);
    expect(named(events, "session_summary")).toHaveLength(1);
    expect(reads).toEqual([]);
    expect(valueReads).toBe(0);
    const wire = JSON.stringify(events);
    expect(wire).not.toContain(canary);
    expect(wire).not.toMatch(/"(key|keys|code|data|text|value|inputType|key_identities)"/);
    expect(Object.keys(named(events, "turn_summary")[0].typing).sort()).toEqual(["backspace_rate", "burst_count", "composing_time", "key_gap_spread", "mean_key_gap", "pause_count"]);
  });

  it("sends no summary at all in a temporary chat", async () => {
    mount({ temporary: true });
    insert();
    insert(100);
    press("Send");
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    act(() => { vi.advanceTimersByTime(idle); });
    expect(await sent()).toEqual([]);
    expect(localStorage.length).toBe(0);
  });
});

describe("typing statistics", () => {
  it("measures gaps, bursts, pauses, composing time and backspace rate in seconds", async () => {
    mount();
    insert(); insert(100); insert(200); insert(3000); insert(100); remove(400);
    press("Send");
    const turn = named(await sent(), "turn_summary");
    expect(turn).toEqual([]);
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    const [summary] = named(await sent(), "turn_summary");
    expect(summary.typing).toMatchObject({ composing_time: 3.8, mean_key_gap: 0.2, burst_count: 2, pause_count: 1, backspace_rate: 0.167 });
    expect(summary.typing.key_gap_spread).toBeCloseTo(0.122, 3);
  });

  it("gives null for durations, rates and means with no sample, and 0 for counts with nothing observed", async () => {
    mount();
    press("Send");
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    const [summary] = named(await sent(), "turn_summary");
    expect(summary.typing).toEqual({ composing_time: null, mean_key_gap: null, key_gap_spread: null, burst_count: 0, pause_count: 0, backspace_rate: null });
    expect(summary.reading).toEqual({ time_on_answer: null, furthest_point: 0, scroll_backs: 0, time_before_next_action: expect.any(Number) });
    expect(summary.pointer).toEqual({ distance_travelled: 0, hesitations: 0, misses_on_small_targets: 0 });
  });

  it("gives one keystroke a composing time of 0 and no gap statistics", async () => {
    mount();
    insert();
    press("Send");
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    const [summary] = named(await sent(), "turn_summary");
    expect(summary.typing).toEqual({ composing_time: 0, mean_key_gap: null, key_gap_spread: null, burst_count: 0, pause_count: 0, backspace_rate: 0 });
  });

  it("does not count a paste, cut or composition update as a keystroke", async () => {
    mount();
    for (const inputType of ["insertFromPaste", "deleteByCut", "insertCompositionText", "historyUndo"]) keystroke(inputType, 100);
    press("Send");
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    expect(named(await sent(), "turn_summary")[0].typing.composing_time).toBeNull();
  });

  it("keeps each message's typing apart and pools the session's", async () => {
    mount();
    insert(); insert(100); insert(100);
    press("Send");
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    wait(5000);
    insert(); remove(300); remove(300);
    press("Send");
    act(() => { vi.advanceTimersByTime(idle); });
    const events = await sent();
    const [first, second] = named(events, "turn_summary");
    expect(first.typing).toMatchObject({ composing_time: 0.2, burst_count: 1, backspace_rate: 0 });
    expect(second.typing).toMatchObject({ composing_time: 0.6, burst_count: 1, backspace_rate: 0.667 });
    const [session] = named(events, "session_summary");
    expect(session.typing).toMatchObject({ composing_time: 0.8, burst_count: 2, pause_count: 0, backspace_rate: 0.333 });
    expect(session.turns).toBe(2);
  });
});

describe("reading statistics", () => {
  it("measures time on the answer, furthest point, scroll-backs and the wait before the next action", async () => {
    mount();
    const answer = document.querySelector('[data-slot="answer-content"]')!;
    press("Send");
    press("Answer");
    intersect(answer, { ratio: 0.5, visibleBottom: 200 });
    wait(4000);
    intersect(answer, { ratio: 1, visibleBottom: 400 });
    wait(2000);
    const list = document.createElement("div");
    document.body.append(list);
    scrollTo(list, 400);
    scrollTo(list, 250);
    scrollTo(list, 100);
    scrollTo(list, 300);
    scrollTo(list, 290);
    scrollTo(list, 100);
    intersect(answer, { ratio: 0, visibleBottom: 0 });
    wait(3000);
    press("Send");
    const [summary] = named(await sent(), "turn_summary");
    expect(summary.reading).toEqual({ time_on_answer: 6, furthest_point: 1, scroll_backs: 2, time_before_next_action: 9 });
    list.remove();
  });

  it("does not count time while the page is hidden", async () => {
    mount();
    const answer = document.querySelector('[data-slot="answer-content"]')!;
    press("Send");
    press("Answer");
    intersect(answer, { ratio: 1, visibleBottom: 400 });
    wait(2000);
    Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
    act(() => { document.dispatchEvent(new Event("visibilitychange")); });
    wait(5000);
    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
    act(() => { document.dispatchEvent(new Event("visibilitychange")); });
    wait(1000);
    press("Send");
    expect(named(await sent(), "turn_summary")[0].reading.time_on_answer).toBe(3);
  });

  it("counts a tall answer as on screen when it covers half of the screen", async () => {
    mount();
    const answer = document.querySelector('[data-slot="answer-content"]')!;
    press("Send");
    press("Answer");
    intersect(answer, { ratio: 0.2, top: 0, height: 4000, visibleBottom: 800 });
    wait(3000);
    press("Send");
    expect(named(await sent(), "turn_summary")[0].reading).toMatchObject({ time_on_answer: 3, furthest_point: 0.2 });
  });
});

describe("pointer statistics", () => {
  it("sums the distance a mouse or pen travels and ignores touch drags", async () => {
    mount();
    press("Send");
    press("Answer");
    pointer("pointermove", document.body, 0, 0);
    pointer("pointermove", document.body, 30, 40);
    pointer("pointermove", document.body, 30, 140, "pen");
    pointer("pointermove", document.body, 500, 500, "touch");
    press("Send");
    expect(named(await sent(), "turn_summary")[0].pointer.distance_travelled).toBe(150);
  });

  it("counts a click after the pointer rested a second on the control as a hesitation", async () => {
    mount();
    const send = screen.getByRole("button", { name: "Send" });
    pointer("pointermove", send, 5, 5);
    wait(1200);
    pointer("pointerdown", send, 5, 5);
    pointer("pointermove", send, 6, 6);
    wait(300);
    pointer("pointerdown", send, 6, 6);
    press("Send");
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    expect(named(await sent(), "turn_summary")[0].pointer.hesitations).toBe(1);
  });

  it("counts a press just outside a small control as a miss, and one inside or far away as none", async () => {
    mount();
    const small = document.createElement("button");
    small.getBoundingClientRect = () => ({ left: 100, top: 100, right: 110, bottom: 110, width: 10, height: 10 }) as DOMRect;
    document.body.append(small);
    pointer("pointerdown", document.body, 96, 105);
    pointer("pointerdown", small, 105, 105);
    pointer("pointerdown", document.body, 300, 300);
    press("Send");
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    expect(named(await sent(), "turn_summary")[0].pointer.misses_on_small_targets).toBe(1);
    small.remove();
  });
});

describe("when summaries are sent", () => {
  it("sends a turn summary at the first action after the answer, once, with its conversation", async () => {
    mount({ conversationId: "3f1c2d4e-5a6b-4c7d-8e9f-0a1b2c3d4e5f" });
    insert();
    press("Send");
    expect(named(await sent(), "turn_summary")).toEqual([]);
    press("Answer");
    expect(named(await sent(), "turn_summary")).toEqual([]);
    wait(1500);
    press("Send");
    const [summary] = named(await sent(), "turn_summary");
    expect(summary).toMatchObject({ conversation_id: "3f1c2d4e-5a6b-4c7d-8e9f-0a1b2c3d4e5f", reading: { time_before_next_action: 1.5 } });
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    expect(named(await sent(), "turn_summary")).toHaveLength(2);
  });

  it("lets the first action after a reload end the turn that was being read", async () => {
    const first = mount();
    press("Send");
    press("Answer");
    first.unmount();
    mount();
    wait(2000);
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    expect(named(await sent(), "turn_summary")[0].reading.time_before_next_action).toBe(2);
  });

  it("sends the turn that never got an answer when the next message goes out", async () => {
    mount();
    insert();
    press("Send");
    insert(100);
    press("Send");
    const [summary] = named(await sent(), "turn_summary");
    expect(summary.reading).toEqual({ time_on_answer: null, furthest_point: 0, scroll_backs: 0, time_before_next_action: null });
  });

  it("sends the session summary with its end, with distinct known kinds, and the pending turn first", async () => {
    const view = mount({ kind: "coding" });
    insert(); insert(100);
    press("Send");
    press("Answer");
    view.rerender(<BrowserCaptureProvider registry={registry} kind="writing"><Probe /></BrowserCaptureProvider>);
    wait(2000);
    press("Send");
    view.rerender(<BrowserCaptureProvider registry={registry} kind="coding"><Probe /></BrowserCaptureProvider>);
    press("Send");
    act(() => { vi.advanceTimersByTime(idle); });
    const events = await sent();
    expect(events.map(({ name }) => name).filter((name) => name.endsWith("_summary") || name === "session_ended")).toEqual(["turn_summary", "turn_summary", "session_ended", "turn_summary", "session_summary"]);
    const [session] = named(events, "session_summary");
    expect(session.kinds.sort()).toEqual(["coding", "writing"]);
    expect(session).toMatchObject({ turns: 3, local_hour_bucket: "morning", day_type: "weekend" });
    expect(session).not.toHaveProperty("conversation_id");
    expect(session).not.toHaveProperty("kind");
    expect(events.findIndex(({ name }) => name === "session_ended")).toBeLessThan(events.findIndex(({ name }) => name === "session_summary"));
  });

  it("gives a session nothing touched no active time and no typing sample", async () => {
    mount();
    act(() => { vi.advanceTimersByTime(idle); });
    const [empty] = named(await sent(), "session_summary");
    expect(empty).toMatchObject({ duration: 0, active_time: null, turns: 0, kinds: [] });
    expect(empty.typing).toEqual({ composing_time: null, mean_key_gap: null, key_gap_spread: null, burst_count: 0, pause_count: 0, backspace_rate: null });
  });

  it("reports a session's duration to its last input and its active time, each gap capped", async () => {
    mount();
    insert(); insert(100); insert(200); insert(3000); insert(100); remove(400);
    wait(120000);
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    act(() => { vi.advanceTimersByTime(idle); });
    const [session] = named(await sent(), "session_summary");
    expect(session).toMatchObject({ duration: 123.8, active_time: 33.8 });
  });

  it("sends a closed tab's pending turn and its session summary when a later load finds the session idle", async () => {
    const first = mount();
    insert(); insert(100);
    press("Send");
    press("Answer");
    first.unmount();
    expect(named(await sent(), "session_summary")).toEqual([]);
    wait(idle + 60000);
    mount();
    const events = await sent();
    const [turn] = named(events, "turn_summary");
    const [session] = named(events, "session_summary");
    const [ended] = named(events, "session_ended");
    expect(turn).toMatchObject({ session_id: ended.session_id, typing: { composing_time: 0.1 }, reading: { time_before_next_action: null } });
    expect(session).toMatchObject({ session_id: ended.session_id, turns: 1, timestamp: ended.timestamp });
    expect(events.filter(({ name }) => name === "session_summary")).toHaveLength(1);
  });

  it("sends a session's summary only once however many pages find it idle", async () => {
    const first = mount();
    insert();
    press("Send");
    first.unmount();
    wait(idle + 1000);
    mount();
    mount();
    expect(named(await sent(), "session_summary")).toHaveLength(1);
  });
});
