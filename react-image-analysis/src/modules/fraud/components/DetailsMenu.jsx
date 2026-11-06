/**
 * The report's "Details" button and its popup of ticks: which details each case shows
 * on screen and prints in the PDF.
 *
 * The popup is drawn in a portal, fixed under the button, the way `Tip` in `ui.jsx`
 * is: the report sits in a modal that clips anything absolutely positioned inside it.
 * Escape closes the popup and nothing behind it, the way `PhotoLightbox` does.
 *
 * A row nothing is on file for, or a CRM row while the CRM could not be read, is
 * greyed and cannot be ticked (see `rowState`); it also stops counting on the button.
 */
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { Btn } from "./ui.jsx";
import { DETAIL_GROUPS, rowState } from "../lib/reportDetails.js";

const ROWS = DETAIL_GROUPS.flatMap((group) => group.rows);

export default function DetailsMenu({ ticks, coverage, crmOk, onChange, onReset, onAll }) {
  const [at, setAt] = useState(null); // { top, right } in the window while open
  const anchor = useRef(null);
  const popup = useRef(null);

  const counted = ROWS.filter((row) => ticks[row.key] && !rowState(row.key, coverage, crmOk).empty).length;

  function toggle() {
    if (at) {
      setAt(null);
      return;
    }
    const box = anchor.current?.getBoundingClientRect();
    setAt({
      top: (box?.bottom ?? 0) + 6,
      right: Math.max(8, window.innerWidth - (box?.right ?? window.innerWidth)),
    });
  }

  useEffect(() => {
    if (!at) return undefined;
    const close = () => setAt(null);
    function onKey(event) {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopImmediatePropagation();
      close();
    }
    function onPress(event) {
      if (popup.current?.contains(event.target) || anchor.current?.contains(event.target)) return;
      close();
    }
    function onScroll(event) {
      if (!popup.current?.contains(event.target)) close();
    }
    window.addEventListener("keydown", onKey, true);
    document.addEventListener("mousedown", onPress);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      document.removeEventListener("mousedown", onPress);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", close);
    };
  }, [at]);

  return (
    <>
      <span ref={anchor} className="inline-flex">
        <Btn size="sm" onClick={toggle}>
          Details
          <span className="rounded-full bg-primary text-primary-foreground px-1.5 text-[10px] tabular-nums">
            {counted}
          </span>
          <span aria-hidden="true">▾</span>
        </Btn>
      </span>
      {at &&
        createPortal(
          <div
            ref={popup}
            role="dialog"
            aria-label="Report details"
            style={{ top: at.top, right: at.right }}
            className="fixed z-[70] w-[330px] max-h-[70vh] overflow-auto rounded-2xl border border-border bg-card
              text-foreground shadow-lg p-3 text-xs"
          >
            {DETAIL_GROUPS.map((group) => (
              <div key={group.title} className="mb-2 last:mb-0">
                <div className="mb-1 text-[10px] font-bold uppercase tracking-wider text-muted-foreground">
                  {group.title}
                </div>
                {group.rows.map((row) => {
                  const state = rowState(row.key, coverage, crmOk);
                  return (
                    <label
                      key={row.key}
                      title={state.reason || undefined}
                      className={`flex items-center gap-2 py-1 ${
                        state.empty ? "cursor-not-allowed text-muted-foreground/60" : "cursor-pointer"
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={!state.empty && Boolean(ticks[row.key])}
                        disabled={state.empty}
                        onChange={(event) => onChange(row.key, event.target.checked)}
                      />
                      <span className="flex-1 min-w-0">{row.label}</span>
                      <span className="rounded-full border border-border px-1.5 text-[10px] text-muted-foreground">
                        {row.source}
                      </span>
                      <span className="min-w-9 text-right text-[10px] tabular-nums text-muted-foreground">
                        {state.of ? `${state.have}/${state.of}` : ""}
                      </span>
                    </label>
                  );
                })}
              </div>
            ))}
            <div className="mt-2 flex justify-between border-t border-divider pt-2 text-[11px]">
              <button type="button" onClick={onReset} className="text-primary hover:underline cursor-pointer">
                Reset to default
              </button>
              <button type="button" onClick={onAll} className="text-primary hover:underline cursor-pointer">
                Tick all
              </button>
            </div>
          </div>,
          document.body,
        )}
    </>
  );
}
