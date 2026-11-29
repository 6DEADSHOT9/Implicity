import { createContext, useContext, useEffect, useMemo, useRef, type ReactNode } from "react";
import validateEvent from "../contracts/event-validator.js";
import schema from "../../../contracts/schemas/index.json" with { type: "json" };
import type { Event } from "../contracts/generated";
import type { SkeletonEntry } from "./define-skeleton";
import { deviceClass, SECONDS_DECIMAL_PLACES } from "./capture-rules";
import { createSessionHolder, safeStore, watchSession, watchTabLifecycle, type SessionStamp } from "./capture-session";
import { watchSignals } from "./capture-watch";

type SharedField = "event_id" | "timestamp" | "contracts_version" | "session_id" | "conversation_id" | "kind" | "layout_version" | "registry_version" | "device_class" | "input_type";
export type EventName = Event["name"];
export type CapturedEvent<N extends EventName = EventName> = N extends EventName ? Omit<Extract<Event, { name: N }>, SharedField> : never;
export type CaptureSink = (event: CapturedEvent, producer?: string) => void;
/** The wrapper's own sink: session events carry the stamp of the session they belong to. */
type SessionCapture = (event: CapturedEvent, producer?: string, stamp?: SessionStamp, claim?: () => boolean) => boolean;
export type AppIdType = "command" | "kind" | "proposal" | "decision";
export type CaptureRegistry = { version: number; entries: ReadonlyMap<string, { meta: Pick<SkeletonEntry["meta"], "slots" | "defaultStates" | "commands"> }> };
/** `temporary` marks a temporary chat: nothing leaves the page, whoever produced it. */
export type CaptureContextValue = Pick<Event, "session_id" | "layout_version"> & Pick<Partial<Event>, "conversation_id" | "kind"> & { temporary?: boolean };

const CaptureContext = createContext<CaptureSink>(() => {});
function requireBrowserSession(): string { throw new Error("Chat requires a browser session"); }
const BrowserSessionContext = createContext(requireBrowserSession);
const builtInValidator = validateEvent as (event: unknown) => boolean;
const eventSchema = schema as unknown as { $defs: Record<string, { oneOf?: Array<{ $ref: string }>; properties?: Record<string, { const?: string }> }> };
const eventProperties = new Map<string, Set<string>>();
for (const { $ref } of eventSchema.$defs.Event.oneOf ?? []) {
  const definition = eventSchema.$defs[$ref.split("/").at(-1) ?? ""];
  const name = definition?.properties?.name?.const;
  if (!name || !definition.properties) continue;
  const keys = eventProperties.get(name) ?? new Set<string>();
  Object.keys(definition.properties).forEach((key) => keys.add(key));
  eventProperties.set(name, keys);
}
const excludedEvents = new Set(["widget_seen", "widget_used", "widget_pinned", "widget_dismissed", "media_played", "media_paused", "media_seeked", "media_replayed"]);
const coreKinds = new Set(["casual", "coding", "writing", "analysis", "other"]);
const emptyIds = { has: () => false };
const inputStates = new WeakMap<Window, { current: "mouse" | "touch" | "pen" | "none" }>();
let posthogInitialized = false;
let posthogClient: Promise<typeof import("posthog-js").default> | undefined;

export function getInputType(pointer: string | undefined): "mouse" | "touch" | "pen" | "none" {
  return pointer === "fine" ? "mouse" : pointer === "coarse" ? "touch" : "none";
}

