import { describe, expect, it } from "vitest";
import { callerAddress } from "../../proxy-identity";

describe("who the dev proxy says is calling", () => {
  it("names this machine only for traffic from the host gate, which proves itself with the secret", () => {
    expect(callerAddress("gate-secret", "172.18.0.9", "gate-secret")).toBe("127.0.0.1");
  });

  it("names the real peer for everyone else on the network, whatever they claim", () => {
    for (const claimed of [undefined, "", "guess", "gate-secret "]) {
      expect(callerAddress(claimed, "172.18.0.9", "gate-secret")).toBe("172.18.0.9");
    }
  });

  it("names the real peer when no gate is configured, even if the caller sends an empty proof", () => {
    expect(callerAddress("", "172.18.0.9", "")).toBe("172.18.0.9");
    expect(callerAddress(undefined, "172.18.0.9", undefined)).toBe("172.18.0.9");
  });

  it("keeps a dev server run straight on this machine local", () => {
    expect(callerAddress(undefined, "127.0.0.1", undefined)).toBe("127.0.0.1");
  });

  it("treats a proof that is as long in characters but not in bytes as any other caller, without throwing", () => {
    // "é" is one character and two bytes in UTF-8, so equal character counts can differ in bytes.
    expect(callerAddress("gate-secrét", "172.18.0.9", "gate-secret")).toBe("172.18.0.9");
    expect(callerAddress("gate-secret", "172.18.0.9", "gate-secrét")).toBe("172.18.0.9");
    expect(callerAddress("\u0000".repeat(11), "172.18.0.9", "gate-secret")).toBe("172.18.0.9");
  });
});
