// @vitest-environment jsdom
import { act, render, screen } from "@testing-library/react";
import posthog from "posthog-js";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import actions from "../../../contracts/actions.json" with { type: "json" };
import { BrowserCaptureProvider, useBrowserSessionId, useCapture, type CaptureRegistry } from "./capture";
import { SESSION_ENDED_PREFIX, SESSION_RECORD_PREFIX, TAB_SESSION_KEY } from "./capture-session";

vi.mock("posthog-js", () => ({ default: { init: vi.fn(), capture: vi.fn() } }));

const registry: CaptureRegistry = { version: 7, entries: new Map() };
const idle = actions.session_idle_milliseconds;
type Sent = { name: string; session_id: string; timestamp: string; local_hour_bucket?: string; sdkTimestamp?: Date };

let emitWithoutInput: () => void = () => {};
function Probe() {
  const { emit } = useCapture<"search_used">();
  emitWithoutInput = () => emit("search_used", {});
  return <button onClick={() => emit("search_used", {})}>Emit</button>;
}

/** What reached the SDK, in order. Settles the lazy SDK import first. */
async function sent(): Promise<Sent[]> {
  await act(async () => {
    await vi.dynamicImportSettled();
    for (let tick = 0; tick < 5; tick += 1) await Promise.resolve();
  });
  // Summaries follow every end; summary-capture.test.tsx covers them, this file the lifecycle.
  return vi.mocked(posthog.capture).mock.calls.filter(([name]) => !name.endsWith("_summary")).map(([name, properties, options]) => ({ name, ...(properties as Omit<Sent, "name">), sdkTimestamp: options?.timestamp }));
}

/** No event may carry a session id after that id's session_ended. */
function expectNothingAfterEnd(events: Sent[]) {
  const ended = new Set<string>();
  for (const event of events) {
    expect(ended.has(event.session_id), `${event.name} after ${event.session_id} ended`).toBe(false);
    if (event.name === "session_ended") ended.add(event.session_id);
  }
}

// Capture is on unless a caller turns it off, so the app's provider records without an opt-in.
function mount(props: Partial<Parameters<typeof BrowserCaptureProvider>[0]> = {}) {
  return render(<BrowserCaptureProvider registry={registry} {...props}><Probe /></BrowserCaptureProvider>);
}

const click = () => act(() => { screen.getByRole("button", { name: "Emit" }).click(); });

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
  vi.setSystemTime(new Date(2026, 10, 28, 9, 0, 0));
  vi.stubEnv("VITE_POSTHOG_API_KEY", "test-project-token");
  vi.stubEnv("VITE_POSTHOG_HOST", "http://posthog.test");
  vi.mocked(posthog.capture).mockClear();
  sessionStorage.clear();
  localStorage.clear();
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
});

