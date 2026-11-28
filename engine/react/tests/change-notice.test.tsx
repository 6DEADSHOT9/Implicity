import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ChangeNotice, useChangeNotice, type UseChangeNoticeOptions } from "../src";

const visibility = Object.getOwnPropertyDescriptor(document, "visibilityState");
afterEach(() => {
  if (visibility) Object.defineProperty(document, "visibilityState", visibility);
  else Reflect.deleteProperty(document, "visibilityState");
  vi.unstubAllGlobals();
});

class ControlledIntersectionObserver {
  static instance: ControlledIntersectionObserver;
  target?: Element;
  constructor(
    private readonly callback: IntersectionObserverCallback,
    readonly options?: IntersectionObserverInit,
  ) {
    ControlledIntersectionObserver.instance = this;
  }
  observe(target: Element) { this.target = target; }
  disconnect() {}
  unobserve() {}
  takeRecords(): IntersectionObserverEntry[] { return []; }
  show(ratio: number) {
    this.callback([{ target: this.target!, isIntersecting: ratio > 0, intersectionRatio: ratio } as IntersectionObserverEntry], this as unknown as IntersectionObserver);
  }
}

class VisibleIntersectionObserver {
  constructor(private readonly callback: IntersectionObserverCallback) {}
  observe(target: Element) {
    this.callback([{ target, isIntersecting: true, intersectionRatio: 0.75, time: 1 } as IntersectionObserverEntry], this as unknown as IntersectionObserver);
  }
  disconnect() {}
  unobserve() {}
  takeRecords(): IntersectionObserverEntry[] { return []; }
}

describe("ChangeNotice", () => {
  it("offers Keep and Undo through its public callbacks", async () => {
    vi.stubGlobal("IntersectionObserver", VisibleIntersectionObserver);
    const onKeep = vi.fn();
    const onUndo = vi.fn();
    render(<ChangeNotice decision_id="dec_1" title="Long answers opened" reason="You often expand them." onKeep={onKeep} onUndo={onUndo} />);

    await waitFor(() => expect(screen.getByRole("button", { name: "Keep" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Keep" }));
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));

    expect(onKeep).toHaveBeenCalledOnce();
    expect(onUndo).toHaveBeenCalledOnce();
  });

  it("keeps Keep disabled until the host acknowledges the notice", async () => {
    vi.stubGlobal("IntersectionObserver", VisibleIntersectionObserver);
    let acknowledge!: () => void;
    const onShown = vi.fn(() => new Promise<void>((resolve) => { acknowledge = resolve; }));
    render(<ChangeNotice decision_id="dec_1" title="Long answers opened" reason="Evidence qualified." onShown={onShown} onKeep={vi.fn()} onUndo={vi.fn()} />);

    expect(screen.getByRole("button", { name: "Keep" })).toBeDisabled();
    acknowledge();
    await waitFor(() => expect(screen.getByRole("button", { name: "Keep" })).toBeEnabled());
  });

  it("reports shown once only after half-visible in a visible document", async () => {
    vi.stubGlobal("IntersectionObserver", ControlledIntersectionObserver);
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
    const onShown = vi.fn(async () => {});
    const onKeep = vi.fn();
    const onUndo = vi.fn();
    function Probe() {
      const options: UseChangeNoticeOptions = { decision_id: "dec_1", onShown, onKeep, onUndo };
      const notice = useChangeNotice(options);
      return <section ref={notice.ref}>
        {notice.error && <p role="alert">Could not confirm.</p>}
        <button disabled={!notice.canKeep} onClick={notice.keep}>Keep</button>
        <button onClick={notice.undo}>Undo</button>
      </section>;
    }
    const { container } = render(<StrictMode><Probe /></StrictMode>);
    const observer = ControlledIntersectionObserver.instance;

    expect(observer.options?.threshold).toBe(0.5);
    expect(observer.target).toBe(container.querySelector("section"));
    expect(screen.getByRole("button", { name: "Keep" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Undo" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(onUndo).toHaveBeenCalledOnce();
    observer.show(0);
    expect(onShown).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Keep" })).toBeDisabled();
    observer.show(0.49);
    expect(onShown).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Keep" })).toBeDisabled();
    observer.show(0.5);
    await waitFor(() => expect(onShown).toHaveBeenCalledOnce());
    await waitFor(() => expect(screen.getByRole("button", { name: "Keep" })).toBeEnabled());
    observer.show(0.9);
    expect(onShown).toHaveBeenCalledOnce();
  });

  it("keeps Keep unavailable and preserves Undo when shown confirmation fails", async () => {
    vi.stubGlobal("IntersectionObserver", VisibleIntersectionObserver);
    const onUndo = vi.fn();
    function Probe() {
      const notice = useChangeNotice({
        decision_id: "dec_1",
        onShown: () => Promise.reject(new Error("offline")),
        onKeep: vi.fn(),
        onUndo,
      });
      return <section ref={notice.ref}>
        {notice.error && <p role="alert">Could not confirm.</p>}
        <button disabled={!notice.canKeep} onClick={notice.keep}>Keep</button>
        <button onClick={notice.undo}>Undo</button>
      </section>;
    }
    render(<Probe />);

    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Keep" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(onUndo).toHaveBeenCalledOnce();
  });
});
