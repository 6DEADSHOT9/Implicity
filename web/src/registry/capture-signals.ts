import { SEEN_VISIBLE_RATIO, SIGNALS } from "./capture-rules";
import type { CapturedEvent } from "./capture";

/**
 * The measurements behind turn and session summaries (docs/contracts.md "Summary measurements (T19)").
 * Everything here is plain numbers, so a session's state can sit in the session record and a later
 * page can still send the summary of a tab that closed. No key, key identity or text is ever stored.
 * Times are epoch milliseconds in state and seconds on the wire.
 */
export type Typing = { keys: number; deletes: number; last?: number; run: number; bursts: number; pauses: number; composing: number; gaps: number; gapSum: number; gapSumSq: number };
export type Scope = { conversation_id?: string; kind?: string };
type Reading = { answerAt?: number; nextAt?: number; visible: number | null; furthest: number; scrollBacks: number };
type Turn = { sentAt?: number; typing?: Typing; scope?: Scope; reading: Reading; pointer: { distance: number; hesitations: number; misses: number } };
export type Summary = { startedAt: number; typing: Typing; message: Typing; turns: number; kinds: string[]; inputs: number; lastInput?: number; active: number; turn: Turn };
export type SummaryEvent = CapturedEvent<"turn_summary"> | CapturedEvent<"session_summary">;

const places = SIGNALS.decimal_places;
const round = (value: number, digits: number) => Math.round(value * 10 ** digits) / 10 ** digits;
const seconds = (milliseconds: number) => round(Math.max(0, milliseconds) / 1000, places.seconds);

const emptyTyping = (): Typing => ({ keys: 0, deletes: 0, run: 0, bursts: 0, pauses: 0, composing: 0, gaps: 0, gapSum: 0, gapSumSq: 0 });
const emptyTurn = (): Turn => ({ reading: { visible: null, furthest: 0, scrollBacks: 0 }, pointer: { distance: 0, hesitations: 0, misses: 0 } });
export const emptySummary = (startedAt: number): Summary => ({ startedAt, typing: emptyTyping(), message: emptyTyping(), turns: 0, kinds: [], inputs: 0, active: 0, turn: emptyTurn() });

/** The edit a keystroke made, from `inputType` alone: typing and deleting count, paste, cut, undo and IME updates do not. */
export function keystrokeKind(inputType: string): "insert" | "delete" | undefined {
  if (/^insert(Text|LineBreak|Paragraph)$/.test(inputType)) return "insert";
  return /^delete(Content|Word|SoftLine|HardLine)(Backward|Forward)$/.test(inputType) ? "delete" : undefined;
}

function addKeystroke(typing: Typing, at: number, deletion: boolean) {
  if (typing.last === undefined) typing.run = 1;
  else {
    const gap = Math.max(0, at - typing.last) / 1000;
    typing.composing += Math.min(gap, SIGNALS.typing.composing_gap_cap_seconds);
    if (gap >= SIGNALS.typing.pause_seconds) {
      typing.pauses += 1;
      typing.run = 1;
    } else {
      typing.gaps += 1;
      typing.gapSum += gap;
      typing.gapSumSq += gap * gap;
      typing.run += 1;
      if (typing.run === SIGNALS.typing.burst_min_keystrokes) typing.bursts += 1;
    }
  }
  typing.last = at;
  typing.keys += 1;
  if (deletion) typing.deletes += 1;
}

export const keystroke = (summary: Summary, at: number, deletion: boolean) => addKeystroke(summary.message, at, deletion);

/** Pools a sent message's typing into the session's. Samples never cross a message boundary. */
function pool(into: Typing, from: Typing) {
  for (const key of ["keys", "deletes", "bursts", "pauses", "composing", "gaps", "gapSum", "gapSumSq"] as const) into[key] += from[key];
}

/** Any input the session's activity listener hears. Each one adds the time since the last, up to a cap. */
export function recordInput(summary: Summary, at: number) {
  if (summary.lastInput !== undefined) summary.active += Math.min(Math.max(0, at - summary.lastInput), SIGNALS.session.active_gap_cap_seconds * 1000);
  summary.lastInput = at;
  summary.inputs += 1;
}

