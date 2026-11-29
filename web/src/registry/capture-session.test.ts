// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import actions from "../../../contracts/actions.json" with { type: "json" };
import { createSessionHolder, safeStore, SESSION_ENDED_PREFIX, SESSION_RECORD_PREFIX, watchSession, type SessionEvent, type SessionLock, type SessionStamp, type SessionStore } from "./capture-session";

const idle = actions.session_idle_milliseconds;
type Sent = SessionEvent & SessionStamp;

type MemoryStore = SessionStore & { dump(): Map<string, string> };
function memoryStore(from?: MemoryStore): MemoryStore {
  const values = new Map(from?.dump());
  return {
    getItem: (key) => values.get(key) ?? null, setItem: (key, value) => { values.set(key, value); return true; },
    removeItem: (key) => { values.delete(key); return true; }, keys: () => [...values.keys()], dump: () => values,
  };
}

/**
 * Another tab's view of shared storage. While frozen, its reads return what it read earlier
 * (the moment before another tab's write lands); its writes always reach shared storage.
 */
function tabView(store: MemoryStore) {
  let frozen: Map<string, string> | undefined;
  const view: SessionStore = {
    getItem: (key) => frozen ? frozen.get(key) ?? null : store.getItem(key),
    setItem: (key, value) => { frozen?.set(key, value); return store.setItem(key, value); },
    removeItem: (key) => { frozen?.delete(key); return store.removeItem(key); },
    keys: () => frozen ? [...frozen.keys()] : store.keys(),
  };
  return { view, freeze: () => { frozen = new Map(store.dump()); }, thaw: () => { frozen = undefined; } };
}

/** A Web Lock that the test grants later, one request per queued critical section. */
function heldLock() {
  const queue: Array<() => void> = [];
  const lock: SessionLock = (_name, critical) => new Promise<void>((settle) => { queue.push(() => { critical(); settle(); }); });
  return { lock, queue, grant: async () => { for (const run of queue.splice(0)) run(); await Promise.resolve(); await Promise.resolve(); } };
}

let sent: Sent[];
let shared: ReturnType<typeof memoryStore>;
let ids: number;

/** One page: its own tab store (sessionStorage) and claim, the origin's shared store (localStorage). */
function page({ tab = memoryStore(), top = true, lock = grantedLock, store = shared, accepts = () => true }: { tab?: MemoryStore; top?: boolean; lock?: SessionLock | null; store?: SessionStore; accepts?: () => boolean } = {}) {
  const holder = createSessionHolder({
    tab, shared: store, top, page: {}, display: () => ({ mode: "dark", textScale: 4 }),
    // Summaries follow every end; summary-capture.test.tsx covers them, this file the lifecycle.
    emit: (event, stamp, claim) => { if (event.name === "turn_summary" || event.name === "session_summary") return true; if (!accepts() || (claim && !claim())) return false; sent.push({ ...event, ...stamp }); return true; },
    newId: () => `00000000-0000-4000-8000-${String((ids += 1)).padStart(12, "0")}`,
    lock,
  });
  return { holder, tab };
}

/** Web Locks granted at once, as in an uncontended secure context. */
const grantedLock: SessionLock = (_name, critical) => { critical(); };
const ends = () => sent.filter(({ name }) => name === "session_ended").map(({ session_id }) => session_id.slice(-2));

const names = () => sent.map(({ name, session_id }) => `${name} ${session_id.slice(-2)}`);

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
  vi.setSystemTime(new Date(2026, 10, 28, 9, 0, 0));
  sent = [];
  shared = memoryStore();
  localStorage.clear();
  ids = 0;
});

afterEach(() => { vi.useRealTimers(); });