export function createValidatedCapture({ context: contextSource, registry, send, ids }: {
  /** The shared context, or a getter read when each event is stamped. */
  context: CaptureContextValue | (() => CaptureContextValue);
  registry: CaptureRegistry;
  send: (event: Event, producer?: string) => void;
  ids: { has: (type: AppIdType, id: string) => boolean };
}) {
  let inputType: { current: "mouse" | "touch" | "pen" | "none" } = { current: "none" };
  if (typeof window !== "undefined") {
    inputType = inputStates.get(window) ?? { current: getInputType(window.matchMedia("(pointer: fine)").matches ? "fine" : window.matchMedia("(pointer: coarse)").matches ? "coarse" : "none") };
    if (!inputStates.has(window)) {
      inputStates.set(window, inputType);
      window.addEventListener("pointerdown", (event) => { inputType.current = ["mouse", "touch", "pen"].includes(event.pointerType) ? event.pointerType as typeof inputType.current : "mouse"; }, { passive: true, capture: true });
    }
  }
  const known = (kind: string) => coreKinds.has(kind) || ids.has("kind", kind);
  return (fields: CapturedEvent, producer?: string, stamp?: SessionStamp, claim?: () => boolean) => {
    const context = typeof contextSource === "function" ? contextSource() : contextSource;
    if (context.temporary || isExcludedEvent(fields.name)) return false;
    // A summary keeps its measurements when a Kind is not one this page knows (a late claim by another page): the Kind is left out.
    // The list itself is required: only a well-formed one is filtered, and any other shape is left for validation to reject.
    if (fields.name === "session_summary" && Array.isArray(fields.kinds) && fields.kinds.every((kind) => typeof kind === "string")) fields = { ...fields, kinds: [...new Set(fields.kinds.filter(known))] };
    if (typeof stamp?.scope?.kind === "string" && !known(stamp.scope.kind)) stamp = { ...stamp, scope: { ...stamp.scope, kind: undefined } };
    const sessionEvent = fields.name === "session_started" || fields.name === "session_ended" || fields.name === "session_summary";
    // An event stamped with its own scope (a turn summary) belongs to that conversation, not the page's current one.
    const own = stamp?.scope ?? (sessionEvent ? {} : context);
    const event = {
      ...roundSeconds(withoutSharedFields(fields)),
      event_id: crypto.randomUUID(),
      timestamp: new Date(stamp?.timestamp ?? Date.now()).toISOString(),
      contracts_version: 1,
      session_id: stamp?.session_id ?? context.session_id,
      ...(own.conversation_id ? { conversation_id: own.conversation_id } : {}),
      ...(own.kind ? { kind: own.kind } : {}),
      layout_version: context.layout_version,
      registry_version: registry.version,
      device_class: typeof window !== "undefined" ? deviceClass(window.innerWidth) : "desktop",
      input_type: inputType.current,
    } as Event;
    if (!builtInValidator(event) || !hasRegistryValues(event, registry, ids, producer)) return false;
    if (claim && !claim()) return false;
    send(event, producer);
    return true;
  };
}

export function isExcludedEvent(name: string) { return excludedEvents.has(name); }

const sharedFields: readonly SharedField[] = ["event_id", "timestamp", "contracts_version", "session_id", "conversation_id", "kind", "layout_version", "registry_version", "device_class", "input_type"];
/** Shared fields come only from the provider's context, never from the caller's payload. */
function withoutSharedFields(fields: CapturedEvent): CapturedEvent {
  const own = { ...fields } as Record<string, unknown>;
  for (const key of sharedFields) delete own[key];
  return own as CapturedEvent;
}

function hasRegistryValues(event: Event, registry: CaptureRegistry, ids: { has: (type: AppIdType, id: string) => boolean }, producer?: string) {
  if ("component" in event && event.component) {
    const entry = registry.entries.get(event.component);
    if (!entry) return false;
    if ("slot" in event && event.slot && !entry.meta.slots.includes(event.slot)) return false;
    if ("default_state" in event && !entry.meta.defaultStates.includes(event.default_state)) return false;
  }
  if ("slot" in event && event.slot && !("component" in event && event.component)) return false;
  if ("command" in event && event.command) {
    const command = event.command;
    // A named component owns its Commands; ShortcutChips may carry any declared built-in.
    // A skeleton that names no component passes its own id as the producer. App code that
    // names neither may send any declared built-in. Workflow Commands are app-minted ids.
    const owner = ("component" in event ? event.component : undefined) ?? producer;
    const declared = owner === undefined || owner === "ShortcutChips"
      ? [...registry.entries.values()].some(({ meta }) => meta.commands.includes(command))
      : registry.entries.get(owner)?.meta.commands.includes(command) ?? false;
    if (!declared && !ids.has("command", command)) return false;
  }
  if ("kinds" in event && event.kinds.some((kind) => !coreKinds.has(kind) && !ids.has("kind", kind))) return false;
  if ("kind" in event && typeof event.kind === "string" && !coreKinds.has(event.kind) && !ids.has("kind", event.kind)) return false;
  if ("proposal_id" in event && !ids.has("proposal", event.proposal_id)) return false;
  if ("decision_id" in event && !ids.has("decision", event.decision_id)) return false;
  return true;
}

