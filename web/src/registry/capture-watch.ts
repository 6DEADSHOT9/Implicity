import { SEEN_VISIBLE_RATIO, SIGNALS } from "./capture-rules";
import { endTurn, isReading, keystroke, keystrokeKind, sendMessage, showAnswer, type Scope, type Summary } from "./capture-signals";
import type { SessionHolder } from "./capture-session";

/** A text field whose keystrokes are timed: the Composer's. Only timing and the kind of edit are read, never the text. */
export const TYPING_SELECTOR = '[data-signal="typing"]';
const ANSWER_SELECTOR = '[data-slot="answer-content"]';
const INTERACTIVE = 'button, a[href], input, select, textarea, summary, [role="button"], [role="tab"], [role="checkbox"], [role="switch"], [role="menuitem"], [role="option"]';
const THRESHOLDS = Array.from({ length: 21 }, (_, index) => index / 20);

type TurnEnd = NonNullable<ReturnType<typeof endTurn>>;
type Box = { top: number; bottom: number; left: number; right: number };

const overlap = (a: Box, b: Box): Box => ({ top: Math.max(a.top, b.top), bottom: Math.min(a.bottom, b.bottom), left: Math.max(a.left, b.left), right: Math.min(a.right, b.right) });
const area = (box: Box) => Math.max(0, box.bottom - box.top) * Math.max(0, box.right - box.left);

/**
 * Where an answer is: whether it counts as on screen, and how far down it the visible part reaches.
 * Follows `useSeen`: the answer is clipped by every scrolling ancestor and the window, and counts as on
 * screen when at least half of it shows, or, if it is taller than the nearest scroll container, when it
 * covers at least half of that container's area.
 */
function locate(answer: Element, win: Window) {
  const box = answer.getBoundingClientRect();
  const none = { onScreen: false, furthest: 0, root: null as Element | null };
  let clip: Box = { top: 0, bottom: win.innerHeight, left: 0, right: win.innerWidth };
  let root: Element | null = null;
  for (let parent = answer.parentElement; parent; parent = parent.parentElement) {
    const { overflowX, overflowY, display } = win.getComputedStyle(parent);
    if (!/(auto|scroll|hidden|clip|overlay)/.test(`${overflowX} ${overflowY}`)) continue;
    // A plain inline box or `display: contents` has no box to clip with; inline-block, inline-flex and the like do.
    if (/^(inline|contents)$/.test(display)) continue;
    // What clips is the padding box, inside the border and any scrollbar, not the border box.
    const edge = parent.getBoundingClientRect();
    const left = edge.left + parent.clientLeft;
    const top = edge.top + parent.clientTop;
    clip = overlap(clip, { left, top, right: left + parent.clientWidth, bottom: top + parent.clientHeight });
    if (!root && /(auto|scroll|overlay)/.test(overflowY)) root = parent;
  }
  const height = box.bottom - box.top;
  const visible = overlap(box, clip);
  const shown = area(visible);
  if (!shown || !height || (answer.checkVisibility && !answer.checkVisibility({ opacityProperty: true, visibilityProperty: true }))) return { ...none, root };
  const rootArea = root ? root.clientWidth * root.clientHeight : win.innerWidth * win.innerHeight;
  const tall = height > (root ? root.clientHeight : win.innerHeight);
  return {
    onScreen: shown >= SEEN_VISIBLE_RATIO * area(box) || (tall && shown >= SEEN_VISIBLE_RATIO * rootArea),
    furthest: Math.min(1, Math.max(0, (visible.bottom - box.top) / height)),
    root,
  };
}

/**
 * Feeds the session's summary state from the page (docs/contracts.md "Summary measurements (T19)").
 * Listeners are passive and read no key, key identity or text: a keystroke is its time and whether
 * it typed or deleted, from `inputType`. `onEvent` is told which events passed through the capture
 * wrapper, since a message sent and an answer shown start and end the turn.
 *
 * What the watcher buffers belongs to the session it was started in. When another session takes over
 * the buffers are dropped, and when a session ends they are settled into its record first.
 */
