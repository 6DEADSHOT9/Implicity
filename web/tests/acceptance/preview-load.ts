import type { Page, Route } from "@playwright/test";

// The gallery starts one preview frame per skeleton state, 136 of them, and each loads its module graph from the dev
// server. Started all at once, they finish together only if the server keeps up: on a busy one none gets far enough to
// mount before the deadline, though every one of them would mount alone. So the frames are let through a few at a time,
// each given the whole deadline from the moment it starts, and the check still needs every one of them to mount.
export const LOAD_AT_A_TIME = 12;
export const MOUNT_DEADLINE = 60_000;

export async function holdPreviewDocuments(page: Page) {
  const held: Route[] = [];
  await page.route("**/preview.html*", (route) => { held.push(route); });
  const loading = { now: 0, peak: 0 };
  return {
    loading,
    get waiting() { return held.length > 0; },
    // Let the held frames load, a few at a time, and return once each has mounted, failed, or used up its own deadline.
    async release(atATime = LOAD_AT_A_TIME) {
      await page.unroute("**/preview.html*");
      const routes = held.splice(0);
      // A frame the gallery replaced (the screen size changed) is gone; loading its document would be wasted work.
      const live = routes.filter((route) => !route.request().frame().isDetached());
      await Promise.all(routes.filter((route) => !live.includes(route)).map((route) => route.abort().catch(() => undefined)));
      let next = 0;
      await Promise.all(Array.from({ length: Math.min(atATime, live.length) }, async () => {
        while (next < live.length) {
          const route = live[next++];
          const frame = route.request().frame();
          loading.peak = Math.max(loading.peak, ++loading.now);
          await route.continue().catch(() => undefined);
          await frame.waitForFunction(() => { const html = document.documentElement; return !!(html.dataset.previewMounted || html.dataset.previewFailed); }, undefined, { timeout: MOUNT_DEADLINE }).catch(() => undefined);
          loading.now--;
        }
      }));
    },
  };
}