describe("session lifecycle across pages and tabs", () => {
  it("keeps the tab's id across a reload and sends neither a start nor an end", () => {
    const first = page();
    const stopFirst = watchSession(first.holder);
    window.dispatchEvent(Object.assign(new Event("pagehide"), { persisted: false }));
    stopFirst();
    const reloaded = page({ tab: first.tab });
    const stopReloaded = watchSession(reloaded.holder);
    stopReloaded();
    expect(reloaded.holder.id).toBe(first.holder.id);
    expect(names()).toEqual(["session_started 01"]);
  });

  it("ends a closed tab's session once from a later load, at its last activity, with its start fields", () => {
    const closed = page();
    closed.holder.ensureActive();
    vi.advanceTimersByTime(60_000);
    closed.holder.activity();
    const lastActivity = Date.now();
    vi.setSystemTime(new Date(2026, 10, 28, 20, 0, 0));
    const later = page();
    later.holder.ensureActive();
    expect(names()).toEqual(["session_started 01", "session_ended 01", "session_started 02"]);
    expect(sent[1]).toMatchObject({ timestamp: lastActivity, local_hour_bucket: "morning", mode: "dark", text_scale: 4 });
    expect(sent[2]).toMatchObject({ local_hour_bucket: "evening" });
  });

  it("ends a closed tab's session from an already open tab when its deadline passes", () => {
    const open = page();
    const stopOpen = watchSession(open.holder);
    const closed = page();
    closed.holder.ensureActive();
    vi.advanceTimersByTime(idle / 2);
    open.holder.activity();
    expect(names()).toEqual(["session_started 01", "session_started 02"]);
    vi.advanceTimersByTime(idle / 2);
    expect(names()).toEqual(["session_started 01", "session_started 02", "session_ended 02"]);
    expect(sent[2].timestamp).toBe(new Date(2026, 10, 28, 9, 0, 0).getTime());
    stopOpen();
  });

  it("sends one end in total when two pages claim the same idle session at once", () => {
    const closed = page();
    closed.holder.ensureActive();
    vi.advanceTimersByTime(idle);
    const queue: Array<() => void> = [];
    const deferred: SessionLock = (_name, critical) => { queue.push(critical); };
    const first = page({ lock: deferred });
    const second = page({ lock: deferred });
    first.holder.expireIdle();
    second.holder.expireIdle();
    expect(queue).toHaveLength(2);
    queue.forEach((critical) => critical());
    expect(sent.filter(({ name }) => name === "session_ended").map(({ session_id }) => session_id)).toEqual([closed.holder.id]);
  });

  it("rotates on the clock even while the end claim is still waiting for the cross-tab lock", () => {
    const queue: Array<() => void> = [];
    const deferred: SessionLock = (_name, critical) => { queue.push(critical); };
    const tab = page({ lock: deferred });
    tab.holder.ensureActive();
    const first = tab.holder.id;
    const lastActivity = Date.now();
    vi.advanceTimersByTime(idle);
    tab.holder.expireIdle();
    // An event with no input arrives before the browser runs the queued claim.
    tab.holder.ensureActive();
    tab.holder.recordEvent(Date.now());
    expect(tab.holder.id).not.toBe(first);
    queue.splice(0).forEach((critical) => critical());
    expect(names()).toEqual(["session_started 01", "session_started 02", "session_ended 01"]);
    expect(sent[2].timestamp).toBe(lastActivity);
  });

  it("keeps an end claim when another tab writes a stale view of shared storage afterwards", () => {
    const stale = tabView(shared);
    const owner = page({ store: stale.view });
    owner.holder.ensureActive();
    vi.advanceTimersByTime(idle);
    stale.freeze();
    const other = page();
    other.holder.expireIdle();
    owner.holder.recordEvent(Date.now() - idle);
    stale.thaw();
    other.holder.expireIdle();
    page().holder.expireIdle();
    expect(ends()).toEqual(["01"]);
  });

  it("keeps both sessions when two tabs start them from stale views", () => {
    const stale = tabView(shared);
    stale.freeze();
    page().holder.ensureActive();
    page({ store: stale.view }).holder.ensureActive();
    stale.thaw();
    vi.advanceTimersByTime(idle);
    page().holder.expireIdle();
    expect(ends().sort()).toEqual(["01", "02"]);
  });

  it("does not recover a session record from memory after another page prunes it", () => {
    const owner = page({ store: safeStore(() => localStorage) });
    owner.holder.ensureActive();
    const id = owner.holder.id;
    const peer = page({ store: safeStore(() => localStorage) });
    vi.advanceTimersByTime(idle);
    peer.holder.expireIdle();
    expect(ends()).toEqual(["01"]);

    vi.setSystemTime(Date.now() + 8 * 24 * 60 * 60 * 1000);
    peer.holder.expireIdle();
    expect(localStorage.getItem(SESSION_RECORD_PREFIX + id)).toBeNull();
    expect(localStorage.getItem(SESSION_ENDED_PREFIX + id)).toBeNull();
    owner.holder.ensureActive();
    expect(owner.holder.id).not.toBe(id);
    expect(ends()).toEqual(["01"]);
  });

  it("defers dispatch until one of the serialized claimants can persist the end marker", async () => {
    const closed = page({ store: safeStore(() => localStorage) });
    closed.holder.ensureActive();
    const marker = SESSION_ENDED_PREFIX + closed.holder.id;
    const write = Storage.prototype.setItem;
    const fault = vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
      if (key === marker) throw new DOMException("Storage is full", "QuotaExceededError");
      write.call(this, key, value);
    });
    try {
      const held = heldLock();
      vi.advanceTimersByTime(idle);
      page({ store: safeStore(() => localStorage), lock: held.lock }).holder.expireIdle();
      page({ store: safeStore(() => localStorage), lock: held.lock }).holder.expireIdle();
      expect(held.queue).toHaveLength(2);
      await held.grant();
      expect(ends()).toEqual([]);
      expect(localStorage.getItem(marker)).toBeNull();
    } finally {
      fault.mockRestore();
    }
    page({ store: safeStore(() => localStorage) }).holder.expireIdle();
    page({ store: safeStore(() => localStorage) }).holder.expireIdle();
    expect(ends()).toEqual(["01"]);
  });

  it("queues one claim while its lock is held, rotates meanwhile, and ends once when the lock settles", async () => {
    const held = heldLock();
    const tab = page({ lock: held.lock });
    const stop = watchSession(tab.holder);
    const first = tab.holder.id;
    vi.advanceTimersByTime(idle);
    for (let turn = 0; turn < 400; turn += 1) { vi.advanceTimersByTime(1); tab.holder.expireIdle(); }
    expect(held.queue).toHaveLength(1);
    // The pending record is not rescheduled, so no zero-delay timer spins while the lock is held.
    expect(vi.getTimerCount()).toBe(0);
    tab.holder.ensureActive();
    expect(tab.holder.id).not.toBe(first);
    await held.grant();
    expect(ends()).toEqual(["01"]);
    stop();
  });

  it("re-arms when a claim settles without sending, and retries the end", async () => {
    const held = heldLock();
    let capturing = true;
    const tab = page({ lock: held.lock, accepts: () => capturing });
    const stop = watchSession(tab.holder);
    vi.advanceTimersByTime(idle);
    capturing = false;
    await held.grant();
    expect(ends()).toEqual([]);
    capturing = true;
    vi.advanceTimersByTime(1000);
    await held.grant();
    expect(ends()).toEqual(["01"]);
    stop();
  });

  it("leaves an end for a page that can send it when the claiming page cannot", async () => {
    const held = heldLock();
    let capturing = true;
    const closed = page({ lock: held.lock, accepts: () => capturing });
    closed.holder.ensureActive();
    vi.advanceTimersByTime(idle);
    closed.holder.expireIdle();
    capturing = false;
    await held.grant();
    expect(ends()).toEqual([]);
    page().holder.expireIdle();
    page().holder.expireIdle();
    expect(ends()).toEqual(["01"]);
  });

  it("claims only this tab's own session when the browser has no cross-tab lock", () => {
    const closed = page();
    closed.holder.ensureActive();
    vi.advanceTimersByTime(idle);
    const withoutLocks = page({ lock: null });
    const stop = watchSession(withoutLocks.holder);
    expect(ends()).toEqual([]);
    expect(withoutLocks.holder.remaining()).toBe(idle);
    vi.advanceTimersByTime(idle);
    expect(ends()).toEqual(["02"]);
    expect(vi.getTimerCount()).toBe(0);
    stop();
  });

  it("retries its previous session after rotating in a tab without Web Locks", () => {
    const accepts = vi.fn(() => true);
    const { holder } = page({ accepts, lock: null });
    const stop = watchSession(holder);
    const original = holder.id;
    try {
      accepts.mockReturnValue(false);
      vi.advanceTimersByTime(idle);
      accepts.mockReturnValue(true);
      holder.activity();
      expect(holder.id).not.toBe(original);
      expect(ends()).toEqual([]);
      vi.advanceTimersByTime(999);
      expect(ends()).toEqual([]);
      vi.advanceTimersByTime(1);
      expect(ends()).toEqual(["01"]);
      holder.expireIdle();
      expect(ends()).toEqual(["01"]);
    } finally {
      stop();
    }
  });

  it("backs off refused ends and delivers one when the sink recovers", () => {
    const accepts = vi.fn(() => true);
    const tab = page({ accepts });
    const stop = watchSession(tab.holder);
    accepts.mockReturnValue(false);
    try {
      vi.advanceTimersByTime(idle + 100);
      expect(accepts).toHaveBeenCalledTimes(2);
      expect(ends()).toEqual([]);
      tab.holder.expireIdle();
      expect(accepts).toHaveBeenCalledTimes(2);

      accepts.mockReturnValue(true);
      vi.advanceTimersByTime(900);
      expect(ends()).toEqual(["01"]);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      stop();
    }
  });

  it("gives a duplicated tab its own id, with one start per id", () => {
    const original = page();
    original.holder.ensureActive();
    const duplicate = page({ tab: memoryStore(original.tab) });
    duplicate.holder.ensureActive();
    original.holder.ensureActive();
    expect(duplicate.holder.id).not.toBe(original.holder.id);
    expect(names()).toEqual(["session_started 01", "session_started 02"]);
  });

  it("still ends the session at the updated deadline after the frame that recorded activity is removed", () => {
    const top = page();
    const stopTop = watchSession(top.holder);
    const frame = page({ tab: top.tab, top: false });
    const stopFrame = watchSession(frame.holder);
    vi.advanceTimersByTime(idle / 2);
    frame.holder.activity();
    stopFrame();
    vi.advanceTimersByTime(idle / 2);
    expect(names()).toEqual(["session_started 01"]);
    vi.advanceTimersByTime(idle / 2);
    expect(names()).toEqual(["session_started 01", "session_ended 01"]);
    stopTop();
  });
});
