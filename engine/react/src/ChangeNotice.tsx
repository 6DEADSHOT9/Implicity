import { useId, type CSSProperties } from "react";
import { useChangeNotice } from "./useChangeNotice";

const cardStyle: CSSProperties = {
  background: "var(--card)",
  borderColor: "var(--border)",
  borderRadius: "var(--radius-lg)",
  borderStyle: "solid",
  borderWidth: "var(--border-width)",
  color: "var(--card-foreground)",
  marginTop: "var(--space-4)",
  padding: "var(--space-4)",
};
const primaryButtonStyle: CSSProperties = {
  background: "var(--primary)",
  borderColor: "var(--border)",
  borderRadius: "var(--radius-md)",
  borderStyle: "solid",
  borderWidth: "var(--border-width)",
  color: "var(--primary-foreground)",
  minHeight: "var(--target-min-size)",
  paddingInline: "var(--space-4)",
};
const secondaryButtonStyle: CSSProperties = {
  background: "var(--background)",
  borderColor: "var(--border)",
  borderRadius: "var(--radius-md)",
  borderStyle: "solid",
  borderWidth: "var(--border-width)",
  color: "var(--foreground)",
  minHeight: "var(--target-min-size)",
  paddingInline: "var(--space-4)",
};

export type ChangeNoticeProps = {
  decision_id: string;
  title: string;
  reason: string;
  onShown?: () => void | Promise<void>;
  onKeep: () => void;
  onUndo: () => void;
};

export function ChangeNotice({
  decision_id,
  title,
  reason,
  onShown,
  onKeep,
  onUndo,
}: ChangeNoticeProps) {
  const titleId = useId();
  const notice = useChangeNotice({ decision_id, onShown, onKeep, onUndo });

  return (
    <section
      ref={notice.ref}
      aria-labelledby={titleId}
      role="status"
      style={cardStyle}
    >
      <h2 id={titleId} style={{ fontSize: "var(--heading-4)" }}>{title}</h2>
      <p>{reason}</p>
      {notice.error && <p role="alert">Could not confirm this notice was shown. Keep is unavailable.</p>}
      <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--space-2)" }}>
        <button type="button" disabled={!notice.canKeep} onClick={notice.keep} style={primaryButtonStyle}>Keep</button>
        <button type="button" onClick={notice.undo} style={secondaryButtonStyle}>Undo</button>
      </div>
    </section>
  );
}
