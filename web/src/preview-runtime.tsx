import { Component, useEffect, useState, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import type { SkeletonEntry } from "./registry";
import type { propsSchema } from "./registry/WidgetPicker/schema";
import type { z } from "zod";
import { ChangeNoticeToastHost } from "./components/change-notice-toast-host";

// Rendered only when everything beside it rendered: if the preview throws, React drops this too, so it never reports.
function Rendered({ onRendered }: { onRendered?: () => void }) {
  useEffect(() => onRendered?.(), [onRendered]);
  return null;
}

class PreviewBoundary extends Component<{ children: ReactNode; label: string; onFailed?: () => void }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidCatch() { this.props.onFailed?.(); }
  render() { return this.state.failed ? <p style={{ color: "var(--destructive)" }} role="alert">{this.props.label}: preview failed</p> : this.props.children; }
}

function PreviewMounted({ children, onMounted, version }: { children: ReactNode; onMounted: (version: number) => void; version: number }) {
  useEffect(() => onMounted(version), [onMounted, version]);
  return children;
}

function WidgetPickerExample({ entry, props }: { entry: SkeletonEntry; props: z.infer<typeof propsSchema> }) {
  const [open, setOpen] = useState(props.open);
  const [widgets, setWidgets] = useState(props.widgets);
  const [availableWidgets, setAvailableWidgets] = useState(props.availableWidgets);
  useEffect(() => {
    if (open) document.body.dataset.previewPicker = "open";
    else delete document.body.dataset.previewPicker;
    return () => { delete document.body.dataset.previewPicker; };
  }, [open]);
  return <entry.Component props={{ open, title: props.title, widgets, availableWidgets }} slots={{}} interactions={{
    onOpenChange: setOpen,
    suppressInitialFocus: true,
    onWidgetChange: (widgetId: string, enabled: boolean) => {
      setWidgets((current) => current.map((widget) => widget.widgetId === widgetId ? { ...widget, enabled } : widget));
      return true;
    },
    onAdd: (widgetId: string) => {
      const added = availableWidgets.find((widget) => widget.widgetId === widgetId);
      if (!added) return;
      setWidgets((current) => [...current, { ...added, enabled: true }]);
      setAvailableWidgets((current) => current.filter((widget) => widget.widgetId !== widgetId));
    },
  }} />;
}

function PreviewExample({ entry, props, slots, label, onRendered, onFailed }: { entry: SkeletonEntry; props: Record<string, unknown>; slots: Record<string, ReactNode>; label: string; onRendered?: () => void; onFailed?: () => void }) {
  const [exampleProps, setExampleProps] = useState(props);
  useEffect(() => setExampleProps(props), [props]);
  const update = (key: string) => (value: unknown) => setExampleProps((current) => ({ ...current, [key]: value }));
  const onAction = (action?: string, value?: string | number | boolean) => {
    if (action === "representation" && (value === "table" || value === "chart")) setExampleProps((current) => ({ ...current, form: value }));
    if (action === "tab_select" && typeof value === "string") setExampleProps((current) => ({ ...current, selected: value }));
    if (action === "checklist_toggle" && typeof value === "number") setExampleProps((current) => ({ ...current, items: (current.items as Array<{ label: string; checked: boolean }>).map((item, index) => index === value ? { ...item, checked: !item.checked } : item) }));
  };
  const interactions = {
    ...(Object.hasOwn(exampleProps, "activeTab") ? { onTabChange: update("activeTab") } : {}),
    ...(Object.hasOwn(exampleProps, "open") ? { onOpenChange: update("open") } : {}),
    ...(Object.hasOwn(exampleProps, "docked") ? { onDockChange: update("docked") } : {}),
  };
  // The wrapper has no box of its own (display: contents); it only says which elements are the skeleton's, so a test can
  // tell them from the preview's notification host and anything else on the page.
  return <PreviewBoundary label={label} onFailed={onFailed}><div data-skeleton-root="" style={{ display: "contents" }}>{entry.id === "WidgetPicker"
    ? <WidgetPickerExample entry={entry} props={props as z.infer<typeof propsSchema>} />
    : <entry.Component props={exampleProps} slots={slots} onAction={onAction} interactions={interactions} />}</div><Rendered onRendered={onRendered} /></PreviewBoundary>;
}

