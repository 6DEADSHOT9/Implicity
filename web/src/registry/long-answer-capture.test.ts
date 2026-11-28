import { describe, expect, it, vi } from "vitest";
import { createValidatedCapture, registry, type CapturedEvent } from "./index";

const section = { component: "MessageBody", slot: "long_answer" } as const;

describe("long_answer feature clauses in docs/contracts.md", () => {
  it.each([
    ["expansion happened", { name: "section_expanded", ...section }],
    ["expansion could have happened", { name: "component_seen", default_state: "folded", seconds_visible: 3, ...section }],
    ["collapse happened", { name: "section_collapsed", ...section }],
    ["collapse could have happened", { name: "component_seen", default_state: "open", seconds_visible: 3, ...section }],
    ["occasion in either displayed state (folded)", { name: "component_seen", default_state: "folded", seconds_visible: 3, ...section }],
    ["occasion in either displayed state (open)", { name: "component_seen", default_state: "open", seconds_visible: 3, ...section }],
  ] satisfies [string, CapturedEvent][])("accepts %s through the real registry", (_clause, event) => {
    const send = vi.fn();
    const capture = createValidatedCapture({
      context: { session_id: "123e4567-e89b-42d3-a456-426614174000", layout_version: 1 },
      registry,
      send,
      ids: { has: () => false },
    });
    expect(capture(event)).toBe(true);
    expect(send).toHaveBeenCalledExactlyOnceWith(expect.objectContaining(event), undefined);
  });
});
