// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import { CONSENT_KEY, FirstRun } from "../src/onboarding";

const app = <p>The chat</p>;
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
    // It asks nothing else: no fields, only the three switches and Start.
    expect(screen.queryAllByRole("textbox")).toEqual([]);
    expect(screen.getAllByRole("button").map((button) => button.textContent)).toEqual(["Start"]);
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
});