export function CaptureProvider({ sink, children }: { sink: CaptureSink; children: ReactNode }) {
  return <CaptureContext.Provider value={sink}>{children}</CaptureContext.Provider>;
}

export function BrowserCaptureProvider({ children, registry, ids = emptyIds, temporary = false, enabled = true, sessionRequired = false, layoutVersion = 1, conversationId, kind }: {
  children: ReactNode;
  registry: CaptureRegistry;
  ids?: { has: (type: AppIdType, id: string) => boolean };
  temporary?: boolean;
  enabled?: boolean;
  sessionRequired?: boolean;
  layoutVersion?: number;
  conversationId?: string;
  kind?: string;
}) {
  // Chat needs a session id for message storage even when event capture is off.
  // Use tab-only storage in that case so another page never finds an unsent session.
  // A temporary chat never ends or replaces the captured session: the holder stays, and only the sink below is shut.
  const active = enabled && Boolean(import.meta.env.VITE_POSTHOG_API_KEY);
  /** What session events go through; a no-op whenever this provider is not mounted and active. */
  const captureRef = useRef<SessionCapture>(() => false);
  const liveRef = useRef<SessionCapture>(() => false);
  // A provider that starts temporary has no session yet; once there is one, a temporary chat keeps it.
  const everStored = useRef(false);
  if (!temporary) everStored.current = true;
  const ready = everStored.current;
  const signalsRef = useRef<ReturnType<typeof watchSignals>>(undefined);
  const holder = useMemo(() => {
    if (!ready || (!active && !sessionRequired)) return;
    const tab = safeStore(() => sessionStorage);
    if (!active) return createSessionHolder({ tab, shared: tab, lock: null, measure: false, emit: (_event, _stamp, claim) => claim?.() ?? true });
    return createSessionHolder({
      tab, shared: safeStore(() => localStorage), top: window.top === window,
      emit: (event, stamp, claim) => captureRef.current(event, undefined, stamp, claim),
    });
  }, [active, sessionRequired, ready]);
  const sink = useMemo<CaptureSink>(() => {
    if (!holder || !active) {
      captureRef.current = liveRef.current = () => false;
      return () => {};
    }
    const capture = createPostHogCapture(() => ({ session_id: holder.id, layout_version: layoutVersion, temporary, ...(conversationId ? { conversation_id: conversationId } : {}), ...(kind ? { kind } : {}) }), registry, ids);
    // Installed during render, because children's mount effects run before this provider's.
    captureRef.current = liveRef.current = capture;
    return (event, producer) => {
      if (temporary || event.name === "session_started" || event.name === "session_ended") return;
      holder.ensureActive();
      // One clock reading stamps the event and becomes the session's last event time.
      const at = Date.now();
      if (capture(event, producer, { session_id: holder.id, timestamp: at })) holder.recordEvent(at);
      // A turn is measured whether or not its event was accepted. Only a Kind the wrapper knows is kept with it.
      signalsRef.current?.onEvent(event.name, at, { ...(conversationId ? { conversation_id: conversationId } : {}), ...(kind && (coreKinds.has(kind) || ids.has("kind", kind)) ? { kind } : {}) });
    };
  }, [holder, active, temporary, layoutVersion, conversationId, kind, registry, ids]);
  useEffect(() => {
    // Not watched inside a temporary chat: its activity is not the session's, and its idle end waits.
    // The tab still releases its session at page hide, so a reload from there keeps it.
    if (holder && temporary) return watchTabLifecycle(holder);
    if (!holder) return;
    captureRef.current = liveRef.current;
    const stop = watchSession(holder);
    return () => {
      stop();
      // An end claim still waiting for its lock must not be marked sent by an unmounted provider.
      captureRef.current = () => false;
    };
  }, [holder, sink, temporary]);
  useEffect(() => {
    // Not in a temporary chat, whether or not the provider stays active for it: nothing there is measured.
    if (!holder || !active || temporary) return;
    // After the session's own listeners, so an input is counted on the session it starts or rotates to.
    const signals = watchSignals(holder, ({ fields, scope }, at) => {
      if (liveRef.current({ name: "turn_summary", ...fields }, undefined, { session_id: holder.id, timestamp: at, scope })) holder.recordEvent(at);
    });
    signalsRef.current = signals;
    return () => { signals.stop(); signalsRef.current = undefined; };
  }, [holder, active, temporary, sink]);
  // Messages of a temporary chat are stored under an id of their own, so they never join the captured session.
  const temporaryId = useRef<string>(undefined);
  const sessionId = useMemo(() => {
    if (temporary) return () => (temporaryId.current ??= crypto.randomUUID());
    if (!holder) return requireBrowserSession;
    return () => {
      holder.activity();
      return holder.id;
    };
  }, [holder, temporary]);
  return <BrowserSessionContext.Provider value={sessionId}><CaptureProvider sink={sink}>{children}</CaptureProvider></BrowserSessionContext.Provider>;
}

