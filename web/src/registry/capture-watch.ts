import { SIGNALS } from "./capture-rules";
import { endTurn, isReading, keystroke, keystrokeKind, onScreen, sendMessage, showAnswer, type Scope, type Summary } from "./capture-signals";
import type { SessionHolder } from "./capture-session";

/** A text field whose keystrokes are timed: the Composer's. Only timing and the kind of edit are read, never the text. */
export const TYPING_SELECTOR = '[data-signal="typing"]';
const ANSWER_SELECTOR = '[data-slot="answer-content"]';
const INTERACTIVE = 'button, a[href], input, select, textarea, summary, [role="button"], [role="tab"], [role="checkbox"], [role="switch"], [role="menuitem"], [role="option"]';
const THRESHOLDS = Array.from({ length: 21 }, (_, index) => index / 20);

type TurnEnd = NonNullable<ReturnType<typeof endTurn>>;

/**
 * Feeds the session's summary state from the page (docs/contracts.md "Summary measurements (T19)").
 * Listeners are passive and read no key, key identity or text: a keystroke is its time and whether
 * it typed or deleted, from `inputType`. `onEvent` is told which accepted events passed through the
 * capture wrapper, since a message sent and an answer shown start and end the turn.
 */
export function watchSignals(holder: SessionHolder, emitTurn: (turn: TurnEnd, at: number) => void, { target = window, now = () => Date.now() }: { target?: Window; now?: () => number } = {}) {
  let distance = 0;
  let position: { x: number; y: number } | undefined;
  let over: { element: EventTarget | null; since: number } | undefined;
  let reading = false;
  let watched: { observer: IntersectionObserver; onScreen: boolean; since?: number } | undefined;
  const scrolls = new WeakMap<EventTarget, { top: number; up: number; counted: boolean }>();
  const pageVisible = () => target.document.visibilityState !== "hidden";

  /** Applies a change to the session's state, with the pointer distance walked since the last change. */
  function commit(change: (summary: Summary) => void) {
    const walked = distance;
    distance = 0;
    holder.edit((summary) => { summary.turn.pointer.distance += walked; change(summary); });
  }
  /** Adds the time on screen since the last sample, then restarts the clock if the answer is still on a visible page. */
  function accrue(at: number, change?: () => void) {
    if (!watched) return;
    const since = watched.since;
    change?.();
    watched.since = pageVisible() && watched.onScreen ? at : undefined;
    if (since !== undefined) commit((summary) => { summary.turn.reading.visible = (summary.turn.reading.visible ?? 0) + at - since; });
  }
  function stopReading() {
    watched?.observer.disconnect();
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
    const answer = [...target.document.querySelectorAll(ANSWER_SELECTOR)].at(-1);
    if (!answer || typeof IntersectionObserver === "undefined") return;
    const state: NonNullable<typeof watched> = { observer: undefined as unknown as IntersectionObserver, onScreen: false };
    state.observer = new IntersectionObserver((entries: IntersectionObserverEntry[]) => {
      const entry = entries.at(-1);
      if (!entry || watched !== state) return;
      accrue(now(), () => { state.onScreen = onScreen(entry); });
      const { top, height } = entry.boundingClientRect;
      const furthest = entry.isIntersecting && height > 0 ? Math.min(1, Math.max(0, (entry.intersectionRect.bottom - top) / height)) : 0;
      commit((summary) => {
        summary.turn.reading.visible ??= 0;
        summary.turn.reading.furthest = Math.max(summary.turn.reading.furthest, furthest);
      });
    }, { threshold: THRESHOLDS });
    watched = state;
    state.observer.observe(answer);
  }

  const onAction = () => { const at = now(); if (reading) finish(at, (summary) => endTurn(summary, at, true)); };
  const onInput = (event: Event) => {
    const field = event.target;
    if (!(field instanceof Element) || !field.matches(TYPING_SELECTOR)) return;
    const kind = keystrokeKind((event as InputEvent).inputType ?? "");
    if (!kind) return;
    const at = now();
    commit((summary) => keystroke(summary, at, kind === "delete"));
  };
  const onPointerMove = (event: PointerEvent) => {
    if (event.pointerType === "touch") return;
    if (position) distance += Math.hypot(event.clientX - position.x, event.clientY - position.y);
    position = { x: event.clientX, y: event.clientY };
    if (over?.element !== event.target) over = { element: event.target, since: now() };
  };
  const onPointerDown = (event: PointerEvent) => {
    const at = now();
    const element = event.target instanceof Element ? event.target : undefined;
    const interactive = element?.closest(INTERACTIVE);
    let hesitation = 0;
    let miss = 0;
    if (interactive && event.pointerType !== "touch" && over?.element === event.target && at - over.since >= SIGNALS.pointer.hesitation_seconds * 1000) hesitation = 1;
    if (!interactive) {
      const slop = SIGNALS.pointer.miss_slop_pixels;
      for (const candidate of target.document.querySelectorAll(INTERACTIVE)) {
        if ((candidate as HTMLButtonElement).disabled) continue;
        const { left, right, top, bottom, width, height } = candidate.getBoundingClientRect();
        if ((!width && !height) || (width >= SIGNALS.pointer.small_target_pixels && height >= SIGNALS.pointer.small_target_pixels)) continue;
        const { clientX: x, clientY: y } = event;
        if (x >= left - slop && x <= right + slop && y >= top - slop && y <= bottom + slop) { miss = 1; break; }
      }
    }
    over = { element: event.target, since: at };
    if (hesitation || miss) commit((summary) => { summary.turn.pointer.hesitations += hesitation; summary.turn.pointer.misses += miss; });
    onAction();
  };
  const onScroll = (event: Event) => {
    if (!reading) return;
    const source = event.target === target.document ? target.document.scrollingElement : event.target;
    if (!(source instanceof Element)) return;
    const top = source.scrollTop;
    const seen = scrolls.get(source) ?? { top: 0, up: 0, counted: false };
    scrolls.set(source, seen);
    const moved = top - seen.top;
    seen.top = top;
    if (moved > 0) { seen.up = 0; seen.counted = false; return; }
    seen.up -= moved;
    if (seen.up >= SIGNALS.reading.scroll_back_pixels && !seen.counted) {
      seen.counted = true;
      commit((summary) => { summary.turn.reading.scrollBacks += 1; });
    }
  };
  const onVisibility = () => { const at = now(); accrue(at); };
  const onPageHide = () => commit(() => {});

  const passive = { capture: true, passive: true } as const;
  const listeners: [string, EventListener][] = [["keydown", onAction], ["input", onInput], ["pointermove", onPointerMove as EventListener], ["pointerdown", onPointerDown as EventListener], ["scroll", onScroll]];
  for (const [name, listener] of listeners) target.addEventListener(name, listener, passive);
  target.document.addEventListener("visibilitychange", onVisibility);
  target.addEventListener("pagehide", onPageHide);

  // A reload mid-turn: the unfinished turn is in the session's record, so the next action still ends it.
  holder.edit((summary) => { reading = isReading(summary); });

  return {
    /** An event the capture wrapper accepted. */
    onEvent(name: string, at: number, scope: Scope) {
      if (name === "message_sent") finish(at, (summary) => {
        const ended = summary.turn.sentAt === undefined ? undefined : endTurn(summary, at, true);
        sendMessage(summary, at, scope);
        return ended;
      });
      else if (name === "answer_shown") {
        let started = false;
        commit((summary) => { started = showAnswer(summary, at); });
        if (started) { reading = true; watchAnswer(); }
      }
    },
    stop() {
      for (const [name, listener] of listeners) target.removeEventListener(name, listener, { capture: true });
      target.document.removeEventListener("visibilitychange", onVisibility);
      target.removeEventListener("pagehide", onPageHide);
      commit(() => {});
      stopReading();
    },
  };
}
