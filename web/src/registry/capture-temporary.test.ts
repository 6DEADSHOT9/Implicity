import { describe, expect, it, vi } from "vitest";
import schema from "../../../contracts/schemas/index.json" with { type: "json" };
import { createValidatedCapture, type CaptureRegistry } from "./capture";

// Stand in for a schema that accepts everything, so only the temporary-chat rule can refuse an event.
vi.mock("../contracts/event-validator.js", () => ({ default: () => true }));

const registry: CaptureRegistry = { version: 7, entries: new Map() };
const session = { session_id: "123e4567-e89b-42d3-a456-426614174000", layout_version: 1 };
const defs = (schema as unknown as { $defs: Record<string, { oneOf?: Array<{ $ref: string }>; properties?: { name?: { const?: string } } }> }).$defs;
const names = defs.Event.oneOf!.map(({ $ref }) => defs[$ref.split("/").at(-1)!].properties!.name!.const!);

describe("temporary chat on the capture path", () => {
  it("lets no event of the vocabulary leave, whichever producer sends it", () => {
    const send = vi.fn();
    const capture = createValidatedCapture({ context: { ...session, temporary: true }, registry, send, ids: { has: () => true } });
    expect(names.length).toBeGreaterThan(20);
    for (const name of names) {
      for (const producer of [undefined, "Composer", "session"]) expect(capture({ name } as never, producer), `${name} from ${producer}`).toBe(false);
    }
    expect(send).not.toHaveBeenCalled();
  });

  it("stops events from the moment the chat becomes temporary and resumes when it ends", () => {
    const send = vi.fn();
    let temporary = false;
    const capture = createValidatedCapture({ context: () => ({ ...session, temporary }), registry, send, ids: { has: () => true } });
    expect(capture({ name: "search_used" })).toBe(true);
    temporary = true;
    expect(capture({ name: "search_used" })).toBe(false);
    temporary = false;
    expect(capture({ name: "search_used" })).toBe(true);
    expect(send).toHaveBeenCalledTimes(2);
  });
});
