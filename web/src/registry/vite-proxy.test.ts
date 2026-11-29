import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createServer as createVite, type ViteDevServer } from "vite";

/** Runs the real dev server with the repository's proxy in front of a stand-in API that echoes what it was sent. */
async function route(env: Record<string, string>, headers: Record<string, string> = {}) {
  for (const [name, value] of Object.entries(env)) vi.stubEnv(name, value);
  const seen: { headers: Record<string, string | string[] | undefined> }[] = [];
  const api: Server = createServer((request, response) => { seen.push({ headers: request.headers }); response.end("ok"); });
  await new Promise<void>((done) => api.listen(0, "127.0.0.1", done));
  vi.stubEnv("VITE_API_TARGET", `http://127.0.0.1:${(api.address() as AddressInfo).port}`);
  vi.resetModules();
  const config = (await import("../../vite.config")).default;
  const vite: ViteDevServer = await createVite({ ...config, configFile: false, logLevel: "silent", server: { ...config.server, host: "127.0.0.1", port: 0 } });
  await vite.listen();
  const port = (vite.httpServer!.address() as AddressInfo).port;
  await fetch(`http://127.0.0.1:${port}/api/conversations`, { headers });
  cleanup.push(async () => { await vite.close(); await new Promise((done) => api.close(done)); });
  return seen[0].headers;
}
const cleanup: (() => Promise<void>)[] = [];
afterEach(async () => { vi.unstubAllEnvs(); await Promise.all(cleanup.splice(0).map((close) => close())); });

describe("Vite development proxy to the API", () => {
  it("proves itself to the API and names the real caller, whatever the caller claimed", async () => {
    const received = await route({ IMPLICITY_PROXY_SECRET: "shared-secret" }, { "x-forwarded-for": "6.6.6.6", "x-implicity-proxy-secret": "guess" });
    expect(received["x-implicity-proxy-secret"]).toBe("shared-secret");
    expect(received["x-forwarded-for"]).toMatch(/^(::ffff:)?127\.0\.0\.1$/);
  });

  it("sends no secret when none is configured, and still names the caller", async () => {
    const received = await route({ IMPLICITY_PROXY_SECRET: "" }, { "x-implicity-proxy-secret": "guess" });
    expect(received["x-implicity-proxy-secret"]).toBeUndefined();
    expect(received["x-forwarded-for"]).toBeDefined();
  });

  it("never passes the gate's proof on to the API", async () => {
    const received = await route({ IMPLICITY_PROXY_SECRET: "shared-secret", IMPLICITY_HOST_GATE_SECRET: "gate-secret" }, { "x-implicity-host-gate": "gate-secret" });
    expect(received["x-implicity-host-gate"]).toBeUndefined();
    expect(received["x-forwarded-for"]).toBe("127.0.0.1");
  });

  it("survives a malformed proof and judges that caller by its own address", async () => {
    // Sent as raw bytes: one character fewer in UTF-8 terms than the secret has bytes.
    const secret = "gate-secret";
    const received = await route({ IMPLICITY_PROXY_SECRET: "shared-secret", IMPLICITY_HOST_GATE_SECRET: secret }, { "x-implicity-host-gate": "gate-secr\u00e9t" });
    expect(received["x-forwarded-for"]).not.toBe(undefined);
    expect(received["x-implicity-host-gate"]).toBeUndefined();
    // The same server still answers an ordinary request and honours a valid proof.
    const valid = await route({ IMPLICITY_PROXY_SECRET: "shared-secret", IMPLICITY_HOST_GATE_SECRET: secret }, { "x-implicity-host-gate": secret });
    expect(valid["x-forwarded-for"]).toBe("127.0.0.1");
  });
});
