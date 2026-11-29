import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createServer as createVite, type ViteDevServer } from "vite";

/** Runs the real dev server with the repository's proxy in front of a stand-in API that echoes what it was sent. */
async function route(env: Record<string, string>, headers: Record<string, string> = {}, path = "/api/conversations") {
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
  await fetch(`http://127.0.0.1:${port}${path}`, { headers });
  cleanup.push(async () => { await vite.close(); await new Promise((done) => api.close(done)); });
  return seen[0]?.headers;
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

  it("names this machine when the web port is published on this machine's loopback only", async () => {
    const received = await route({ IMPLICITY_PROXY_SECRET: "shared-secret", IMPLICITY_PROXY_PUBLISHED_ON_HOST_ONLY: "true" }, { "x-forwarded-for": "6.6.6.6" });
    expect(received!["x-forwarded-for"]).toBe("127.0.0.1");
    expect(received!["x-implicity-proxy-secret"]).toBe("shared-secret");
  });

  it("carries the consent calls with the same identity", async () => {
    const received = await route({ IMPLICITY_PROXY_SECRET: "shared-secret" }, { "x-forwarded-for": "6.6.6.6" }, "/consent");
    expect(received!["x-implicity-proxy-secret"]).toBe("shared-secret");
    expect(received!["x-forwarded-for"]).toMatch(/^(::ffff:)?127\.0\.0\.1$/);
  });

  it("does not carry the tool server through the web port", async () => {
    expect(await route({ IMPLICITY_PROXY_SECRET: "shared-secret", IMPLICITY_PROXY_PUBLISHED_ON_HOST_ONLY: "true" }, {}, "/mcp")).toBeUndefined();
  });
});
