// @vitest-environment jsdom
import { act, render, screen } from "@testing-library/react";
import posthog from "posthog-js";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import actions from "../../../contracts/actions.json" with { type: "json" };
import { BrowserCaptureProvider, useCapture, type CaptureRegistry } from "./capture";
import { SESSION_RECORD_PREFIX, TAB_SESSION_KEY } from "./capture-session";

vi.mock("posthog-js", () => ({ default: { init: vi.fn(), capture: vi.fn() } }));

const registry: CaptureRegistry = { version: 7, entries: new Map() };
const idle = actions.session_idle_milliseconds;
/** An event as the SDK received it. The statistics are only read on the summaries that carry them. */
type Sent = { name: string; session_id: string; input_type: string; timestamp: string; turns: number; kinds: string[]; typing: Record<string, number | null>; reading: Record<string, number | null>; pointer: Record<string, number> };

function Probe() {
  const { emit } = useCapture<"message_sent" | "answer_shown" | "generation_stopped" | "answer_regenerated">();
  return <>
    <textarea data-signal="typing" aria-label="Message" />
    <button onClick={() => emit("message_sent", { length_bucket: "short", attachment_count: 0 })}>Send</button>
    <button onClick={() => emit("answer_shown", { length_bucket: "short", has_code: false, has_table: false, has_reasoning: false })}>Answer</button>
    <button onClick={() => emit("generation_stopped", { seconds_since_answer: 0 })}>Stop</button>
    <button onClick={() => emit("answer_regenerated", { seconds_since_answer: 0 })}>Regenerate</button>
    <div data-testid="scroller" style={{ overflowY: "auto" }}><div data-slot="answer-content">An answer</div></div>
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

/** Elements a test adds to the page outside React, removed after it even if it fails. */
const strays: Element[] = [];
const addStray = (element: Element) => { strays.push(element); document.body.append(element); };
const answerElement = () => document.querySelector('[data-slot="answer-content"]')!;
const box = (top: number, height: number, width = 600) => ({ top, bottom: top + height, left: 0, right: width, width, height, x: 0, y: top }) as DOMRect;
/** Puts an element at a place on the page; jsdom has no layout. */
function place(element: Element, top: number, height: number) {
  element.getBoundingClientRect = () => box(top, height);
  Object.defineProperty(element, "clientHeight", { value: height, configurable: true });
  Object.defineProperty(element, "clientWidth", { value: 600, configurable: true });
}
const scroller = () => screen.getByTestId("scroller");
/** The scroll container is 700 tall from the top of the page; the answer sits at `top` inside it. Layout changes are noticed on resize. */
function layout(top: number, height = 400) {
  place(scroller(), 0, 700);
  place(answerElement(), top, height);
  act(() => { window.dispatchEvent(new Event("resize")); });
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
});

afterEach(() => {
  for (const element of strays.splice(0)) element.remove();
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
});

