import { describe, expect, it, vi } from "vitest";
import { createValidatedCapture, getInputType, isExcludedEvent, sanitizePostHogEvent, type CaptureRegistry } from "./capture";

const context = { session_id: "123e4567-e89b-42d3-a456-426614174000", layout_version: 1 };
const registry: CaptureRegistry = { version: 7, entries: new Map([
  ["Details", { meta: { slots: ["details"], defaultStates: ["folded", "open"], commands: [] } }],
  ["Composer", { meta: { slots: [], defaultStates: ["empty"], commands: ["search"] } }],
  ["ShortcutChips", { meta: { slots: [], defaultStates: ["suggested"], commands: ["copy_answer", "regenerate_answer"] } }],
]) };

describe("validated capture", () => {
  it("maps initial pointer capabilities to the closed input vocabulary", () => {
    expect(["fine", "coarse", "none", undefined].map(getInputType)).toEqual(["mouse", "touch", "none", "none"]);
  });

  it("keeps Stage 4 widget and media events excluded even when schemas add them", () => {
    expect(["widget_seen", "widget_used", "widget_pinned", "widget_dismissed", "media_played", "media_paused", "media_seeked", "media_replayed"].every(isExcludedEvent)).toBe(true);
  });

  it("adds shared fields to an accepted event", () => {
    const send = vi.fn();
    const capture = createValidatedCapture({ context, registry, send, ids: { has: () => false } });
    expect(capture({ name: "search_used" })).toBe(true);
    expect(send.mock.calls[0][0]).toEqual(expect.objectContaining({
      name: "search_used", session_id: context.session_id, layout_version: 1,
      contracts_version: 1, registry_version: 7, device_class: expect.any(String), input_type: expect.any(String),
    }));
  });

  // Each case starts from a base event shown to be accepted, then adds exactly one bad field.
  it.each([
    ["message text", { name: "message_sent", length_bucket: "short", attachment_count: 0 }, undefined, { message: "private text" }],
    ["the key pressed", { name: "shortcut_used", command: "copy_answer" }, "ShortcutChips", { key: "Control+C" }],
    ["a file name", { name: "attachment_added", type: "image" }, undefined, { filename: "private.png" }],
  ] as const)("rejects %s added to an otherwise valid event", (_label, base, producer, bad) => {
    const send = vi.fn();
    const capture = createValidatedCapture({ context, registry, send, ids: { has: () => false } });
    expect(capture(base as never, producer)).toBe(true);
    expect(capture({ ...base, ...bad } as never, producer)).toBe(false);
    expect(send).toHaveBeenCalledTimes(1);
  });

  it("rejects a slot that names no component, from an accepted base event", () => {
    const capture = createValidatedCapture({ context, registry, send: vi.fn(), ids: { has: () => false } });
    for (const [name, slot] of [["search_used", "my-bank-password-hunter2"], ["message_sent", "tell_alice_i_am_leaving"], ["attachment_added", "divorce-papers_pdf"], ["shortcut_used", "ctrl-shift-k"]] as const) {
      const base = name === "message_sent" ? { length_bucket: "short", attachment_count: 0 } : name === "attachment_added" ? { type: "document" } : name === "shortcut_used" ? { command: "search" } : {};
      expect(capture({ name, ...base } as never, name === "shortcut_used" ? "ShortcutChips" : undefined)).toBe(true);
      expect(capture({ name, ...base, slot } as never, name === "shortcut_used" ? "ShortcutChips" : undefined)).toBe(false);
    }
  });

  it("rejects an unknown custom kind in the shared kind field unless the app minted it", () => {
    const customKind = "kind_123e4567-e89b-42d3-a456-426614174000";
    const known = createValidatedCapture({ context: { ...context, kind: customKind }, registry, send: vi.fn(), ids: { has: (type, id) => type === "kind" && id === customKind } });
    expect(known({ name: "search_used" })).toBe(true);
    const unknown = createValidatedCapture({ context: { ...context, kind: customKind }, registry, send: vi.fn(), ids: { has: () => false } });
    expect(unknown({ name: "search_used" })).toBe(false);
  });

  it("takes shared identity only from the provider context, never from the event payload", () => {
    const raw = { conversation_id: "323e4567-e89b-42d3-a456-426614174000", kind: "coding", session_id: "423e4567-e89b-42d3-a456-426614174000", layout_version: 99 };
    const send = vi.fn();
    const withoutConversation = createValidatedCapture({ context, registry, send, ids: { has: () => false } });
    expect(withoutConversation({ name: "search_used", ...raw } as never)).toBe(true);
    expect(send.mock.calls[0][0]).not.toHaveProperty("conversation_id");
    expect(send.mock.calls[0][0]).not.toHaveProperty("kind");
    expect(send.mock.calls[0][0]).toMatchObject({ session_id: context.session_id, layout_version: 1 });
    const appConversation = "223e4567-e89b-42d3-a456-426614174000";
    const withConversation = createValidatedCapture({ context: { ...context, conversation_id: appConversation }, registry, send, ids: { has: () => false } });
    expect(withConversation({ name: "search_used", ...raw } as never)).toBe(true);
    expect(send.mock.calls[1][0]).toMatchObject({ conversation_id: appConversation, session_id: context.session_id });
  });

  it("passes the shared conversation and kind fields through validation", () => {
    const send = vi.fn();
    const capture = createValidatedCapture({ context: { ...context, conversation_id: "223e4567-e89b-42d3-a456-426614174000", kind: "coding" }, registry, send, ids: { has: () => false } });
    expect(capture({ name: "search_used" })).toBe(true);
    expect(send.mock.calls[0][0]).toEqual(expect.objectContaining({ conversation_id: "223e4567-e89b-42d3-a456-426614174000", kind: "coding" }));
  });

  it("accepts only registry-owned fixed values and app-verified opaque ids", () => {
    const send = vi.fn();
    const capture = createValidatedCapture({ context, registry, send, ids: { has: (_kind, id) => id === "cmd_123e4567-e89b-42d3-a456-426614174000" } });
    expect(capture({ name: "component_seen", component: "Details", slot: "details", default_state: "folded", seconds_visible: 3.16 })).toBe(true);
    expect(send.mock.calls[0][0]).toEqual(expect.objectContaining({ seconds_visible: 3.2 }));
    expect(capture({ name: "component_seen", component: "Details", slot: "invented", default_state: "folded", seconds_visible: 3 })).toBe(false);
    expect(capture({ name: "component_seen", component: "Details", slot: "details", default_state: "made_up", seconds_visible: 3 })).toBe(false);
    expect(capture({ name: "shortcut_used", command: "cmd_123e4567-e89b-42d3-a456-426614174000" }, "ShortcutChips")).toBe(true);
    expect(capture({ name: "shortcut_used", command: "cmd_123e4567-e89b-42d3-a456-426614174001" }, "ShortcutChips")).toBe(false);
    expect(capture({ name: "shortcut_used", command: "search" }, "ShortcutChips")).toBe(true);
    expect(capture({ name: "shortcut_used", command: "search" }, "Composer")).toBe(true);
    expect(capture({ name: "shortcut_used", command: "copy_answer" }, "ShortcutChips")).toBe(true);
    expect(capture({ name: "shortcut_used", command: "copy_answer" }, "Composer")).toBe(false);
    expect(send).toHaveBeenCalledTimes(5);
  });

  it("checks a Command against the component the event names, whatever producer is passed", () => {
    const capture = createValidatedCapture({ context, registry, send: vi.fn(), ids: { has: () => false } });
    expect(capture({ name: "shortcut_used", component: "Composer", command: "search" }, "ShortcutChips")).toBe(true);
    expect(capture({ name: "shortcut_used", component: "Details", command: "search" }, "ShortcutChips")).toBe(false);
    expect(capture({ name: "shortcut_used", component: "Details", command: "search" }, "Composer")).toBe(false);
    expect(capture({ name: "shortcut_used", component: "ShortcutChips", command: "search" }, "Composer")).toBe(true);
  });

  it("lets app code that names no component or producer send any declared built-in or app-minted Command", () => {
    const workflow = "cmd_123e4567-e89b-42d3-a456-426614174000";
    const capture = createValidatedCapture({ context, registry, send: vi.fn(), ids: { has: (type, id) => type === "command" && id === workflow } });
    expect(capture({ name: "message_sent", length_bucket: "short", attachment_count: 0, command: "copy_answer" })).toBe(true);
    expect(capture({ name: "shortcut_used", command: "search" })).toBe(true);
    expect(capture({ name: "setting_changed", dimension: "shortcut_chips", value: "on", command: "search" } as never)).toBe(true);
    expect(capture({ name: "setting_changed", dimension: "shortcut_chips", value: "on", command: workflow } as never)).toBe(true);
    expect(capture({ name: "shortcut_used", command: "not_declared" })).toBe(false);
    expect(capture({ name: "setting_changed", dimension: "shortcut_chips", value: "on", command: "not_declared" } as never)).toBe(false);
  });

  it("strips SDK-added properties and revalidates the final event", () => {
    const event = { properties: { name: "search_used", event_id: "123e4567-e89b-42d3-a456-426614174000", timestamp: "2026-11-28T00:00:00.000Z", contracts_version: 1, session_id: context.session_id, layout_version: 1, registry_version: 7, device_class: "desktop", input_type: "none", token: "test-token", distinct_id: "test-id", $current_url: "/private-message", filename: "private.png", key: "Control+C" }, $set: { email: "secret" }, $set_once: { email: "secret" } };
    expect(sanitizePostHogEvent(event)).toBe(event);
    expect(event.properties).not.toHaveProperty("$current_url");
    expect(event.properties).not.toHaveProperty("filename");
    expect(event.properties).not.toHaveProperty("key");
    expect(event.properties).toMatchObject({ token: "test-token", distinct_id: "test-id" });
    expect(event).not.toHaveProperty("$set");
    expect(event).not.toHaveProperty("$set_once");
  });

  it("strips message text from a valid event and drops an event that is invalid without it", () => {
    const valid = { name: "message_sent", event_id: "123e4567-e89b-42d3-a456-426614174000", timestamp: "2026-11-28T00:00:00.000Z", contracts_version: 1, session_id: context.session_id, layout_version: 1, registry_version: 7, device_class: "desktop", input_type: "none", length_bucket: "short", attachment_count: 0 };
    expect(sanitizePostHogEvent({ properties: { ...valid } })?.properties).toEqual(valid);
    expect(sanitizePostHogEvent({ properties: { ...valid, message: "private text" } })?.properties).toEqual(valid);
    const { length_bucket: _dropped, ...incomplete } = valid;
    expect(sanitizePostHogEvent({ properties: { ...incomplete, message: "private text" } })).toBeNull();
  });

  it("checks every custom kind in a session summary and proposal and decision ids", () => {
    const customKind = "kind_123e4567-e89b-42d3-a456-426614174000";
    const proposalId = "prop_123e4567-e89b-42d3-a456-426614174000";
    const decisionId = "dec_123e4567-e89b-42d3-a456-426614174000";
    const acceptedIds = { has: (type: string, id: string) => (type === "kind" && id === customKind) || (type === "proposal" && id === proposalId) || (type === "decision" && id === decisionId) };
    const send = vi.fn();
    const capture = createValidatedCapture({ context, registry, send, ids: acceptedIds });
    const summary = { name: "session_summary", duration: 60, active_time: 30, turns: 1, kinds: ["coding", customKind, "kind_223e4567-e89b-42d3-a456-426614174000"], local_hour_bucket: "morning", day_type: "weekday", typing: { composing_time: 10, mean_key_gap: 1, key_gap_spread: 0, burst_count: 1, pause_count: 0, backspace_rate: 0 } } as const;
    // A Kind this page does not know is left out of a summary; its measurements are kept.
    expect(capture(summary as never)).toBe(true);
    expect(send.mock.calls[0][0].kinds).toEqual(["coding", customKind]);
    expect(capture({ ...summary, kinds: ["coding", customKind, "coding"] } as never)).toBe(true);
    expect(send.mock.calls[1][0].kinds).toEqual(["coding", customKind]);
    // The list itself is required: a missing, null or non-array one is rejected, not thrown on.
    send.mockClear();
    for (const kinds of [undefined, null, "coding", { length: 1 }, ["coding", 5]]) {
      expect(capture({ ...summary, kinds } as never)).toBe(false);
    }
    const { kinds: _omitted, ...withoutKinds } = summary;
    expect(capture(withoutKinds as never)).toBe(false);
    expect(send).not.toHaveBeenCalled();
    expect(capture({ name: "proposal_shown", proposal_id: proposalId, proposal_type: "look" })).toBe(true);
    expect(capture({ name: "proposal_shown", proposal_id: "prop_223e4567-e89b-42d3-a456-426614174000", proposal_type: "look" })).toBe(false);
    expect(capture({ name: "change_shown", decision_id: decisionId })).toBe(true);
    expect(capture({ name: "change_shown", decision_id: "dec_223e4567-e89b-42d3-a456-426614174000" })).toBe(false);
  });
});
