// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import schema from "../../contracts/schemas/index.json" with { type: "json" };
import type { Consent } from "../src/contracts/generated";
import { FirstRun } from "../src/onboarding";

const app = <p>The chat</p>;
const interactive = "button, input, select, textarea, a[href], summary, [tabindex], [contenteditable]:not([contenteditable=false]), [role=textbox], [role=combobox], [role=radio], [role=checkbox], [role=slider], [role=spinbutton]";

// The server keeps the one answer, so every browser reads it from there (GET and PUT /consent).
let saved: Consent | undefined;
let puts: unknown[];
let failures: { get?: "network" | 500; put?: "network" | 500 };
const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
beforeEach(() => {
  saved = undefined;
  puts = [];
  failures = {};
  localStorage.clear();
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    expect(url).toBe("/consent");
    const method = init?.method ?? "GET";
    const failure = method === "PUT" ? failures.put : failures.get;
    if (failure === "network") throw new TypeError("Failed to fetch");
    if (failure === 500) return reply({ detail: "broken" }, 500);
    if (method === "PUT") { puts.push(JSON.parse(String(init!.body))); saved = puts.at(-1) as Consent; return reply(saved); }
    return saved ? reply(saved) : reply({ detail: "Consent has not been given" }, 404);
  }));
});
afterEach(() => vi.unstubAllGlobals());

describe("first run", () => {
  it("shows a short intro, then one consent screen with three switches that are all on", async () => {
    const user = userEvent.setup();
    render(<FirstRun>{app}</FirstRun>);
    await user.click(await screen.findByRole("button", { name: "Continue" }));
    const switches = screen.getAllByRole("switch");
    expect(switches.map((item) => item.getAttribute("aria-checked"))).toEqual(["true", "true", "true"]);
    // Each switch is explained in one line.
    for (const item of switches) expect(document.getElementById(item.getAttribute("aria-describedby")!)!.textContent!.length).toBeGreaterThan(0);
    for (const name of ["Memory", "Deleted drafts", "State inference"]) expect(screen.getByRole("switch", { name })).toBeTruthy();
    expect(screen.getByText(/typing profile is kept/i)).toBeTruthy();
    // It asks nothing else: every interactive control, editable ones included, is one of the three
    // switches or Start, and the keyboard visits exactly those, in that order.
    const named = (control: Element) => `${control.getAttribute("role") ?? (control.matches("[contenteditable]") ? "textbox" : control.tagName.toLowerCase())}:${control.getAttribute("aria-label") || control.textContent || document.querySelector(`label[for="${control.id}"]`)?.textContent}`;
    const expected = ["switch:Memory", "switch:Deleted drafts", "switch:State inference", "button:Start"];
    expect([...document.querySelectorAll(interactive)].map(named)).toEqual(expected);
    const visited: string[] = [];
    for (let stop = 0; stop < expected.length + 1; stop += 1) {
      await user.tab();
      if (document.activeElement === document.body) break;
      visited.push(named(document.activeElement!));
    }
    expect(visited).toEqual(expected);
  });

  it("saves the choices on the server, then opens the app, and a second browser is never asked again", async () => {
    const user = userEvent.setup();
    const { unmount } = render(<FirstRun>{app}</FirstRun>);
    await user.click(await screen.findByRole("button", { name: "Continue" }));
    await user.click(screen.getByRole("switch", { name: "Deleted drafts" }));
    await user.click(screen.getByRole("button", { name: "Start" }));
    expect(await screen.findByText("The chat")).toBeTruthy();
    expect(puts).toEqual([{ memory: true, deleted_drafts: false, state_inference: true }]);
    // What is sent has exactly the shape of the shared Consent schema.
    expect(Object.keys(puts[0] as object).sort()).toEqual([...schema.$defs.Consent.required].sort());
    // Nothing is kept in this browser: a different browser has empty storage and reads the server.
    expect(localStorage.length).toBe(0);
    unmount();
    render(<FirstRun>{app}</FirstRun>);
    expect(await screen.findByText("The chat")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Continue" })).toBeNull();
  });

  it("does not finish onboarding when the choices cannot be saved, and finishes once they can", async () => {
    const user = userEvent.setup();
    failures.put = 500;
    render(<FirstRun>{app}</FirstRun>);
    await user.click(await screen.findByRole("button", { name: "Continue" }));
    await user.click(screen.getByRole("switch", { name: "Memory" }));
    await user.click(screen.getByRole("button", { name: "Start" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/could not be saved/i);
    expect(screen.queryByText("The chat")).toBeNull();
    // Recoverable: the choices are still on screen and Start tries again.
    expect(screen.getByRole("switch", { name: "Memory" }).getAttribute("aria-checked")).toBe("false");
    failures.put = "network";
    await user.click(screen.getByRole("button", { name: "Start" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/could not be saved/i);
    expect(screen.queryByText("The chat")).toBeNull();
    failures.put = undefined;
    await user.click(screen.getByRole("button", { name: "Start" }));
    expect(await screen.findByText("The chat")).toBeTruthy();
    expect(saved?.memory).toBe(false);
  });

  it("does not open the app, or claim onboarding is done, when the server cannot say what was chosen", async () => {
    const user = userEvent.setup();
    failures.get = "network";
    render(<FirstRun>{app}</FirstRun>);
    expect((await screen.findByRole("alert")).textContent).toMatch(/could not be loaded/i);
    expect(screen.queryByText("The chat")).toBeNull();
    expect(screen.queryByRole("button", { name: "Continue" })).toBeNull();
    failures.get = undefined;
    saved = { memory: true, deleted_drafts: true, state_inference: false };
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("The chat")).toBeTruthy();
  });
});