describe("what never leaves the page", () => {
  it("sends no key, key identity or text from a typed message, and never reads them", async () => {
    mount();
    // Outside React's root, so nothing but our own listeners can read this field's value.
    const typing = document.createElement("textarea");
    typing.dataset.signal = "typing";
    addStray(typing);
    const canary = "hunter2-canary";
    let valueReads = 0;
    Object.defineProperty(typing, "value", { get() { valueReads += 1; return canary; }, set() {} });
    for (let index = 0; index < 5; index += 1) keystroke("insertText", index === 3 ? 3000 : 100, typing);
    keystroke("deleteContentBackward", 100, typing);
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
    // The answer is in the page but never on screen: a measured 0, not a missing sample.
    expect(summary.reading).toEqual({ time_on_answer: 0, furthest_point: 0, scroll_backs: 0, time_before_next_action: 0 });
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
    press("Send");
    layout(500);
    scrollTo(scroller(), 400);
    press("Answer");
    wait(4000);
    layout(300);
    wait(2000);
    scrollTo(scroller(), 250);
    scrollTo(scroller(), 100);
    scrollTo(scroller(), 300);
    scrollTo(scroller(), 290);
    scrollTo(scroller(), 100);
    layout(900);
    wait(3000);
    press("Send");
    const [summary] = named(await sent(), "turn_summary");
    expect(summary.reading).toEqual({ time_on_answer: 6, furthest_point: 1, scroll_backs: 2, time_before_next_action: 9 });
  });

  it("counts the first upward scroll from a position the answer was already scrolled to", async () => {
    mount();
    press("Send");
    layout(0);
    scrollTo(scroller(), 400);
    press("Answer");
    scrollTo(scroller(), 250);
    press("Send");
    expect(named(await sent(), "turn_summary")[0].reading.scroll_backs).toBe(1);
  });

  it("counts only scrolls of the answer's own container, and starts each turn's scroll run afresh", async () => {
    mount();
    const sidebar = document.createElement("div");
    sidebar.style.overflowY = "auto";
    addStray(sidebar);
    press("Send");
    layout(0);
    scrollTo(sidebar, 500);
    scrollTo(sidebar, 100);
    scrollTo(scroller(), 100);
    press("Answer");
    scrollTo(sidebar, 0);
    scrollTo(scroller(), 50);
    press("Send");
    press("Answer");
    scrollTo(scroller(), 40);
    wait(10);
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    const [first, second] = named(await sent(), "turn_summary");
    expect(first.reading.scroll_backs).toBe(0);
    expect(second.reading.scroll_backs).toBe(0);
  });

  it("counts a qualifying upward run in each turn, so one turn's run never carries into the next", async () => {
    mount();
    press("Send");
    layout(0);
    scrollTo(scroller(), 900);
    press("Answer");
    scrollTo(scroller(), 700);
    press("Send");
    press("Answer");
    scrollTo(scroller(), 500);
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    expect(named(await sent(), "turn_summary").map(({ reading }) => reading.scroll_backs)).toEqual([1, 1]);
  });

  it("does not count time while the page is hidden", async () => {
    mount();
    press("Send");
    layout(0);
    press("Answer");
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

  it("moves the furthest point with the scroll even while the share of the answer in view stays the same", async () => {
    mount();
    press("Send");
    layout(0, 4000);
    press("Answer");
    layout(-1300, 4000);
    press("Send");
    expect(named(await sent(), "turn_summary")[0].reading).toMatchObject({ furthest_point: 0.5 });
  });

  it("counts a tall answer as on screen while it covers half of its scroll container, and stops when it leaves", async () => {
    mount();
    press("Send");
    layout(0, 4000);
    press("Answer");
    wait(3000);
    layout(-3700, 4000);
    wait(5000);
    press("Send");
    expect(named(await sent(), "turn_summary")[0].reading).toMatchObject({ time_on_answer: 3 });
  });

  it("clips the answer by a clipping ancestor's client area, not its border box", async () => {
    mount();
    const outer = document.createElement("div");
    const answer = document.createElement("div");
    outer.style.overflowX = "hidden";
    outer.style.overflowY = "hidden";
    answer.dataset.slot = "answer-content";
    outer.append(answer);
    addStray(outer);
    // A 300 px border all round makes the border box 700 tall, but only the 100 px inside it clips.
    outer.getBoundingClientRect = () => box(0, 700);
    for (const [name, value] of [["clientHeight", 100], ["clientWidth", 600], ["clientTop", 300], ["clientLeft", 0]] as const) Object.defineProperty(outer, name, { value, configurable: true });
    place(answer, 300, 400);
    press("Send");
    press("Answer");
    wait(3000);
    press("Send");
    // Only the 100 px inside the border shows: a quarter of the answer, less than half of it, so no time.
    expect(named(await sent(), "turn_summary")[0].reading).toMatchObject({ time_on_answer: 0, furthest_point: 0.25 });
  });

  /** A wrapper with a 100 px client area (inside a 300 px border) around the answer: whether it clips depends on its display. */
  async function wrapped(display: string) {
    const outer = document.createElement("div");
    const answer = document.createElement("div");
    outer.style.overflowX = "hidden";
    outer.style.overflowY = "hidden";
    outer.style.display = display;
    answer.dataset.slot = "answer-content";
    outer.append(answer);
    addStray(outer);
    outer.getBoundingClientRect = () => box(0, 700);
    // An inline box has no client area in a browser: all four are 0.
    const clips = !/^(inline|contents)$/.test(display);
    for (const [name, value] of [["clientHeight", clips ? 100 : 0], ["clientWidth", clips ? 600 : 0], ["clientTop", clips ? 300 : 0], ["clientLeft", 0]] as const) Object.defineProperty(outer, name, { value, configurable: true });
    place(answer, 300, 400);
    press("Send");
    press("Answer");
    wait(3000);
    press("Send");
    return named(await sent(), "turn_summary")[0].reading;
  }

  it.each(["block", "inline-block", "inline-flex", "flex", "grid", "inline-grid"])("clips by a %s ancestor's client area", async (display) => {
    mount();
    expect(await wrapped(display)).toMatchObject({ time_on_answer: 0, furthest_point: 0.25 });
  });

  it.each(["inline", "contents"])("adds no clip for an %s wrapper, which has no box to clip with", async (display) => {
    mount();
    place(scroller(), 0, 700);
    // The wrapper sits outside everything, so with no phantom clip the answer is judged against the window alone.
    const reading = await wrapped(display);
    expect(reading.time_on_answer).toBe(3);
  });

  it("counts no progress or time for an answer that is in the viewport only while the page is hidden", async () => {
    mount();
    press("Send");
    layout(900);
    press("Answer");
    Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
    layout(0);
    wait(3000);
    layout(900);
    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
    act(() => { document.dispatchEvent(new Event("visibilitychange")); });
    press("Send");
    expect(named(await sent(), "turn_summary")[0].reading).toMatchObject({ time_on_answer: 0, furthest_point: 0 });
  });

  it("clips the answer by every scrolling ancestor, not only the nearest", async () => {
    mount();
    const outer = document.createElement("div");
    const inner = document.createElement("div");
    const answer = document.createElement("div");
    outer.style.overflowX = "hidden";
    outer.style.overflowY = "hidden";
    inner.style.overflowY = "auto";
    answer.dataset.slot = "answer-content";
    inner.append(answer);
    outer.append(inner);
    addStray(outer);
    place(outer, 0, 100);
    place(inner, 0, 700);
    place(answer, 0, 400);
    press("Send");
    press("Answer");
    wait(3000);
    press("Send");
    expect(named(await sent(), "turn_summary")[0].reading).toMatchObject({ time_on_answer: 0, furthest_point: 0.25 });
  });
});

describe("the wait before the next action", () => {
  const turn = async () => named(await sent(), "turn_summary")[0].reading;

  it("is null with no answer", async () => {
    mount();
    press("Send");
    wait(2000);
    press("Send");
    expect(await turn()).toMatchObject({ time_on_answer: null, time_before_next_action: null });
  });

  it("runs from the answer being shown even when the answer was never observed", async () => {
    mount();
    press("Send");
    answerElement().remove();
    press("Answer");
    wait(1500);
    press("Send");
    expect(await turn()).toEqual({ time_on_answer: null, furthest_point: 0, scroll_backs: 0, time_before_next_action: 1.5 });
  });

  it("runs from the answer being shown when the answer was observed", async () => {
    mount();
    press("Send");
    layout(0);
    press("Answer");
    wait(2500);
    press("Send");
    expect(await turn()).toMatchObject({ time_on_answer: 2.5, time_before_next_action: 2.5 });
  });

  it("is null when no action came before the session ended", async () => {
    mount();
    press("Send");
    press("Answer");
    wait(2000);
    act(() => { vi.advanceTimersByTime(idle); });
    expect(await turn()).toMatchObject({ time_before_next_action: null });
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
    addStray(small);
    pointer("pointerdown", document.body, 96, 105);
    pointer("pointerdown", small, 105, 105);
    pointer("pointerdown", document.body, 300, 300);
    press("Send");
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    expect(named(await sent(), "turn_summary")[0].pointer.misses_on_small_targets).toBe(1);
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

describe("a session that ends while the page still holds measurements", () => {
  const click = () => act(() => { window.dispatchEvent(new Event("click")); });

  it("reports the reading and pointer distance still buffered, through the end time", async () => {
    mount();
    press("Send");
    layout(0);
    press("Answer");
    pointer("pointermove", document.body, 0, 0);
    pointer("pointermove", document.body, 30, 40);
    wait(1500);
    click();
    wait(idle);
    act(() => { vi.advanceTimersByTime(idle); });
    const [turn] = named(await sent(), "turn_summary");
    expect(turn).toMatchObject({ reading: { time_on_answer: 1.5, time_before_next_action: null }, pointer: { distance_travelled: 50 } });
    expect(named(await sent(), "session_summary")).toHaveLength(1);
  });

  it("settles the ending session on the first input after a clock jump, and starts the next one clean", async () => {
    mount();
    press("Send");
    layout(0);
    press("Answer");
    pointer("pointermove", document.body, 0, 0);
    pointer("pointermove", document.body, 30, 40);
    wait(1500);
    click();
    wait(idle + 5000);
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    press("Send");
    press("Send");
    const events = await sent();
    const [old, fresh] = named(events, "turn_summary");
    expect(old).toMatchObject({ reading: { time_on_answer: 1.5 }, pointer: { distance_travelled: 50 } });
    expect(fresh.session_id).not.toBe(old.session_id);
    expect(fresh).toMatchObject({ reading: { time_on_answer: null, time_before_next_action: null }, pointer: { distance_travelled: 0, hesitations: 0 } });
    expect(named(events, "session_summary").map((summary) => summary.session_id)).toEqual([old.session_id]);
  });

  it("keeps the reading and distance of an ending session when the first input after idle rotates it while the end claim still waits for its Web Lock", async () => {
    const queue: (() => void)[] = [];
    const locks = { request: (_name: string, critical: () => void) => new Promise<void>((resolve) => { queue.push(() => { critical(); resolve(); }); }) };
    Object.defineProperty(navigator, "locks", { value: locks, configurable: true });
    try {
      mount();
      press("Send");
      layout(0);
      press("Answer");
      pointer("pointermove", document.body, 0, 0);
      pointer("pointermove", document.body, 30, 40);
      wait(1500);
      click();
      pointer("pointermove", document.body, 30, 140);
      wait(idle + 5000);
      act(() => { window.dispatchEvent(new Event("pointerdown")); });
      expect(queue.length).toBeGreaterThan(0);
      press("Send");
      press("Send");
      await act(async () => { for (const grant of queue.splice(0)) grant(); await Promise.resolve(); await Promise.resolve(); });
      const events = await sent();
      // The new session's unanswered turn is sent at once; the old session's waits for its lock.
      const [fresh, old] = named(events, "turn_summary");
      expect(old).toMatchObject({ reading: { time_on_answer: 1.5, time_before_next_action: null }, pointer: { distance_travelled: 150 } });
      expect(fresh.session_id).not.toBe(old.session_id);
      expect(fresh).toMatchObject({ reading: { time_on_answer: null }, pointer: { distance_travelled: 0 } });
      expect(named(events, "session_summary").map((summary) => summary.session_id)).toEqual([old.session_id]);
      expect(named(events, "session_ended")).toHaveLength(1);
    } finally {
      Reflect.deleteProperty(navigator, "locks");
    }
  });

  it("does not carry a live tab's reading into the next session when the timer ended the first", async () => {
    mount();
    press("Send");
    layout(0);
    press("Answer");
    act(() => { vi.advanceTimersByTime(idle); });
    // The first input after the timer ended the session is a scroll over the old answer; none of it belongs to the new session.
    scrollTo(scroller(), 50);
    wait(2000);
    press("Send");
    press("Send");
    const [old, fresh] = named(await sent(), "turn_summary");
    expect(fresh.session_id).not.toBe(old.session_id);
    expect(fresh.reading).toEqual({ time_on_answer: null, furthest_point: 0, scroll_backs: 0, time_before_next_action: null });
  });

  it("keeps the reading and distance a page had at pagehide when the session is ended later", async () => {
    const first = mount();
    press("Send");
    layout(0);
    press("Answer");
    pointer("pointermove", document.body, 0, 0);
    pointer("pointermove", document.body, 30, 40);
    wait(1000);
    const pagehide = new Event("pagehide") as PageTransitionEvent;
    Object.defineProperty(pagehide, "persisted", { value: false });
    act(() => { window.dispatchEvent(pagehide); });
    first.unmount();
    wait(idle + 60000);
    mount();
    const [turn] = named(await sent(), "turn_summary");
    expect(turn).toMatchObject({ reading: { time_on_answer: 1 }, pointer: { distance_travelled: 50 } });
  });
});

describe("a session begun before summaries existed", () => {
  const legacyId = "9b2c1f2e-4d3a-4b5c-8d6e-7f8091a2b3c4";
  function seedLegacy() {
    localStorage.setItem(SESSION_RECORD_PREFIX + legacyId, JSON.stringify({ id: legacyId, mode: "light", textScale: 3, localHourBucket: "morning", lastActivity: Date.now(), lastEvent: Date.now() }));
    sessionStorage.setItem(TAB_SESSION_KEY, JSON.stringify({ id: legacyId, released: true, started: true }));
  }

  it("measures and sends the turns made after the upgrade, on the session's own id", async () => {
    seedLegacy();
    mount();
    insert(); insert(100);
    press("Send");
    press("Answer");
    wait(1000);
    press("Send");
    const [turn] = named(await sent(), "turn_summary");
    expect(turn).toMatchObject({ session_id: legacyId, typing: { composing_time: 0.1 }, reading: { time_before_next_action: 1 } });
  });

  it("ends with session_ended and no session_summary, still sending the turn it was in", async () => {
    seedLegacy();
    mount();
    press("Send");
    act(() => { vi.advanceTimersByTime(idle); });
    const events = await sent();
    expect(named(events, "session_ended")).toHaveLength(1);
    expect(named(events, "session_summary")).toEqual([]);
    expect(named(events, "turn_summary")).toHaveLength(1);
  });
});

describe("a turn whose answer never finishes", () => {
  const stopped = async () => named(await sent(), "turn_summary");
  const nothingRead = { time_on_answer: null, furthest_point: 0, scroll_backs: 0, time_before_next_action: null };

  it("is not ended by a key or a press, and goes out at the next message with its reading null", async () => {
    mount();
    insert();
    press("Send");
    press("Stop");
    act(() => { window.dispatchEvent(new Event("keydown")); });
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    expect(await stopped()).toEqual([]);
    press("Send");
    const [summary, ...rest] = await stopped();
    expect(rest).toEqual([]);
    expect(summary.reading).toEqual(nothingRead);
  });

  it("goes out with the session's end, reading null, when the answer was stopped and nothing followed", async () => {
    mount();
    press("Send");
    press("Stop");
    act(() => { vi.advanceTimersByTime(idle); });
    const events = await sent();
    expect(named(events, "turn_summary").map(({ reading }) => reading)).toEqual([nothingRead]);
    expect(named(events, "session_summary")).toHaveLength(1);
  });
});

describe("a regenerated answer", () => {
  it("after a stopped answer belongs to the same turn, whose reading covers the new answer", async () => {
    mount();
    press("Send");
    press("Stop");
    press("Regenerate");
    layout(0);
    press("Answer");
    wait(2500);
    act(() => { window.dispatchEvent(new Event("keydown")); });
    const summaries = named(await sent(), "turn_summary");
    expect(summaries).toHaveLength(1);
    expect(summaries[0].reading).toMatchObject({ time_on_answer: 2.5, time_before_next_action: 2.5 });
  });

  it("after a finished answer, sends no second summary", async () => {
    mount();
    press("Send");
    layout(0);
    press("Answer");
    wait(1000);
    act(() => { screen.getByRole("button", { name: "Regenerate" }).dispatchEvent(new MouseEvent("pointerdown", { bubbles: true })); });
    press("Regenerate");
    press("Answer");
    wait(3000);
    act(() => { window.dispatchEvent(new Event("keydown")); });
    act(() => { vi.advanceTimersByTime(idle); });
    const summaries = named(await sent(), "turn_summary");
    expect(summaries).toHaveLength(1);
    expect(summaries[0].reading).toMatchObject({ time_before_next_action: 1 });
  });

  it("with no answer element keeps only the original answer's dwell", async () => {
    mount();
    press("Send");
    layout(0);
    press("Answer");
    wait(1000);
    answerElement().remove();
    press("Regenerate");
    press("Answer");
    wait(3000);
    press("Send");
    const summaries = named(await sent(), "turn_summary");
    expect(summaries).toHaveLength(1);
    expect(summaries[0].reading).toMatchObject({ time_on_answer: 1, time_before_next_action: 4 });
  });

  it("on screen adds its dwell to the original answer's, in the same turn", async () => {
    mount();
    press("Send");
    layout(0);
    press("Answer");
    wait(1000);
    const second = answerElement().cloneNode(true) as Element;
    answerElement().replaceWith(second);
    layout(0);
    press("Regenerate");
    press("Answer");
    wait(2000);
    press("Send");
    const summaries = named(await sent(), "turn_summary");
    expect(summaries).toHaveLength(1);
    expect(summaries[0].reading).toMatchObject({ time_on_answer: 3, time_before_next_action: 3 });
  });

  it("before any action reads whichever answer is on screen, in one summary", async () => {
    mount();
    press("Send");
    layout(900);
    press("Answer");
    wait(1000);
    const first = answerElement();
    const second = first.cloneNode(true) as Element;
    first.replaceWith(second);
    layout(0);
    press("Regenerate");
    press("Answer");
    wait(2000);
    press("Send");
    const summaries = named(await sent(), "turn_summary");
    expect(summaries).toHaveLength(1);
    expect(summaries[0].reading).toMatchObject({ time_on_answer: 2, time_before_next_action: 3 });
  });
});

describe("kinds of chat", () => {
  const unknown = "kind_00000000-0000-4000-8000-000000000000";
  const custom = "kind_11111111-1111-4111-8111-111111111111";

  it("keeps a turn and its measurements when the message's Kind is not one the wrapper knows, leaving the Kind out", async () => {
    mount({ kind: unknown });
    insert(); insert(100);
    press("Send");
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    act(() => { vi.advanceTimersByTime(idle); });
    const events = await sent();
    const [turn] = named(events, "turn_summary");
    const [session] = named(events, "session_summary");
    expect(turn.typing.composing_time).toBe(0.1);
    expect(turn).not.toHaveProperty("kind");
    expect(session).toMatchObject({ turns: 1, kinds: [] });
  });

  it("lists each accepted Kind once", async () => {
    const ids = { has: (type: string, id: string) => type === "kind" && id === custom };
    const view = render(<BrowserCaptureProvider registry={registry} ids={ids} kind={custom}><Probe /></BrowserCaptureProvider>);
    press("Send");
    view.rerender(<BrowserCaptureProvider registry={registry} ids={ids} kind="coding"><Probe /></BrowserCaptureProvider>);
    press("Send");
    view.rerender(<BrowserCaptureProvider registry={registry} ids={ids} kind={custom}><Probe /></BrowserCaptureProvider>);
    press("Send");
    act(() => { vi.advanceTimersByTime(idle); });
    expect(named(await sent(), "session_summary")[0]).toMatchObject({ turns: 3, kinds: [custom, "coding"] });
  });

  it("sends the summaries when the page that claims a late end does not know a Kind the first page accepted", async () => {
    const ids = { has: (type: string, id: string) => type === "kind" && id === custom };
    const first = render(<BrowserCaptureProvider registry={registry} ids={ids} kind={custom}><Probe /></BrowserCaptureProvider>);
    insert();
    press("Send");
    first.unmount();
    wait(idle + 1000);
    mount();
    const events = await sent();
    expect(named(events, "turn_summary")).toHaveLength(1);
    expect(named(events, "turn_summary")[0]).not.toHaveProperty("kind");
    expect(named(events, "session_summary")[0]).toMatchObject({ turns: 1, kinds: [] });
  });
});

describe("input type on a summary", () => {
  it.each(["touch", "pen"])("is %s when that press ends the turn", async (pointerType) => {
    mount();
    press("Send");
    press("Answer");
    pointer("pointerdown", document.body, 5, 5, pointerType);
    expect(named(await sent(), "turn_summary")[0].input_type).toBe(pointerType);
  });
});

describe("pointer rules", () => {
  const send = () => screen.getByRole("button", { name: "Send" });
  const smallButton = (attributes: Record<string, string> = {}) => {
    const small = document.createElement("button");
    for (const [name, value] of Object.entries(attributes)) small.setAttribute(name, value);
    small.getBoundingClientRect = () => ({ left: 100, top: 100, right: 110, bottom: 110, width: 10, height: 10 }) as DOMRect;
    addStray(small);
    return small;
  };
  const finish = async () => {
    press("Send");
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    return named(await sent(), "turn_summary")[0].pointer;
  };

  it("counts no hesitation when the pointer moved on the control just before the press", async () => {
    mount();
    pointer("pointermove", send(), 5, 5);
    wait(1200);
    pointer("pointermove", send(), 60, 5);
    wait(100);
    pointer("pointerdown", send(), 60, 5);
    expect((await finish()).hesitations).toBe(0);
  });

  it("restarts the rest when the pointer moves to an adjacent control, however short the move", async () => {
    mount();
    const other = document.createElement("button");
    addStray(other);
    pointer("pointermove", send(), 5, 5);
    wait(1200);
    pointer("pointermove", other, 8, 5);
    wait(50);
    pointer("pointerdown", other, 8, 5);
    expect((await finish()).hesitations).toBe(0);
  });

  it("keeps one rest clock across the children of a control", async () => {
    mount();
    const label = document.createElement("span");
    send().append(label);
    pointer("pointermove", send(), 5, 5);
    wait(600);
    pointer("pointermove", label, 6, 5);
    wait(600);
    pointer("pointerdown", label, 6, 5);
    expect((await finish()).hesitations).toBe(1);
  });

  it("counts a hesitation when the pointer stayed within a few pixels of its resting place for a second", async () => {
    mount();
    pointer("pointermove", send(), 5, 5);
    pointer("pointermove", send(), 7, 6);
    wait(1000);
    pointer("pointerdown", send(), 7, 6);
    expect((await finish()).hesitations).toBe(1);
  });

  it("counts a press just outside an enabled small control, but not inside its box or beside a disabled one", async () => {
    mount();
    smallButton();
    smallButton({ "aria-disabled": "true" });
    smallButton({ disabled: "" });
    pointer("pointerdown", document.body, 105, 105);
    expect((await finish()).misses_on_small_targets).toBe(0);
  });

  it("counts a press just outside the box", async () => {
    mount();
    smallButton();
    pointer("pointerdown", document.body, 96, 105);
    expect((await finish()).misses_on_small_targets).toBe(1);
  });

  it.each([
    ["a disabled fieldset", "fieldset"],
    ["an ARIA-disabled ancestor", "div"],
    ["an inert ancestor", "inert"],
  ])("does not count a press just outside a control inside %s", async (_name, kind) => {
    mount();
    const holder = document.createElement(kind === "inert" ? "div" : kind);
    if (kind === "fieldset") holder.setAttribute("disabled", "");
    if (kind === "div") holder.setAttribute("aria-disabled", "true");
    if (kind === "inert") holder.setAttribute("inert", "");
    const small = document.createElement("button");
    small.getBoundingClientRect = () => ({ left: 100, top: 100, right: 110, bottom: 110, width: 10, height: 10 }) as DOMRect;
    holder.append(small);
    addStray(holder);
    pointer("pointerdown", document.body, 96, 105);
    expect((await finish()).misses_on_small_targets).toBe(0);
  });

  it("does not count a press just outside a control that is only disabled", async () => {
    mount();
    smallButton({ "aria-disabled": "true" });
    pointer("pointerdown", document.body, 96, 105);
    expect((await finish()).misses_on_small_targets).toBe(0);
  });
});

describe("the session's typing", () => {
  it("leaves out a draft that was never sent", async () => {
    mount();
    insert(); insert(250);
    act(() => { vi.advanceTimersByTime(idle); });
    const [session] = named(await sent(), "session_summary");
    expect(session).toMatchObject({ turns: 0 });
    expect(session.typing).toEqual({ composing_time: null, mean_key_gap: null, key_gap_spread: null, burst_count: 0, pause_count: 0, backspace_rate: null });
  });

  it("pools the sent messages only, counting what was typed and deleted in each before it went out", async () => {
    mount();
    insert(); insert(100); remove(100);
    press("Send");
    wait(5000);
    insert(); insert(300);
    press("Send");
    insert(); insert(2500);
    act(() => { vi.advanceTimersByTime(idle); });
    const [session] = named(await sent(), "session_summary");
    expect(session.turns).toBe(2);
    expect(session.typing).toMatchObject({ composing_time: 0.5, mean_key_gap: 0.167, burst_count: 1, pause_count: 0, backspace_rate: 0.2 });
  });
});

describe("a temporary chat", () => {
  const stored = (store: Storage) => Object.keys(store).filter((key) => key.startsWith(SESSION_RECORD_PREFIX)).map((key) => JSON.parse(store.getItem(key)!));
  const view = (temporary: boolean) => <BrowserCaptureProvider registry={registry} sessionRequired temporary={temporary}><Probe /></BrowserCaptureProvider>;

  // Holds whether a temporary chat leaves the normal session open (T23) or starts a session of its own:
  // either way, nothing it does is measured, and only the normal messages are pooled.
  it("sends nothing and measures nothing, and the normal chat before and after it is pooled alone", async () => {
    const chat = render(view(false));
    insert(); insert(100);
    press("Send");
    const sentBefore = (await sent()).length;
    chat.rerender(view(true));
    insert(100); insert(100); insert(100);
    press("Send");
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    pointer("pointermove", document.body, 0, 0);
    pointer("pointermove", document.body, 30, 40);
    expect(stored(sessionStorage).every((record) => !("summary" in record))).toBe(true);
    expect(sessionStorage.getItem(TAB_SESSION_KEY)).not.toBeNull();
    expect((await sent()).length).toBe(sentBefore);
    chat.rerender(view(false));
    insert(); insert(100);
    press("Send");
    const records = stored(localStorage).map(({ summary }) => summary).filter(Boolean);
    expect(records.reduce((total, summary) => total + summary.turns, 0)).toBe(2);
    expect(records.reduce((total, summary) => total + summary.typing.keys, 0)).toBe(4);
    expect(records.every((summary) => summary.message.keys === 0 && summary.turn.pointer.distance === 0)).toBe(true);
    act(() => { vi.advanceTimersByTime(idle); });
    const summaries = named(await sent(), "session_summary");
    expect(summaries.length).toBeGreaterThan(0);
    expect(summaries.every(({ typing }) => typing.burst_count === 0 && typing.pause_count === 0)).toBe(true);
  });

  // The ordinary chat's turns and typing are all that is ever counted, whatever the temporary chat does in between.
  it("across idle and a reload sends no action, turn summary or session summary of its own, and ordinary chats still send both", async () => {
    const ordinary = (props: { temporary: boolean }) => <BrowserCaptureProvider registry={registry} sessionRequired temporary={props.temporary}><Probe /></BrowserCaptureProvider>;
    const first = render(ordinary({ temporary: false }));
    insert(); insert(100);
    press("Send");
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    const before = (await sent()).map(({ name }) => name);
    expect(before).toContain("message_sent");
    expect(named(await sent(), "turn_summary")).toHaveLength(1);
    const kept = before.length;
    first.rerender(ordinary({ temporary: true }));
    insert(); insert(100); insert(100);
    press("Send");
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    pointer("pointermove", document.body, 0, 0);
    pointer("pointermove", document.body, 30, 40);
    // Nothing of the temporary chat reached the normal session's record: only its two ordinary keys are in it.
    const records = [...stored(localStorage), ...stored(sessionStorage)].map(({ summary }) => summary).filter(Boolean);
    expect(records.reduce((total, summary) => total + summary.typing.keys, 0)).toBe(2);
    expect(records.every((summary) => summary.turn.pointer.distance === 0 && summary.message.keys === 0)).toBe(true);
    // Idle while the temporary chat is open: the normal session is not ended by it.
    act(() => { vi.advanceTimersByTime(idle); });
    expect((await sent()).length).toBe(kept);
    // A reload from inside the temporary chat: a fresh page that starts temporary.
    first.unmount();
    const reloaded = render(ordinary({ temporary: true }));
    insert(); insert(100);
    press("Send");
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    act(() => { vi.advanceTimersByTime(idle); });
    expect((await sent()).length).toBe(kept);
    reloaded.rerender(ordinary({ temporary: false }));
    insert(); insert(100);
    press("Send");
    press("Answer");
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    act(() => { vi.advanceTimersByTime(idle); });
    const events = await sent();
    // Two ordinary turns, each sent with its own message, and one session summary or more that count only them.
    expect(named(events, "message_sent")).toHaveLength(2);
    expect(named(events, "answer_shown")).toHaveLength(2);
    expect(named(events, "turn_summary")).toHaveLength(2);
    const summaries = named(events, "session_summary");
    expect(summaries.length).toBeGreaterThan(0);
    expect(summaries.reduce((total, summary) => total + summary.turns, 0)).toBe(2);
    expect(named(events, "turn_summary").every(({ pointer: moved }) => moved.distance_travelled === 0)).toBe(true);
  });
});
