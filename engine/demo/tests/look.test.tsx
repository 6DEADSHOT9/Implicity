import { describe, expect, it } from "vitest";
import { applyLook } from "../src/look";

describe("demo look tokens", () => {
  it("defines the color and font custom properties used by the demo", () => {
    const root = document.createElement("html");
    applyLook(root);

    for (const name of ["background", "foreground", "card", "card-foreground", "primary", "primary-foreground", "border"]) {
      expect(root.style.getPropertyValue(`--${name}`)).not.toBe("");
    }
    expect(root.style.getPropertyValue("--font-body")).toContain("sans-serif");
    expect(root.getAttribute("style")).not.toMatch(/(?:^|;)\s*(?:background|border)\s*:/);
  });
});
