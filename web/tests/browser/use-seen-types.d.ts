import type { CapturedEvent } from "../../src/registry";

declare global {
  interface Window {
    seenEvents: CapturedEvent[];
    seenTest: { replaceTarget(): void; toggleMount(): void };
    restoreSeenClock(): void;
    seenObserverReady: boolean;
    delaySeenObserver: boolean;
    pendingSeenObserverCallbacks: Array<() => void>;
    holdSeenWindowEntries: boolean;
    pendingSeenWindowEntries: IntersectionObserverEntry[];
    seenLocalEntries: IntersectionObserverEntry[];
    seenWindowEntries: IntersectionObserverEntry[];
    seenWindowCallback?: IntersectionObserverCallback;
    seenWindowObserver?: IntersectionObserver;
    flushSeenWindowEntries(): void;
    chatSeenEvents: CapturedEvent[];
    offscreenRootVisible: boolean;
  }
}

export {};
