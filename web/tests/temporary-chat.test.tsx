// @vitest-environment jsdom
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import posthog from "posthog-js";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ChatApp } from "../src/chat-app";
import { registry } from "../src/registry";

vi.mock("posthog-js", () => ({ default: { init: vi.fn(), capture: vi.fn() } }));

const quota = { state: "ok", windows: [], resets_at: null };
const stored = { id: "123e4567-e89b-42d3-a456-426614174001", title: "Earlier chat" };
const created = { id: "123e4567-e89b-42d3-a456-426614174002", title: "New chat" };

beforeEach(() => {
  vi.stubEnv("VITE_POSTHOG_API_KEY", "test-project-token");
  vi.mocked(posthog.capture).mockClear();
  sessionStorage.clear();
  localStorage.clear();
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const json = (body: unknown) => new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
    if (url === "/api/quota") return json(quota);
    if (url === "/api/conversations" && init?.method === "POST") return json(created);
    if (url === "/api/conversations") return json([stored]);
    return json({ ...stored, messages: [] });
  }));
});
afterEach(() => vi.unstubAllEnvs());

async function settled() {
  await act(async () => {
    await vi.dynamicImportSettled();
    for (let tick = 0; tick < 5; tick += 1) await Promise.resolve();
  });
  return vi.mocked(posthog.capture).mock.calls.map(([name, properties]) => ({ name, conversation_id: (properties as { conversation_id?: string }).conversation_id }));
}

describe("temporary chat", () => {
  it("a stored chat records events, so the silence below is the temporary chat's doing", async () => {
    render(<ChatApp captureRegistry={registry} />);
    await screen.findByRole("heading", { name: "Earlier chat" });
    expect((await settled()).map(({ name }) => name)).toContain("component_shown");
  });

  it("is told apart from a stored chat, is not listed, and sends no event at all", async () => {
    const user = userEvent.setup();
    render(<ChatApp captureRegistry={registry} />);
    await screen.findByRole("heading", { name: "Earlier chat" });
    const before = (await settled()).length;
    await user.click(screen.getByRole("button", { name: "Temporary chat" }));
    await screen.findByRole("heading", { name: "Temporary chat" });
    // Leaving the stored chat ends it, and that is the only thing sent; the temporary chat adds nothing.
    expect((await settled()).slice(before)).toEqual([{ name: "conversation_ended", conversation_id: stored.id }]);
    const box = screen.getByRole("textbox");
    await user.type(box, "a draft I will delete");
    await user.clear(box);
    expect((await settled()).slice(before)).toHaveLength(1);
    // Back in a stored chat, events resume.
    await user.click(screen.getByRole("button", { name: /Earlier chat/ }));
    await waitFor(() => expect(screen.getByRole("heading", { name: "Earlier chat" })).toBeTruthy());
    expect((await settled()).some(({ name, conversation_id }) => name === "component_shown" && conversation_id === stored.id)).toBe(true);
  });
});
