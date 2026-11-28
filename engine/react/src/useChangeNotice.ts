import { useCallback, useEffect, useRef, useState } from "react";

export type UseChangeNoticeOptions = {
  decision_id: string;
  onShown?: () => void | Promise<void>;
  onKeep: () => void;
  onUndo: () => void;
};

export function useChangeNotice({ decision_id, onShown, onKeep, onUndo }: UseChangeNoticeOptions) {
  const [element, setElement] = useState<HTMLElement | null>(null);
  const [shownId, setShownId] = useState<string>();
  const [errorId, setErrorId] = useState<string>();
  const reportedId = useRef<string | undefined>(undefined);
  const onShownRef = useRef(onShown);
  onShownRef.current = onShown;
  const ref = useCallback((node: HTMLElement | null) => setElement(node), []);

  useEffect(() => {
    if (!element) return;
    let intersecting = false;
    let current = true;
    const reportShown = () => {
      if (!intersecting || document.visibilityState !== "visible" || reportedId.current === decision_id) return;
      if (element.checkVisibility && !element.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return;
      reportedId.current = decision_id;
      Promise.resolve(onShownRef.current?.()).then(
        () => { if (current) setShownId(decision_id); },
        () => { if (current) setErrorId(decision_id); },
      );
    };
    const observer = new IntersectionObserver((entries) => {
      const entry = entries.filter(({ target }) => target === element).sort((a, b) => a.time - b.time).at(-1);
      if (!entry) return;
      intersecting = entry.isIntersecting && entry.intersectionRatio >= 0.5;
      reportShown();
    }, { threshold: 0.5 });
    observer.observe(element);
    document.addEventListener("visibilitychange", reportShown);
    return () => {
      current = false;
      observer.disconnect();
      document.removeEventListener("visibilitychange", reportShown);
    };
  }, [decision_id, element]); // onShown is a ref so callback identity changes never report a decision twice.

  return {
    ref,
    canKeep: shownId === decision_id,
    error: errorId === decision_id,
    keep: onKeep,
    undo: onUndo,
  };
}
