import { useState, type ComponentProps } from "react";
import { createRoot } from "react-dom/client";
import { BrowserCaptureProvider } from "../../src/registry/capture";
import { registry } from "../../src/registry";
import { DataTable } from "../../src/registry/DataTable/DataTable";
import { meta as dataTableMeta } from "../../src/registry/DataTable/meta";
import { MessageActions } from "../../src/registry/MessageActions/MessageActions";
import { ShortcutChips } from "../../src/registry/ShortcutChips/ShortcutChips";
import { WidgetPicker } from "../../src/registry/WidgetPicker/WidgetPicker";
import { meta as widgetPickerMeta } from "../../src/registry/WidgetPicker/meta";

/** A parent that accepts the form change, so MessageActions displays it and records the switch. */
function ControlledActions() {
  const [form, setForm] = useState<"prose" | "list" | "table">("prose");
  return <MessageActions answer_form={form} version_index={0} version_count={1} onAnswerFormChange={setForm} />;
}

/** A parent that shows the requested table or chart, so DataTable records the switch. */
function ControlledTable() {
  const example = dataTableMeta.galleryStates.find(({ id }) => id === "table")!.props as ComponentProps<typeof DataTable>;
  const [form, setForm] = useState<"table" | "chart">(example.form);
  return <DataTable {...example} form={form} onAction={(action, value) => { if (action === "representation" && (value === "table" || value === "chart")) setForm(value); }} />;
}

/** A parent that accepts a change to Resume and refuses a change to Projects. */
function ControlledPicker() {
  const example = widgetPickerMeta.galleryStates.find(({ id }) => id === "open")!.props as ComponentProps<typeof WidgetPicker>;
  const [widgets, setWidgets] = useState(example.widgets);
  return <WidgetPicker {...example} widgets={widgets} onOpenChange={() => undefined} onWidgetChange={(id, enabled) => {
    if (id !== "home_resume") return false;
    setWidgets((current) => current.map((widget) => widget.widgetId === id ? { ...widget, enabled } : widget));
    return true;
  }} />;
}

// An enabled provider with the real registry, on whichever server's key and host: used by
// gallery-capture.spec.ts and by live delivery checks.
createRoot(document.getElementById("root")!).render(<BrowserCaptureProvider registry={registry} enabled>
  <ShortcutChips commands={[{ id: "search", label: "Search" }]} />
  <ControlledActions />
  {/* Separate pages: the open picker is a modal dialog that hides the rest of the page. */}
  {new URLSearchParams(location.search).has("table") && <ControlledTable />}
  {new URLSearchParams(location.search).has("picker") && <ControlledPicker />}
</BrowserCaptureProvider>);