describe("browser capture provider", () => {
  it("sends session_started and then events stamped with that session when enabled with a key", async () => {
    mount();
    click();
    const events = await sent();
    expect(events.map(({ name }) => name)).toEqual(["session_started", "search_used"]);
    expect(events[1].session_id).toBe(events[0].session_id);
    expect(events[0].local_hour_bucket).toBe("morning");
    expect(posthog.init).toHaveBeenCalledWith("test-project-token", expect.objectContaining({ api_host: "http://posthog.test", autocapture: false }));
  });

  it("sends nothing at all in a temporary chat, even with a key and capture enabled", async () => {
    mount({ temporary: true });
    click();
    await act(async () => { vi.advanceTimersByTime(idle); });
    expect(await sent()).toEqual([]);
  });

  it("keeps the session through a temporary chat: same id, no extra start, nothing sent inside it", async () => {
    let messageSession = () => "";
    function Id() { messageSession = useBrowserSessionId(); return null; }
    const tree = (temporary: boolean) => <BrowserCaptureProvider registry={registry} temporary={temporary}><Probe /><Id /></BrowserCaptureProvider>;
    const view = render(tree(false));
    click();
    const stored = messageSession();
    view.rerender(tree(true));
    click();
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    // A message sent inside it is stored under its own id, never the captured session's.
    expect(messageSession()).not.toBe(stored);
    view.rerender(tree(false));
    click();
    const events = await sent();
    expect(events.map(({ name }) => name)).toEqual(["session_started", "search_used", "search_used"]);
    expect(new Set(events.map(({ session_id }) => session_id)).size).toBe(1);
    expect(messageSession()).toBe(events[0].session_id);
  });

  it("still releases and reclaims the tab's session at page hide and restore while a temporary chat is open", async () => {
    const tree = (temporary: boolean) => <BrowserCaptureProvider registry={registry} temporary={temporary}><Probe /></BrowserCaptureProvider>;
    const view = render(tree(false));
    click();
    view.rerender(tree(true));
    const record = () => JSON.parse(sessionStorage.getItem(TAB_SESSION_KEY)!) as { id: string; released: boolean };
    const id = record().id;
    act(() => { window.dispatchEvent(new Event("pagehide")); });
    // A reload now keeps the session: the new page sees a released record and takes the same id.
    expect(record()).toMatchObject({ id, released: true });
    const restore = new Event("pageshow");
    Object.defineProperty(restore, "persisted", { value: true });
    act(() => { window.dispatchEvent(restore); });
    expect(record()).toMatchObject({ id, released: false });
    // Nothing was sent, and nothing about the temporary chat counted as activity.
    expect((await sent()).map(({ name }) => name)).toEqual(["session_started", "search_used"]);
  });

  it("does not count time in a temporary chat as activity", async () => {
    const tree = (temporary: boolean) => <BrowserCaptureProvider registry={registry} temporary={temporary}><Probe /></BrowserCaptureProvider>;
    const view = render(tree(false));
    click();
    view.rerender(tree(true));
    for (let minute = 0; minute < idle / 60000 + 1; minute += 1) {
      act(() => { window.dispatchEvent(new Event("pointerdown")); vi.advanceTimersByTime(60000); });
    }
    expect((await sent()).map(({ name }) => name)).toEqual(["session_started", "search_used"]);
    view.rerender(tree(false));
    click();
    const events = await sent();
    expect(events.map(({ name }) => name)).toEqual(["session_started", "search_used", "session_ended", "session_started", "search_used"]);
    expectNothingAfterEnd(events);
  });

  it("sends nothing when capture is turned off, as the gallery does unless it opts in", async () => {
    mount({ enabled: false });
    click();
    expect(await sent()).toEqual([]);
  });

  it("ends an idle session once, and the first event after it carries a new session after exactly one start", async () => {
    mount();
    vi.advanceTimersByTime(idle - 1);
    expect((await sent()).map(({ name }) => name)).toEqual(["session_started"]);
    act(() => { vi.advanceTimersByTime(1); });
    click();
    click();
    act(() => { window.dispatchEvent(new Event("pointerdown")); });
    const events = await sent();
    expect(events.map(({ name }) => name)).toEqual(["session_started", "session_ended", "session_started", "search_used", "search_used"]);
    expect(events[1].session_id).toBe(events[0].session_id);
    expect(new Set(events.slice(2).map(({ session_id }) => session_id)).size).toBe(1);
    expect(events[2].session_id).not.toBe(events[0].session_id);
    expectNothingAfterEnd(events);

    act(() => { vi.advanceTimersByTime(idle); });
    const later = await sent();
    expect(later.slice(5)).toEqual([expect.objectContaining({ name: "session_ended", session_id: events[2].session_id })]);
  });

  it("ends and rotates the session after a clock jump with no timer firing", async () => {
    mount();
    click();
    vi.setSystemTime(Date.now() + 8 * 60 * 60 * 1000);
    click();
    const events = await sent();
    expect(events.map(({ name }) => name)).toEqual(["session_started", "search_used", "session_ended", "session_started", "search_used"]);
    expect(events[2].session_id).toBe(events[0].session_id);
    expect(events[4].session_id).toBe(events[3].session_id);
    expect(events[3].session_id).not.toBe(events[0].session_id);
    expectNothingAfterEnd(events);
  });

  it("rotates before stamping an event that arrives with no user input after idle", async () => {
    mount();
    vi.setSystemTime(Date.now() + idle);
    act(() => { emitWithoutInput(); });
    const events = await sent();
    expect(events.map(({ name }) => name)).toEqual(["session_started", "session_ended", "session_started", "search_used"]);
    expect(events[3].session_id).toBe(events[2].session_id);
    expect(events[2].session_id).not.toBe(events[0].session_id);
    expectNothingAfterEnd(events);
  });

  it("shares one session between providers in one tab, such as the gallery and its preview frames", async () => {
    function Second() {
      const { emit } = useCapture<"search_used">();
      return <button onClick={() => emit("search_used", {})}>Second</button>;
    }
    mount();
    render(<BrowserCaptureProvider registry={registry}><Second /></BrowserCaptureProvider>);
    act(() => { vi.advanceTimersByTime(idle); });
    act(() => { screen.getByRole("button", { name: "Second" }).click(); });
    click();
    const events = await sent();
    expect(events.map(({ name }) => name)).toEqual(["session_started", "session_ended", "session_started", "search_used", "search_used"]);
    expect(new Set(events.slice(2).map(({ session_id }) => session_id)).size).toBe(1);
    expect(events[2].session_id).not.toBe(events[0].session_id);
    expectNothingAfterEnd(events);
  });

  it("hears activity in the capture phase, before a handler that stops propagation", async () => {
    mount();
    vi.advanceTimersByTime(idle / 2);
    const inner = document.createElement("div");
    document.body.append(inner);
    inner.addEventListener("pointerdown", (event) => event.stopPropagation());
    act(() => { inner.dispatchEvent(new Event("pointerdown", { bubbles: true })); });
    act(() => { vi.advanceTimersByTime(idle / 2 + 1); });
    expect((await sent()).map(({ name }) => name)).toEqual(["session_started"]);
    inner.remove();
  });

  it("keeps the session id across a reload and sends neither a start nor an end", async () => {
    const first = mount();
    click();
    const pagehide = new Event("pagehide") as PageTransitionEvent;
    Object.defineProperty(pagehide, "persisted", { value: false });
    act(() => { window.dispatchEvent(pagehide); });
    first.unmount();
    mount();
    click();
    const events = await sent();
    expect(events.map(({ name }) => name)).toEqual(["session_started", "search_used", "search_used"]);
    expect(new Set(events.map(({ session_id }) => session_id)).size).toBe(1);
    expect(JSON.parse(sessionStorage.getItem(TAB_SESSION_KEY) ?? "{}")).toMatchObject({ id: events[0].session_id });
    expect(JSON.parse(localStorage.getItem(SESSION_RECORD_PREFIX + events[0].session_id) ?? "{}")).toMatchObject({ id: events[0].session_id });
    expect(localStorage.getItem(SESSION_ENDED_PREFIX + events[0].session_id)).toBeNull();
  });

  it("renders and still captures when session and local storage throw", async () => {
    // jsdom's window and Vitest's global scope hold separate bindings, so replace both.
    const targets = [window, globalThis].flatMap((target) => (["sessionStorage", "localStorage"] as const).map((name) => [target, name, Object.getOwnPropertyDescriptor(target, name)] as const));
    const denied = { configurable: true, get(): Storage { throw new DOMException("denied", "SecurityError"); } };
    for (const [target, name] of targets) Object.defineProperty(target, name, denied);
    try {
      expect(() => sessionStorage.getItem(TAB_SESSION_KEY)).toThrow("denied");
      expect(() => localStorage.getItem(TAB_SESSION_KEY)).toThrow("denied");
      mount();
      click();
      expect((await sent()).map(({ name }) => name)).toEqual(["session_started", "search_used"]);
    } finally {
      for (const [target, name, descriptor] of targets) if (descriptor) Object.defineProperty(target, name, descriptor);
    }
  });

  it("rotates to a new id after idle when storage keeps returning an old record but writes fail", async () => {
    const view = mount();
    click();
    const before = await sent();
    const persistedId = before[0].session_id;
    // From here on the browser keeps returning these old values, and every write throws.
    const snapshot = new Map([sessionStorage, localStorage].flatMap((storage) => Object.keys(storage).map((key) => [key, storage.getItem(key)!] as const)));
    const full = () => { throw new DOMException("full", "QuotaExceededError"); };
    const stale = { getItem: (key: string) => snapshot.get(key) ?? null, get length() { return snapshot.size; }, key: (index: number) => [...snapshot.keys()][index] ?? null, setItem: full, removeItem: full } as unknown as Storage;
    const targets = [window, globalThis].flatMap((target) => (["sessionStorage", "localStorage"] as const).map((name) => [target, name, Object.getOwnPropertyDescriptor(target, name)] as const));
    for (const [target, name] of targets) Object.defineProperty(target, name, { configurable: true, get: () => stale });
    try {
      click();
      act(() => { vi.advanceTimersByTime(idle); });
      click();
      act(() => { vi.advanceTimersByTime(idle); });
      click();
      const events = await sent();
      expect(events.slice(before.length).map(({ name }) => name)).toEqual(["search_used", "session_started", "search_used", "session_ended", "session_started", "search_used"]);
      const starts = events.filter(({ name }) => name === "session_started").map(({ session_id }) => session_id);
      expect(new Set(starts).size).toBe(starts.length);
      const ends = events.filter(({ name }) => name === "session_ended").map(({ session_id }) => session_id);
      expect(ends).toEqual([starts[1]]);
      expect(new Set(ends).size).toBe(ends.length);
      expectNothingAfterEnd(events);
    } finally {
      for (const [target, name, descriptor] of targets) if (descriptor) Object.defineProperty(target, name, descriptor);
    }
    expect(localStorage.getItem(SESSION_ENDED_PREFIX + persistedId)).toBeNull();
    view.unmount();
    vi.stubGlobal("navigator", Object.assign(Object.create(navigator), {
      locks: { request: async (_name: string, critical: () => void) => { critical(); } },
    }));
    try {
      mount();
      mount();
      expect((await sent()).filter(({ name, session_id }) => name === "session_ended" && session_id === persistedId)).toHaveLength(1);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("ends two sessions over two idle intervals when the second starts from an event with no input", async () => {
    mount();
    act(() => { vi.advanceTimersByTime(idle); });
    act(() => { emitWithoutInput(); });
    act(() => { vi.advanceTimersByTime(idle); });
    const events = await sent();
    expect(events.map(({ name }) => name)).toEqual(["session_started", "session_ended", "session_started", "search_used", "session_ended"]);
    expect(events[4].session_id).toBe(events[2].session_id);
    expect(events[2].session_id).not.toBe(events[0].session_id);
    expectNothingAfterEnd(events);
  });

  it("stamps a late end at the session's last activity in the event and SDK argument", async () => {
    mount();
    vi.advanceTimersByTime(60_000);
    click();
    const lastActivity = new Date(Date.now()).toISOString();
    vi.setSystemTime(Date.now() + 8 * 60 * 60 * 1000);
    act(() => { emitWithoutInput(); });
    const end = (await sent()).find(({ name }) => name === "session_ended");
    expect(end).toMatchObject({ timestamp: lastActivity, local_hour_bucket: "morning" });
    expect(end?.sdkTimestamp?.toISOString()).toBe(lastActivity);
  });

  it("leaves a pending end to a page with a project key when a page without one finds it idle", async () => {
    const first = mount();
    click();
    const id = (await sent())[0].session_id;
    first.unmount();
    vi.stubEnv("VITE_POSTHOG_API_KEY", "");
    vi.setSystemTime(Date.now() + idle);
    const keyless = mount();
    click();
    keyless.unmount();
    expect((await sent()).filter(({ name }) => name === "session_ended")).toEqual([]);
    expect(localStorage.getItem(SESSION_ENDED_PREFIX + id)).toBeNull();
    vi.stubEnv("VITE_POSTHOG_API_KEY", "test-project-token");
    mount();
    mount();
    expect((await sent()).filter(({ name }) => name === "session_ended").map(({ session_id }) => session_id)).toEqual([id]);
  });

  it("keeps a keyless chat's message session across reloads without creating shared capture records", async () => {
    vi.stubEnv("VITE_POSTHOG_API_KEY", "");
    const messageSessions: string[] = [];
    function SubmitProbe() {
      const sessionId = useBrowserSessionId();
      return <button onClick={() => messageSessions.push(sessionId())}>Send message</button>;
    }
    const mountChat = () => render(<BrowserCaptureProvider registry={registry} sessionRequired><SubmitProbe /></BrowserCaptureProvider>);
    const initial = mountChat();
    screen.getByRole("button", { name: "Send message" }).click();
    window.dispatchEvent(new Event("pagehide"));
    initial.unmount();
    mountChat();
    screen.getByRole("button", { name: "Send message" }).click();
    expect(messageSessions).toEqual([expect.stringMatching(/^[0-9a-f-]{36}$/), messageSessions[0]]);
    expect(localStorage.length).toBe(0);
    expect(await sent()).toEqual([]);
  });

  it("marks nothing sent when capture is turned off while an end claim waits for its lock", async () => {
    const queue: Array<() => void> = [];
    vi.stubGlobal("navigator", Object.assign(Object.create(navigator), { locks: { request: (_name: string, critical: () => void) => new Promise<void>((settle) => { queue.push(() => { critical(); settle(); }); }) } }));
    try {
      const view = mount();
      click();
      const id = (await sent())[0].session_id;
      act(() => { vi.advanceTimersByTime(idle); });
      expect(queue).toHaveLength(1);
      view.rerender(<BrowserCaptureProvider registry={registry} enabled={false}><Probe /></BrowserCaptureProvider>);
      await act(async () => { queue.splice(0).forEach((run) => run()); await Promise.resolve(); });
      expect((await sent()).filter(({ name }) => name === "session_ended")).toEqual([]);
      view.rerender(<BrowserCaptureProvider registry={registry}><Probe /></BrowserCaptureProvider>);
      await act(async () => { queue.splice(0).forEach((run) => run()); await Promise.resolve(); });
      expect((await sent()).filter(({ name }) => name === "session_ended").map(({ session_id }) => session_id)).toEqual([id]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("marks nothing sent when the provider unmounts while an end claim waits for its lock", async () => {
    const queue: Array<() => void> = [];
    vi.stubGlobal("navigator", Object.assign(Object.create(navigator), { locks: { request: (_name: string, critical: () => void) => new Promise<void>((settle) => { queue.push(() => { critical(); settle(); }); }) } }));
    try {
      const view = mount();
      click();
      const id = (await sent())[0].session_id;
      act(() => { vi.advanceTimersByTime(idle); });
      expect(queue).toHaveLength(1);
      view.unmount();
      await act(async () => { queue.splice(0).forEach((run) => run()); await Promise.resolve(); });
      expect((await sent()).filter(({ name }) => name === "session_ended")).toEqual([]);
      mount();
      await act(async () => { queue.splice(0).forEach((run) => run()); await Promise.resolve(); });
      expect((await sent()).filter(({ name }) => name === "session_ended").map(({ session_id }) => session_id)).toEqual([id]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("stamps a late end with the last event's own timestamp even when every clock reading differs", async () => {
    mount();
    click();
    const real = Date.now.bind(Date);
    let tick = 0;
    const clock = vi.spyOn(Date, "now").mockImplementation(() => real() + (tick += 1));
    try {
      act(() => { emitWithoutInput(); });
      const last = (await sent()).at(-1)!;
      vi.setSystemTime(real() + idle);
      act(() => { emitWithoutInput(); });
      const end = (await sent()).find(({ name }) => name === "session_ended")!;
      expect(end.timestamp).toBe(last.timestamp);
      expect(end.sdkTimestamp?.toISOString()).toBe(last.timestamp);
    } finally {
      clock.mockRestore();
    }
  });

  it("renders a disabled provider and a temporary chat without storage records or the UUID API, and sends nothing", async () => {
    const randomUUID = crypto.randomUUID;
    Object.defineProperty(crypto, "randomUUID", { configurable: true, value: undefined });
    try {
      const disabled = mount({ enabled: false });
      click();
      disabled.unmount();
      mount({ temporary: true });
      click();
      expect(sessionStorage.getItem(TAB_SESSION_KEY)).toBeNull();
      expect(localStorage.length).toBe(0);
    } finally {
      Object.defineProperty(crypto, "randomUUID", { configurable: true, value: randomUUID });
    }
    expect(await sent()).toEqual([]);
  });
});
