import { readFileSync } from "node:fs";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import demoConfig from "../vite.config";
import ports from "../ports.json" with { type: "json" };
import { App } from "../src/App";

class VisibleObserver {
  constructor(private readonly callback: IntersectionObserverCallback) {}
  observe(target: Element) {
    this.callback([{ target, isIntersecting: true, intersectionRatio: 0.75, time: 1 } as IntersectionObserverEntry], this as unknown as IntersectionObserver);
  }
  disconnect() {}
  unobserve() {}
  takeRecords(): IntersectionObserverEntry[] { return []; }
}

describe("engine demo", () => {
  beforeEach(() => vi.stubGlobal("IntersectionObserver", VisibleObserver));
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

  it("runs the engine and sends Keep through the State API", async () => {
    let adapted = false;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input);
      if (path.startsWith("/state")) {
        return Response.json({ kind: "coding", values: { long_answers: adapted ? "open" : "folded" } });
      }
      if (path === "/notices") return Response.json(adapted ? [{ id: "dec_1", dimension: "long_answers", from: "folded", to: "open", reason: "Evidence qualified." }] : []);
      if (path === "/demo/session") { adapted = true; return Response.json({ status: "admitted" }); }
      if (path === "/notices/dec_1/shown") return new Response(null, { status: 204 });
      if (path === "/decisions/dec_1/keep") return Response.json({ status: "admitted" });
      throw new Error(`Unexpected request: ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<App />);

    fireEvent.click(await screen.findByRole("button", { name: "Run next session" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Keep" }).getAttribute("disabled")).toBeNull());
    const shownRequest = fetchMock.mock.calls.findIndex(([input]) => String(input) === "/notices/dec_1/shown");
    expect(shownRequest).toBeGreaterThanOrEqual(0);
    expect(await screen.findByText("Evidence qualified.")).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: "Keep" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/decisions/dec_1/keep", { method: "POST" }));
    const keepRequest = fetchMock.mock.calls.findIndex(([input]) => String(input) === "/decisions/dec_1/keep");
    expect(shownRequest).toBeLessThan(keepRequest);
    expect(await screen.findByText("open")).toBeTruthy();
  });

  it("sends Undo and shows the restored value with no notice", async () => {
    let adapted = false;
    let undone = false;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input);
      if (path.startsWith("/state")) return Response.json({ kind: "coding", values: { long_answers: adapted && !undone ? "open" : "folded" } });
      if (path === "/notices") return Response.json(adapted && !undone ? [{ id: "dec_1", dimension: "long_answers", from: "folded", to: "open", reason: "Evidence qualified." }] : []);
      if (path === "/demo/session") { adapted = true; return Response.json({ status: "admitted" }); }
      if (path === "/notices/dec_1/shown") return new Response(null, { status: 204 });
      if (path === "/decisions/dec_1/undo") { undone = true; return Response.json({ status: "admitted" }); }
      throw new Error(`Unexpected request: ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<App />);

    fireEvent.click(await screen.findByRole("button", { name: "Run next session" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/notices/dec_1/shown", { method: "POST" }));
    fireEvent.click(await screen.findByRole("button", { name: "Undo" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/decisions/dec_1/undo", { method: "POST" }));
    expect(await screen.findByText("folded")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  });

  it("shows the host reason when Keep is rejected", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input);
      if (path.startsWith("/state")) return Response.json({ kind: "coding", values: { long_answers: "open" } });
      if (path === "/notices") return Response.json([{ id: "dec_1", dimension: "long_answers", from: "folded", to: "open", reason: "Evidence qualified." }]);
      if (path === "/notices/dec_1/shown") return new Response(null, { status: 204 });
      if (path === "/decisions/dec_1/keep") return Response.json({ detail: "Keep requires acknowledgement." }, { status: 409 });
      throw new Error(`Unexpected request: ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<App />);

    await waitFor(() => expect(screen.getByRole("button", { name: "Keep" }).getAttribute("disabled")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Keep" }));

    expect((await screen.findByRole("alert")).textContent).toContain("Keep requires acknowledgement.");
  });

  it("starts its host without letting uv change the workspace's shared environment", () => {
    // `uv run --package` can leave the shared .venv holding only this package's dependencies, which broke
    // the next `make setup` in the same clone ("cannot import name Draft202012Validator from jsonschema").
    // make install has already built the environment, so the launcher only uses it.
    const launcher = readFileSync("start.mjs", "utf8");
    expect(launcher).toMatch(/"run",\s*"--no-sync",\s*"--package"/);
  });

  it("keeps the demo ports isolated from gallery browser tests", () => {
    expect(ports).toEqual({ host: 5322, app: 5324 });
    expect(demoConfig.server).toMatchObject({ port: ports.app, strictPort: true });
  });
});
