import { createRoot } from "react-dom/client";
import { BrowserCaptureProvider, useCapture } from "../../src/registry/capture";
import { registry } from "../../src/registry";

/** A tall answer in a short scroll container, with room after it to scroll past; `?clipped` wraps it in a short clipping box, and `?bordered` gives that box a thick border. */
function Page() {
  const { emit } = useCapture<"message_sent" | "answer_shown">();
  const query = new URLSearchParams(location.search);
  const clipped = query.has("clipped");
  const bordered = query.has("bordered");
  return <>
    <button type="button" onClick={() => emit("message_sent", { length_bucket: "short", attachment_count: 0 })}>Send</button>
    <button type="button" onClick={() => emit("answer_shown", { length_bucket: "long", has_code: false, has_table: false, has_reasoning: false })}>Answer</button>
    <div style={{ overflow: "hidden", height: clipped ? 150 : "auto", boxSizing: "content-box", ...(bordered ? { border: "300px solid transparent" } : {}) }}>
      <div data-testid="list" style={{ height: 400, overflowY: "auto" }}>
        <div data-slot="answer-content" style={{ height: 3000 }}>A tall answer</div>
        <div style={{ height: 2000 }} />
      </div>
    </div>
    <p data-testid="outside" style={{ margin: 0, padding: 40 }}>Outside</p>
  </>;
}

createRoot(document.getElementById("root")!).render(<BrowserCaptureProvider registry={registry} enabled><Page /></BrowserCaptureProvider>);