export function typingStats(typing: Typing) {
  const mean = typing.gaps ? typing.gapSum / typing.gaps : null;
  const spread = mean === null ? null : Math.sqrt(Math.max(0, typing.gapSumSq / typing.gaps - mean * mean));
  return {
    composing_time: typing.keys ? round(typing.composing, places.seconds) : null,
    mean_key_gap: mean === null ? null : round(mean, places.key_gap_seconds),
    key_gap_spread: spread === null ? null : round(spread, places.key_gap_seconds),
    burst_count: typing.bursts,
    pause_count: typing.pauses,
    backspace_rate: typing.keys ? round(typing.deletes / typing.keys, places.ratio) : null,
  };
}

/** A message goes out: its typing becomes the turn's and joins the session's. A draft never sent joins neither. */
export function sendMessage(summary: Summary, at: number, scope: Scope) {
  summary.turns += 1;
  if (scope.kind && !summary.kinds.includes(scope.kind)) summary.kinds.push(scope.kind);
  summary.turn.sentAt = at;
  summary.turn.typing = summary.message;
  summary.turn.scope = scope;
  pool(summary.typing, summary.message);
  summary.message = emptyTyping();
}

/** The answer has finished rendering. Returns whether a turn is now being read. */
export function showAnswer(summary: Summary, at: number) {
  const turn = summary.turn;
  if (turn.sentAt === undefined || turn.reading.answerAt !== undefined) return false;
  turn.reading.answerAt = at;
  return true;
}

export const isReading = (summary: Summary) => summary.turn.reading.answerAt !== undefined && summary.turn.reading.nextAt === undefined;

/** Whether an entry from an IntersectionObserver counts as on screen: half visible, or covering half the screen. */
export function onScreen(entry: Pick<IntersectionObserverEntry, "intersectionRatio" | "intersectionRect" | "rootBounds">) {
  return entry.intersectionRatio >= SEEN_VISIBLE_RATIO || (!!entry.rootBounds && entry.rootBounds.height > 0 && entry.intersectionRect.height >= SEEN_VISIBLE_RATIO * entry.rootBounds.height);
}

/**
 * Ends the turn being tracked and returns its summary, or nothing when no message was sent in it.
 * `byAction` is true when the person did something that ends it, which is the end of the wait after the answer.
 */
export function endTurn(summary: Summary, at: number, byAction: boolean) {
  const turn = summary.turn;
  summary.turn = emptyTurn();
  if (turn.sentAt === undefined) return;
  const reading = turn.reading;
  if (byAction && reading.answerAt !== undefined && reading.nextAt === undefined) reading.nextAt = at;
  const fields: Omit<CapturedEvent<"turn_summary">, "name"> = {
    typing: typingStats(turn.typing ?? emptyTyping()),
    reading: {
      time_on_answer: reading.visible === null ? null : seconds(reading.visible),
      furthest_point: round(reading.furthest, places.furthest_point),
      scroll_backs: reading.scrollBacks,
      time_before_next_action: reading.answerAt !== undefined && reading.nextAt !== undefined ? seconds(reading.nextAt - reading.answerAt) : null,
    },
    pointer: { distance_travelled: Math.round(turn.pointer.distance), hesitations: turn.pointer.hesitations, misses_on_small_targets: turn.pointer.misses },
  };
  return { fields, scope: turn.scope ?? {} };
}

/** What a session leaves behind when it ends at `at`: its unfinished turn, then its own summary. */
export function endSummaries(summary: Summary, at: number, start: { local_hour_bucket: CapturedEvent<"session_summary">["local_hour_bucket"]; day_type: CapturedEvent<"session_summary">["day_type"] }) {
  const turn = endTurn(summary, at, false);
  const session: SummaryEvent = {
    name: "session_summary",
    duration: seconds(at - summary.startedAt),
    active_time: summary.inputs ? seconds(summary.active) : null,
    turns: summary.turns,
    kinds: summary.kinds as CapturedEvent<"session_summary">["kinds"],
    ...start,
    typing: typingStats(summary.typing),
  };
  return [...(turn ? [{ event: { name: "turn_summary", ...turn.fields } as SummaryEvent, scope: turn.scope }] : []), { event: session, scope: undefined }];
}
