/**
 * The template for every "See all" popup.
 *
 * A page shows the few rows that answer the first question and ends the card with a
 * "See all" button; this is what opens. One shape, so the IHB list, the findings and
 * the full visit wall are recognisably the same kind of window:
 *
 *   ┌ title                                       [aside]  ✕ ┐  pinned
 *   │ subtitle: the count, and what narrows it               │
 *   │ toolbar: search, order, filters                         │
 *   ├────────────────────────────────────────────────────────┤
 *   │ body: scrolls, and only this does                        │
 *   ├────────────────────────────────────────────────────────┤
 *   └ note (left)                      range · pager (right) ┘  pinned
 *
 * The header and the footer stay put because the two things a person needs while
 * reading a long list are the controls that narrow it and the pager that moves
 * through it. Both are built from `Modal`'s own `toolbar` and `footer` slots, so Escape,
 * the backdrop and the scroll lock are the app's one set, not a second copy.
 *
 * **`covered` is for a window that opens on top of this one** -- a single visit opened
 * from the visit wall. Both windows listen for Escape on the page, so without it one
 * press would close the visit and the list under it together and drop the reader back
 * on the page they started from. A covered list leaves Escape to the window above.
 *
 * @param title     What the list is: "All IHBs".
 * @param subtitle  The count and the narrowing, in words: "1,034 IHBs, most visits first".
 * @param toolbar   Search, order and filters, pinned under the title.
 * @param aside     Buttons for the header's right-hand side (a Download, a menu).
 * @param note      The footer's left-hand line: what the list can and cannot say.
 * @param range     The footer's "1–25 of 1,034".
 * @param pager     A `Pager`, or nothing when the list fits on one page.
 */
import { Modal } from "./ui.jsx";

export default function SeeAllModal({
  title,
  subtitle,
  toolbar,
  aside,
  note,
  range,
  pager,
  covered = false,
  busy = false,
  maxWidth = "920px",
  onClose,
  children,
}) {
  // A document with nothing to page or explain (the fraud report) has no footer at
  // all, rather than an empty bar: `Modal` then lets the whole window scroll.
  const hasFooter = Boolean(note || range || pager);
  return (
    <Modal
      open
      onClose={covered ? undefined : onClose}
      maxWidth={maxWidth}
      aside={aside}
      toolbar={toolbar}
      title={(
        <span className="flex flex-col min-w-0">
          <h2 className="m-0 text-base font-bold text-foreground truncate">{title}</h2>
          {subtitle && (
            <span className="text-[11px] text-muted-foreground">{subtitle}</span>
          )}
        </span>
      )}
      footer={hasFooter ? (
        <div className="flex items-center justify-between gap-3 flex-wrap">
          <span className="text-[11px] text-muted-foreground min-w-0">{note}</span>
          <span className="ml-auto flex items-center gap-3 flex-wrap">
            {range && (
              <span className="text-[11px] text-muted-foreground tabular-nums shrink-0">
                {range}
              </span>
            )}
            {pager}
          </span>
        </div>
      ) : undefined}
    >
      {/* Kept as it is while the next page is out, not dimmed -- the pages answer
          in tens of milliseconds and a fade for that long is a flicker. */}
      <div aria-busy={busy} className="flex flex-col gap-5 min-w-0">
        {children}
      </div>
    </Modal>
  );
}
