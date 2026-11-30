import type { Page, Route } from "@playwright/test";
import type { Preview, PreviewRequests } from "./preview-requests";

// The gallery starts one preview frame per skeleton state, 136 of them, and each loads its module graph from the dev
// server. Started all at once, they finish together only if the server keeps up: on a busy one none gets far enough to
// mount before the deadline, though every one of them would mount alone. So the frames are let through a few at a time,
// each given the whole deadline from the moment it starts, and the check still needs every one of them to mount.
export const LOAD_AT_A_TIME = 12;
export const MOUNT_DEADLINE = 60_000;
// The check as a whole has to say what went wrong before the test's own limit (180 s) does.
export const LOAD_BUDGET = 150_000;

type Late = { preview: Preview; lost: string[] };
type Options = { atATime?: number; deadline?: number; budget?: number };

export async function holdPreviewDocuments(page: Page) {
  const held: Route[] = [];
  await page.route("**/preview.html*", (route) => { held.push(route); });
  const loading = { now: 0, peak: 0 };
  return {
    loading,
    get waiting() { return held.length > 0; },
    // Let the held frames load, a few at a time. A frame that does not mount, fail or go away within its own deadline is
    // late and stays late, whatever it does afterwards. Nothing new starts once one is late, or once the budget is
    // spent, so a stalled server is reported when it stalls instead of when the test runs out.
    async release(requests: PreviewRequests, { atATime = LOAD_AT_A_TIME, deadline = MOUNT_DEADLINE, budget = LOAD_BUDGET }: Options = {}) {
      await page.unroute("**/preview.html*");
      const routes = held.splice(0);
      // A frame the gallery replaced (the screen size changed) is gone; loading its document would be wasted work. The
      // page says which frames are there: Playwright can still count a replaced frame as attached for a moment.
      const present = new Set(await Promise.all((await page.locator("iframe.gallery-preview-frame").elementHandles()).map((element) => element.contentFrame())));
      const live = routes.filter((route) => present.has(route.request().frame()));
      await Promise.all(routes.filter((route) => !live.includes(route)).map((route) => route.abort().catch(() => undefined)));
      const late: Late[] = [];
      const identity = (route: Route): Preview => { const query = new URL(route.request().url()).searchParams; return { entry: query.get("entry") ?? "", state: query.get("state") ?? "" }; };
      const end = Date.now() + budget;
      let next = 0;
      await Promise.all(Array.from({ length: Math.min(atATime, live.length) }, async () => {
        while (next < live.length && !late.length && Date.now() < end) {
          const route = live[next++];
          const frame = route.request().frame();
          loading.peak = Math.max(loading.peak, ++loading.now);
          await route.continue().catch(() => undefined);
          // Polled on a timer: the default waits for animation frames, which a frame scrolled out of view never gets.
          // A document that is being replaced has no element yet: that is still waiting, not an answer.
          const timedOut = await frame.waitForFunction(() => { const html = document.documentElement; return !!(html?.dataset.previewMounted || html?.dataset.previewFailed); }, undefined, { polling: 100, timeout: Math.max(1, Math.min(deadline, end - Date.now())) }).then(() => false, (error: Error) => {
            if (error.name === "TimeoutError") return true;
            // Only a frame the gallery replaced may go away mid-wait; anything else is a fault in the check itself.
            if (frame.isDetached()) return false;
            throw error;
          });
          if (timedOut) late.push({ preview: identity(route), lost: requests.about([identity(route)]) });
          loading.now--;
        }
      }));
      const notStarted = live.slice(next).map(identity);
      return { late, notStarted };
    },
  };
}

// What to say when frames missed their deadline: which, what they were waiting for, and how many never got to start.
export function lateReport(where: string, { late, notStarted }: { late: Late[]; notStarted: Preview[] }, deadline = MOUNT_DEADLINE): string | undefined {
  if (!late.length) return undefined;
  const lines = late.map(({ preview, lost }) => `${preview.entry}/${preview.state}: no mount within ${deadline / 1000} s (${lost.join("; ") || "no request recorded"})`);
  return `${late.length} previews missed their mount deadline in ${where}, a later mount does not undo it:\n${lines.slice(0, 12).join("\n")}\n${notStarted.length} more previews were not started once one was late`;
}
