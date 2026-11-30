import { readFileSync } from "node:fs";
import { expect, test, type Page, type Route } from "@playwright/test";
import defaultLook from "../../../contracts/looks/default.json" with { type: "json" };
import focusedLook from "../../../contracts/looks/focused.json" with { type: "json" };
import notebookLook from "../../../contracts/looks/notebook.json" with { type: "json" };
import { selectGallerySettings } from "../browser/gallery-test-helpers";

// Stage 1 check 3 (docs/stage-1-spec.md): the gallery shows all 39 component skeletons in three looks, on desktop and
// tablet. For every skeleton in docs/components.md, and every state its meta declares, in each look, on each device, in
// light and dark: there is exactly one card, its preview mounted with those settings, is visible and shows content, and
// carries every token of the look.
const doc = readFileSync(new URL("../../../docs/components.md", import.meta.url), "utf8");
const listed = doc.slice(doc.indexOf("## The components"), doc.indexOf("### Features that are not separate components"));
const documented = [...new Set([...listed.matchAll(/^\| ([A-Z]\w+) \|/gm)].map(([, name]) => name).filter((name) => name !== "Component"))];
const looks = [defaultLook, focusedLook, notebookLook];
// An empty tray draws nothing. Its card and a mounted preview are still required; its content and size are not.
const drawsNothing = new Set(["AttachmentTray/empty"]);
// This preview is a toast: the skeleton draws it through the preview's notification host, not in its own root.
const inNotificationHost = ["ChangeNotice/toast"];
const devices = { desktop: 1440, tablet: 800 } as const;

test("the documented list is the 39 skeletons", () => expect(documented).toHaveLength(39));

async function declaredStates(id: string) {
  const { meta } = await import(`../../src/registry/${id}/meta.ts`) as { meta: { galleryStates: readonly { id: string }[] } };
  return meta.galleryStates.map((state) => state.id);
}

type Problem = string;

async function problems(page: Page, expected: Map<string, string[]>, look: (typeof looks)[number], mode: "light" | "dark", device: keyof typeof devices): Promise<Problem[]> {
  const signature = [look.id, mode, device, look.density, String(look.text_size)].join("|");
  return page.locator("[data-gallery-root]").evaluate((gallery, wanted) => {
    const found: string[] = [];
    const cards = [...gallery.querySelectorAll<HTMLElement>("article[data-skeleton]")];
    const seen = new Map<string, number>();
    for (const card of cards) {
      const key = `${card.dataset.skeleton}/${card.dataset.galleryState}`;
      seen.set(key, (seen.get(key) ?? 0) + 1);
    }
    for (const [skeleton, states] of wanted.expected) {
      for (const state of states) {
        const key = `${skeleton}/${state}`;
        if (seen.get(key) !== 1) { found.push(`${key}: ${seen.get(key) ?? 0} cards, expected 1`); continue; }
        const frame = gallery.querySelector<HTMLIFrameElement>(`article[data-skeleton="${skeleton}"][data-gallery-state="${state}"] iframe`);
        const html = frame?.contentDocument?.documentElement;
        const root = frame?.contentDocument?.getElementById("root");
        const why: string[] = [];
        if (!frame) why.push("no preview frame");
        else {
          if (html?.dataset.previewFailed) why.push(`preview ${html.dataset.previewFailed}`);
          if (html?.dataset.previewMounted !== `${wanted.signature}|${key}`) why.push(`mounted as ${html?.dataset.previewMounted ?? "nothing"}`);
          if (frame.title !== `${skeleton} · ${state}`) why.push(`frame is titled ${frame.title}`);
          // The viewport the skeleton really renders at, not the attribute a stylesheet can override.
          const viewport = frame.contentWindow?.innerWidth;
          if (frame.width !== String(wanted.width) || viewport !== wanted.width) why.push(`viewport ${viewport}px, expected ${wanted.width}px (frame width attribute ${frame.width})`);
          if (wanted.drawsNothing.includes(key)) {
            // Nothing to see, but a real, labelled, empty tray that says so to a screen reader.
            const group = root?.querySelector("[role='group'][aria-label='Attachments']");
            if (!group || !group.textContent?.includes("No attachments") || group.querySelector("img, [data-slot='attachment']")) why.push("empty tray is not an accessible empty group");
          } else {
            const shown = { checkVisibilityCSS: true, checkOpacity: true } as const;
            if (!frame.checkVisibility(shown) || frame.getBoundingClientRect().height < 2) why.push("preview frame is not visible");
            if (!root?.childElementCount || root.getBoundingClientRect().height < 1) why.push("no content");
            // The skeleton's own elements, not the notification host or anything else in the frame.
            const own = [...(root?.querySelector("[data-skeleton-root]")?.children ?? [])] as HTMLElement[];
            if (wanted.inNotificationHost.includes(key)) {
              // The toast is drawn through the notification host: it must be there, with its content, and visible.
              const toast = root?.querySelector("[data-sonner-toast] [data-slot='alert'][role='status']") as HTMLElement | null;
              if (!toast || !toast.textContent?.trim()) why.push("toast is missing");
              else if (!toast.checkVisibility(shown)) why.push("toast is hidden");
            } else if (!own.some((child) => child.checkVisibility(shown))) why.push("skeleton is hidden or rendered nothing");
          }
          const style = html ? getComputedStyle(html) : undefined;
          const wrong = Object.entries(wanted.tokens).filter(([name, value]) => style?.getPropertyValue(`--${name}`).trim() !== value).map(([name]) => name);
          if (wrong.length) why.push(`tokens differ: ${wrong.slice(0, 4).join(", ")}`);
        }
        if (why.length) found.push(`${key}: ${why.join("; ")}`);
      }
    }
    for (const key of seen.keys()) if (!wanted.expected.some(([skeleton, states]) => states.some((state) => key === `${skeleton}/${state}`))) found.push(`${key}: not documented`);
    return found;
  }, { expected: [...expected], signature, width: devices[device], drawsNothing: [...drawsNothing], inNotificationHost, tokens: look[mode] as Record<string, string> });
}

