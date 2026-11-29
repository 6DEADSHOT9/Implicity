// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CONSENT_KEY, FirstRun } from "../src/onboarding";

const app = <p>The chat</p>;
const interactive = "button, input, select, textarea, a[href], summary, [tabindex], [contenteditable]:not([contenteditable=false]), [role=textbox], [role=combobox], [role=radio], [role=checkbox], [role=slider], [role=spinbutton]";
beforeEach(() => localStorage.clear());

describe("first run", () => {
  it("shows a short intro, then one consent screen with three switches that are all on", async () => {
    const user = userEvent.setup();
    render(<FirstRun>{app}</FirstRun>);
    expect(screen.queryByRole("switch")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Continue" }));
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

  it("records the choices, then opens the app and never asks again", async () => {
    const user = userEvent.setup();
    const { unmount } = render(<FirstRun>{app}</FirstRun>);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await user.click(screen.getByRole("switch", { name: "Deleted drafts" }));
    await user.click(screen.getByRole("button", { name: "Start" }));
    expect(screen.getByText("The chat")).toBeTruthy();
    expect(JSON.parse(localStorage.getItem(CONSENT_KEY)!)).toEqual({ memory: true, deleted_drafts: false, state_inference: true });
    unmount();
    render(<FirstRun>{app}</FirstRun>);
    expect(screen.getByText("The chat")).toBeTruthy();
  });

  it("asks again when the saved choices are unreadable", () => {
    localStorage.setItem(CONSENT_KEY, '{"memory":true}');
    render(<FirstRun>{app}</FirstRun>);
    expect(screen.getByRole("button", { name: "Continue" })).toBeTruthy();
  });

  it("does not finish onboarding when the choices cannot be saved, and finishes once they can", async () => {
    const user = userEvent.setup();
    const setItem = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new DOMException("full", "QuotaExceededError"); });
    render(<FirstRun>{app}</FirstRun>);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await user.click(screen.getByRole("switch", { name: "Memory" }));
    await user.click(screen.getByRole("button", { name: "Start" }));
    expect(screen.queryByText("The chat")).toBeNull();
    expect(screen.getByRole("alert").textContent).toMatch(/could not be saved/i);
    // Recoverable: the choices are still on screen and Start tries again.
    expect(screen.getByRole("switch", { name: "Memory" }).getAttribute("aria-checked")).toBe("false");
    setItem.mockRestore();
    await user.click(screen.getByRole("button", { name: "Start" }));
    expect(screen.getByText("The chat")).toBeTruthy();
    expect(JSON.parse(localStorage.getItem(CONSENT_KEY)!).memory).toBe(false);
  });
});