export function useBrowserSessionId() { return useContext(BrowserSessionContext); }

export function useCaptureSink() { return useContext(CaptureContext); }

/** A skeleton passes the union of the event names it declares in events.ts. */
export function useCapture<Declared extends EventName>(producer?: string) {
  const sink = useContext(CaptureContext);
  return { emit<N extends Declared>(name: N, fields: Omit<CapturedEvent<N>, "name">) { sink({ ...fields, name } as unknown as CapturedEvent, producer); } };
}

/** For tests: a sink that records every emitted event. */
export function recordingCapture() {
  const events: CapturedEvent[] = [];
  return { events, sink: (event: CapturedEvent) => void events.push(event) };
}

export function createPostHogCapture(context: CaptureContextValue | (() => CaptureContextValue), registry: CaptureRegistry, ids: { has: (type: AppIdType, id: string) => boolean }, config = { apiKey: import.meta.env.VITE_POSTHOG_API_KEY, apiHost: import.meta.env.VITE_POSTHOG_HOST || "http://127.0.0.1:18000" }): SessionCapture {
  const { apiKey, apiHost } = config;
  if (!apiKey) return () => false;
  posthogClient ??= import("posthog-js").then(({ default: client }) => {
    if (!posthogInitialized) {
      client.init(apiKey, postHogOptions(apiHost));
      posthogInitialized = true;
    }
    return client;
  });
  return createValidatedCapture({ context, registry, ids, send: (event) => {
    // Give the SDK the contract timestamp. The collector may adjust the store time for clock skew.
    const options = { timestamp: new Date(event.timestamp), ...(event.name === "session_ended" ? { send_instantly: true, transport: "sendBeacon" as const } : {}) };
    void posthogClient?.then((client) => client.capture(event.name, event as unknown as Record<string, unknown>, options));
  } });
}

export function postHogOptions(apiHost: string) {
  return {
    api_host: apiHost,
    autocapture: false,
    capture_pageview: false,
    capture_pageleave: false,
    disable_session_recording: true,
    advanced_disable_flags: true,
    disable_external_dependency_loading: true,
    persistence: "memory" as const,
    request_batching: false,
    before_send: sanitizePostHogEvent,
  };
}

export function sanitizePostHogEvent<T extends { properties: Record<string, unknown> }>(event: T | null): T | null {
  if (!event) return null;
  const properties = event.properties;
  const allowed = typeof properties.name === "string" ? eventProperties.get(properties.name) : undefined;
  if (!allowed) return null;
  const sanitized = Object.fromEntries(Object.entries(properties).filter(([key]) => allowed.has(key)));
  if (!builtInValidator(sanitized)) return null;
  event.properties = { ...sanitized, ...Object.fromEntries(Object.entries(properties).filter(([key]) => key === "token" || key === "distinct_id")) };
  delete (event as T & { $set?: unknown }).$set;
  delete (event as T & { $set_once?: unknown }).$set_once;
  return event;
}

function roundSeconds(fields: CapturedEvent): CapturedEvent {
  const rounded = { ...fields } as Record<string, unknown>;
  const precision = 10 ** SECONDS_DECIMAL_PLACES;
  for (const key of ["seconds_visible", "seconds_since_answer"]) {
    if (typeof rounded[key] === "number") rounded[key] = Math.round((rounded[key] as number) * precision) / precision;
  }
  return rounded as CapturedEvent;
}