for (const look of looks) {
  for (const device of Object.keys(devices) as (keyof typeof devices)[]) {
    test(`all ${documented.length} skeletons mount in the ${look.id} look on ${device}, light and dark`, async ({ page }) => {
      test.setTimeout(180_000);
      // A frame that fails to load its modules stays empty for good, so what failed is recorded, not guessed at.
      const failed: { what: string; frame: string }[] = [];
      page.on("requestfailed", (request) => failed.push({ what: `${request.failure()?.errorText} ${new URL(request.url()).pathname}`, frame: request.frame().url() }));
      page.on("response", (response) => { if (response.status() >= 400) failed.push({ what: `HTTP ${response.status()} ${new URL(response.url()).pathname}`, frame: response.frame()?.url() ?? "" }); });
      const expected = new Map(await Promise.all(documented.map(async (id) => [id, await declaredStates(id)] as const)));
      // The gallery opens on desktop and swaps all its preview frames when the screen size changes. Frames that load
      // before that are thrown away mid-load, doubling the work for the server, so none loads until the size is chosen.
      const held: Route[] = [];
      await page.route("**/preview.html*", (route) => { held.push(route); });
      await page.goto("/");
      await expect(page.locator("article[data-skeleton]").first()).toBeVisible();
      for (const mode of ["light", "dark"] as const) {
        await selectGallerySettings(page, { Look: look.id, "Screen size": device, Mode: mode, Density: look.density, "Text size": String(look.text_size) });
        if (held.length) {
          await page.waitForFunction((wanted) => [...document.querySelectorAll("iframe.gallery-preview-frame")].every((frame) => (frame as HTMLElement).dataset.deviceClass === wanted), device);
          await page.unroute("**/preview.html*");
          // Only frames still on the page load: serving the replaced desktop frames would be the doubled work.
          await Promise.all(held.splice(0).map((route) => (route.request().frame().isDetached() ? route.abort() : route.continue()).catch(() => undefined)));
        }
        let last: Problem[] = [];
        // Mounting takes seconds, not minutes: a longer wait would only hide a frame that never will.
        try {
          await expect.poll(async () => (last = await problems(page, expected, look, mode, device)).length, { timeout: 60_000, intervals: [250, 500, 1000] }).toBe(0);
        } catch {
          // What failed in the frames that never mounted, aborts included: an aborted module is the likely reason.
          const unmounted = new Set(last.map((line) => line.split(":")[0]));
          const inThose = failed.filter(({ frame }) => [...unmounted].some((key) => { const [entry, state] = key.split("/"); return frame.includes(`entry=${entry}&state=${state}`); }));
          const requests = [...new Set(inThose.map(({ what }) => what))];
          throw new Error(`${last.length} previews not right in ${look.id}/${device}/${mode}:\n${last.slice(0, 12).join("\n")}\nrequests that failed in those frames: ${requests.slice(0, 6).join(" | ") || "none"}`);
        }
      }
    });
  }
}