export function watchSignals(holder: SessionHolder, emitTurn: (turn: TurnEnd, at: number) => void, { target = window, now = () => Date.now() }: { target?: Window; now?: () => number } = {}) {
  let bound = holder.id;
  let distance = 0;
  let position: { x: number; y: number } | undefined;
  let over: { element: EventTarget | null; since: number } | undefined;
  /** Where the pointer last stopped moving, and since when. */
  let rest: { x: number; y: number; since: number } | undefined;
  let reading = false;
  type Watched = { element: Element; root: Element | null; scroller: Element | null; scroll: { top: number; up: number; counted: boolean }; observer?: IntersectionObserver; resize?: ResizeObserver; onScreen: boolean; since?: number };
  let watched: Watched | undefined;
  const pageVisible = () => target.document.visibilityState !== "hidden";

  /** Drops everything buffered for the session this watcher was in, once another one has taken over. */
  function sync() {
    if (holder.id === bound) return;
    // The old session's end may still be waiting for its lock: settle what it held, against its end time, before it is dropped.
    settle(bound, holder.endTime(bound) ?? now());
    bound = holder.id;
    distance = 0;
    position = over = rest = undefined;
    stopReading();
  }
  /** Applies a change to the session's state, with the pointer distance travelled since the last change. */
  function commit(change: (summary: Summary) => void, id?: string) {
    const travelled = distance;
    distance = 0;
    holder.edit((summary) => { summary.turn.pointer.distance += travelled; change(summary); }, id);
  }
  /** Adds the time on screen since the last sample, then restarts the clock if the answer is still on a visible page. */
  function accrue(at: number, change?: () => void) {
    if (!watched) return;
    const since = watched.since;
    change?.();
    watched.since = pageVisible() && watched.onScreen ? at : undefined;
    if (since !== undefined) commit((summary) => { summary.turn.reading.visible = (summary.turn.reading.visible ?? 0) + Math.max(0, at - since); });
  }
  /** Measures where the answer is now: time on screen and the furthest point reached. */
  function measure(at: number) {
    if (!watched) return;
    const state = watched;
    const { onScreen, furthest } = locate(state.element, target);
    accrue(at, () => { state.onScreen = onScreen; });
    commit((summary) => {
      summary.turn.reading.visible ??= 0;
      if (pageVisible()) summary.turn.reading.furthest = Math.max(summary.turn.reading.furthest, furthest);
    });
  }
  function stopReading() {
    watched?.observer?.disconnect();
    watched?.resize?.disconnect();
    watched = undefined;
    reading = false;
  }
  function finish(at: number, change: (summary: Summary) => TurnEnd | undefined) {
    accrue(at);
    let ended: TurnEnd | undefined;
    commit((summary) => { ended = change(summary); reading = isReading(summary); });
    if (!reading) stopReading();
    if (ended) emitTurn(ended, at);
  }
  function watchAnswer() {
    const element = [...target.document.querySelectorAll(ANSWER_SELECTOR)].at(-1);
    if (!element) return;
    const { root } = locate(element, target);
    const scroller = root ?? target.document.scrollingElement;
    const state: Watched = { element, root, scroller, scroll: { top: scroller?.scrollTop ?? 0, up: 0, counted: false }, onScreen: false };
    watched = state;
    const sample = () => { sync(); if (watched === state) measure(now()); };
    if (typeof IntersectionObserver !== "undefined") {
      state.observer = new IntersectionObserver(sample, { threshold: THRESHOLDS });
      state.observer.observe(element);
    }
    if (typeof ResizeObserver !== "undefined") {
      state.resize = new ResizeObserver(sample);
      state.resize.observe(element);
      if (root) state.resize.observe(root);
    }
    measure(now());
  }

  const onAction = () => { sync(); const at = now(); if (reading) finish(at, (summary) => endTurn(summary, at, true)); };
  const onInput = (event: Event) => {
    sync();
    const field = event.target;
    if (!(field instanceof Element) || !field.matches(TYPING_SELECTOR)) return;
    const kind = keystrokeKind((event as InputEvent).inputType ?? "");
    if (!kind) return;
    const at = now();
    commit((summary) => keystroke(summary, at, kind === "delete"));
  };
  const onPointerMove = (event: PointerEvent) => {
    if (event.pointerType === "touch") return;
    sync();
    const at = now();
    if (position) distance += Math.hypot(event.clientX - position.x, event.clientY - position.y);
    position = { x: event.clientX, y: event.clientY };
    // A control and its children share one clock; moving to another control starts a new one.
    const owner = owningControl(event.target);
    if (over?.element !== owner) {
      over = { element: owner, since: at };
      rest = { x: event.clientX, y: event.clientY, since: at };
    } else if (!rest || Math.hypot(event.clientX - rest.x, event.clientY - rest.y) > SIGNALS.pointer.rest_slop_pixels) rest = { x: event.clientX, y: event.clientY, since: at };
  };
  const owningControl = (element: EventTarget | null) => (element instanceof Element ? element.closest(INTERACTIVE) : null) ?? element;
  /** The nearest control a press just missed: outside its box, within the slop, on an enabled, visible control that is small. */
  function nearMiss(event: PointerEvent) {
    const slop = SIGNALS.pointer.miss_slop_pixels;
    const { clientX: x, clientY: y } = event;
    for (const candidate of target.document.querySelectorAll(INTERACTIVE)) {
      if (candidate.matches(":disabled") || candidate.closest('[aria-disabled="true"], [inert]') || (candidate.checkVisibility && !candidate.checkVisibility({ opacityProperty: true, visibilityProperty: true }))) continue;
      const { left, right, top, bottom, width, height } = candidate.getBoundingClientRect();
      if ((!width && !height) || (width >= SIGNALS.pointer.small_target_pixels && height >= SIGNALS.pointer.small_target_pixels)) continue;
      const inside = x >= left && x <= right && y >= top && y <= bottom;
      if (!inside && x >= left - slop && x <= right + slop && y >= top - slop && y <= bottom + slop) return true;
    }
    return false;
  }
  const onPointerDown = (event: PointerEvent) => {
    sync();
    const at = now();
    const interactive = event.target instanceof Element ? event.target.closest(INTERACTIVE) : null;
    const hesitated = !!interactive && event.pointerType !== "touch" && over?.element === interactive && !!rest && at - rest.since >= SIGNALS.pointer.hesitation_seconds * 1000;
    const missed = !interactive && nearMiss(event);
    over = { element: owningControl(event.target), since: at };
    rest = { x: event.clientX, y: event.clientY, since: at };
    if (hesitated || missed) commit((summary) => { summary.turn.pointer.hesitations += hesitated ? 1 : 0; summary.turn.pointer.misses += missed ? 1 : 0; });
    onAction();
  };
  const onScroll = (event: Event) => {
    if (!watched || !reading) return;
    sync();
    const state = watched;
    const source = event.target === target.document ? target.document.scrollingElement : event.target;
    if (!state || !(source instanceof Element)) return;
    if (source === state.scroller) {
      const top = source.scrollTop;
      const moved = top - state.scroll.top;
      state.scroll.top = top;
      if (moved > 0) { state.scroll.up = 0; state.scroll.counted = false; }
      else {
        state.scroll.up -= moved;
        if (state.scroll.up >= SIGNALS.reading.scroll_back_pixels && !state.scroll.counted) {
          state.scroll.counted = true;
          commit((summary) => { summary.turn.reading.scrollBacks += 1; });
        }
      }
    }
    if (source.contains(state.element)) measure(now());
  };
  const onLayout = () => { sync(); if (watched) measure(now()); };
  const onPageHide = () => { sync(); accrue(now()); commit(() => {}); };

  /** Writes the reading time up to `at` and the pointer distance still buffered into session `id`'s record, if it is the session being watched. */
  function settle(id: string, at: number) {
    if (id !== bound) return;
    const since = watched?.since;
    if (watched) watched.since = undefined;
    const travelled = distance;
    distance = 0;
    if (since === undefined && !travelled) return;
    holder.edit((summary) => {
      summary.turn.pointer.distance += travelled;
      if (since !== undefined) summary.turn.reading.visible = (summary.turn.reading.visible ?? 0) + Math.max(0, at - since);
    }, id);
  }

  const passive = { capture: true, passive: true } as const;
  const listeners: [string, EventListener][] = [["keydown", onAction], ["input", onInput], ["pointermove", onPointerMove as EventListener], ["pointerdown", onPointerDown as EventListener], ["scroll", onScroll]];
  for (const [name, listener] of listeners) target.addEventListener(name, listener, passive);
  target.addEventListener("resize", onLayout);
  target.addEventListener("pagehide", onPageHide);
  target.document.addEventListener("visibilitychange", onLayout);
  // A session ending (idle, or found idle by this page) takes what is still held, through its end time.
  const stopSettling = holder.beforeEnd(settle);
  // A reload mid-turn: the unfinished turn is in the session's record, so the next action still ends it.
  holder.edit((summary) => { reading = isReading(summary); });

  return {
    /** An event passed through the capture wrapper. */
    onEvent(name: string, at: number, scope: Scope) {
      sync();
      if (name === "message_sent") finish(at, (summary) => {
        const ended = summary.turn.sentAt === undefined ? undefined : endTurn(summary, at, true);
        sendMessage(summary, at, scope);
        return ended;
      });
      else if (name === "answer_shown") {
        let started = false;
        commit((summary) => { started = showAnswer(summary, at); });
        // A regenerated answer before any action belongs to the same turn: reading carries on with whichever answer is on screen.
        if (started || reading) {
          if (!started) { accrue(at); watched?.observer?.disconnect(); watched?.resize?.disconnect(); watched = undefined; }
          reading = true;
          watchAnswer();
        }
      }
    },
    stop() {
      stopSettling();
      for (const [name, listener] of listeners) target.removeEventListener(name, listener, { capture: true });
      target.removeEventListener("resize", onLayout);
      target.removeEventListener("pagehide", onPageHide);
      target.document.removeEventListener("visibilitychange", onLayout);
      commit(() => {});
      stopReading();
    },
  };
}
