import { createRoot } from "react-dom/client";
import { BrowserCaptureProvider, useCapture } from "../../src/registry/capture";
import { registry } from "../../src/registry";

/** A tall answer in a short scroll container, with room after it to scroll past; `?clipped` wraps it in a short clipping box, `?bordered` gives that box a thick border, `?display=` sets its display, and `?wrapper=` the display of a wrapper that clips nothing. */
function Page() {
  const { emit } = useCapture<"message_sent" | "answer_shown">();
  const query = new URLSearchParams(location.search);
  const clipped = query.has("clipped");
  const bordered = query.has("bordered");
  const display = query.get("display") ?? undefined;
  const wrapper = query.get("wrapper");
  return <>
    <button type="button" onClick={() => emit("message_sent", { length_bucket: "short", attachment_count: 0 })}>Send</button>
    <button type="button" onClick={() => emit("answer_shown", { length_bucket: "long", has_code: false, has_table: false, has_reasoning: false })}>Answer</button>
    <div style={{ overflow: "hidden", display, height: clipped ? 150 : "auto", boxSizing: "content-box", ...(bordered ? { border: "300px solid transparent" } : {}) }}>
      {/* An inline or contents wrapper has no box, so its overflow clips nothing. */}
      <span style={{ overflow: "hidden", display: wrapper ?? "contents" }}>
        <div data-testid="list" style={{ height: 400, overflowY: "auto" }}>
          <div data-slot="answer-content" style={{ height: 3000 }}>A tall answer</div>
          <div style={{ height: 2000 }} />
        </div>
      </span>
    </div>
    <p data-testid="outside" style={{ margin: 0, padding: 40 }}>Outside</p>
  </>;
}

createRoot(document.getElementById("root")!).render(<BrowserCaptureProvider registry={registry} enabled><Page /></BrowserCaptureProvider>);
