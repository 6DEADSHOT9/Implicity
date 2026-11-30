import type { Page, Request } from "@playwright/test";

// What the browser could not load for a preview frame, told by the request itself and not only by the frame's current
// address: a preview document that fails before it commits leaves its frame blank, and a blank frame matches nothing.
export type Preview = { entry: string; state: string };
const marker = ({ entry, state }: Preview) => `entry=${entry}&state=${state}`;

export type PreviewRequests = ReturnType<typeof watchPreviewRequests>;

export function watchPreviewRequests(page: Page) {
  const failed: { what: string; url: string; frame: string }[] = [];
  const waiting = new Set<Request>();
  const name = (url: string) => { const { pathname, search } = new URL(url); return pathname === "/preview.html" ? `${pathname}${search}` : pathname; };
  page.on("request", (request) => waiting.add(request));
  page.on("requestfinished", (request) => waiting.delete(request));
  page.on("requestfailed", (request) => {
    waiting.delete(request);
    // A frame the gallery replaced is gone: its aborted loads explain nothing about the preview that took its place.
    if (!request.frame().isDetached()) failed.push({ what: `${request.failure()?.errorText} ${name(request.url())}`, url: request.url(), frame: request.frame().url() });
  });
  page.on("response", (response) => { if (response.status() >= 400) failed.push({ what: `HTTP ${response.status()} ${name(response.url())}`, url: response.url(), frame: response.frame()?.url() ?? "" }); });
  const mine = (previews: Preview[], url: string, frame: string) => previews.some((preview) => url.includes(marker(preview)) || frame.includes(marker(preview)));
  return {
    // The failed and still-unanswered requests of these previews: the preview document, or a module it imports.
    about(previews: Preview[]): string[] {
      const lost = failed.filter(({ url, frame }) => mine(previews, url, frame)).map(({ what }) => what);
      const stuck = [...waiting].filter((request) => mine(previews, request.url(), request.frame().url())).map((request) => `still waiting for ${name(request.url())}`);
      return [...new Set([...lost, ...stuck])];
    },
  };
}