export function mountPreview(loadEntry: (id: string) => Promise<SkeletonEntry | undefined>) {
  const params = new URLSearchParams(location.search);
  const entryId = params.get("entry") ?? "";
  const stateId = params.get("state");
  const root = createRoot(document.getElementById("root")!);
  let entry: SkeletonEntry | undefined;
  let state: SkeletonEntry["meta"]["galleryStates"][number] | undefined;
  let styles: string | undefined;
  let texture: string | undefined;
  let config: { look: string; mode: string; density: string; textSize: string; deviceClass: string } | undefined;
  let previousHeight = -1;
  let mounted = false;
  let fontsLoaded = false;
  let entrySettled = false;
  let renderVersion = 0;
  let heightReportPending = false;
  const previewRoot = document.getElementById("root")!;
  const readHeight = () => {
    const sheetBody = document.querySelector<HTMLElement>("[data-panel-sheet-body]");
    if (sheetBody) {
      const body = sheetBody.getBoundingClientRect();
      const content = sheetBody.lastElementChild?.getBoundingClientRect();
      return content ? content.bottom - body.top + Number.parseFloat(getComputedStyle(sheetBody).paddingBottom) : body.height;
    }
    return document.body.dataset.previewPicker ? Math.max(previewRoot.getBoundingClientRect().height, document.body.scrollHeight) : previewRoot.getBoundingClientRect().height;
  };
  const reportHeight = () => {
    if (!mounted || !fontsLoaded || heightReportPending) return;
    if (!document.querySelector("[data-panel-sheet-body]")) {
      const height = readHeight();
      if (height === previousHeight) return;
      previousHeight = height;
      window.parent.postMessage({ type: "preview-height", height }, location.origin);
      return;
    }
    heightReportPending = true;
    const firstHeight = readHeight();
    requestAnimationFrame(() => requestAnimationFrame(() => {
      heightReportPending = false;
      if (!mounted || !fontsLoaded) return;
      const height = readHeight();
      if (height !== firstHeight) {
        reportHeight();
        return;
      }
      if (height === previousHeight) return;
      previousHeight = height;
      window.parent.postMessage({ type: "preview-height", height }, location.origin);
    }));
  };
  const onMounted = (version: number) => {
    mounted = true;
    getComputedStyle(previewRoot).fontFamily;
    previewRoot.getBoundingClientRect();
    void document.fonts.ready.then(() => {
      if (version !== renderVersion) return;
      fontsLoaded = true;
      reportHeight();
    });
  };
  const heightObserver = new ResizeObserver(reportHeight);
  heightObserver.observe(document.documentElement);
  heightObserver.observe(document.body);
  heightObserver.observe(previewRoot);
  const portalObserver = new MutationObserver(() => {
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
    if (dialog) heightObserver.observe(dialog);
    const sheetBody = document.querySelector<HTMLElement>("[data-panel-sheet-body]");
    if (sheetBody) heightObserver.observe(sheetBody);
    reportHeight();
  });
  portalObserver.observe(document.body, { childList: true, subtree: true });
  const render = () => {
    if (styles === undefined || texture === undefined || config === undefined || !entrySettled) return;
    const version = ++renderVersion;
    mounted = false;
    fontsLoaded = false;
    previousHeight = -1;
    delete document.documentElement.dataset.previewMounted;
    delete document.documentElement.dataset.previewFailed;
    if (!(entry && state)) document.documentElement.dataset.previewFailed = "unavailable";
    document.documentElement.style.cssText = styles;
    Object.assign(document.documentElement.dataset, {
      texture, look: config.look, mode: config.mode, density: config.density,
      textSize: config.textSize, deviceClass: config.deviceClass,
    });
    document.body.className = "gallery-preview-root";
    document.body.dataset.previewState = state?.id;
    const preview = <PreviewMounted onMounted={onMounted} version={version}>{entry && state
      ? <PreviewExample entry={entry} props={state.props} slots={state.slots ?? {}} label={`${entry.id} · ${state.id}`}
        // Observable proof that the intended entry and state rendered under these settings, for the gallery's tests.
        onRendered={() => { if (version === renderVersion && config) document.documentElement.dataset.previewMounted = [config.look, config.mode, config.deviceClass, config.density, config.textSize, `${entry!.id}/${state!.id}`].join("|"); }}
        onFailed={() => { document.documentElement.dataset.previewFailed = "error"; }} />
      : <p role="alert">Preview unavailable</p>}<ChangeNoticeToastHost mode={config.mode === "dark" ? "dark" : "light"} /></PreviewMounted>;
    if (import.meta.env.VITE_GALLERY_CAPTURE_ENABLED !== "true") {
      root.render(preview);
      return;
    }
    // Opted-in previews validate against the whole registry, because an event can name another
    // entry (a WidgetPicker change names the widget's component). Normal previews never load it.
    void Promise.all([import("./registry/capture"), import("./registry")]).then(([{ BrowserCaptureProvider }, { registry }]) => {
      if (version !== renderVersion) return;
      root.render(<BrowserCaptureProvider registry={registry} enabled>{preview}</BrowserCaptureProvider>);
    });
  };
  window.addEventListener("message", (event: MessageEvent<unknown>) => {
    if (event.origin !== location.origin || event.source !== window.parent || !event.data || typeof event.data !== "object" || !("styles" in event.data) || typeof event.data.styles !== "string" || !("texture" in event.data) || typeof event.data.texture !== "string" || !("look" in event.data) || typeof event.data.look !== "string" || !("mode" in event.data) || typeof event.data.mode !== "string" || !("density" in event.data) || typeof event.data.density !== "string" || !("textSize" in event.data) || typeof event.data.textSize !== "string" || !("deviceClass" in event.data) || typeof event.data.deviceClass !== "string") return;
    config = { look: event.data.look, mode: event.data.mode, density: event.data.density, textSize: event.data.textSize, deviceClass: event.data.deviceClass };
    styles = event.data.styles;
    texture = event.data.texture;
    render();
  });
  void loadEntry(entryId).then((loaded) => {
    entry = loaded;
    state = entry?.meta.galleryStates.find(({ id }) => id === stateId);
    entrySettled = true;
    render();
  }).catch(() => {
    entrySettled = true;
    render();
  });
}
