/**
 * Which of the fifty-odd columns a table shows.
 *
 * Two screens put the same questionnaire on screen — Match and Side by side —
 * and neither can show all of it at once: fifty-five columns of enums is a
 * spreadsheet, not an answer. So both open on a handful and this is how the rest
 * are reached, grouped the way the questionnaire is grouped, with `all` and
 * `none` per group because a reviewer following one line of enquiry wants a
 * whole group at a time.
 *
 * The count is deliberately on screen. A table showing nine of fifty-five looks
 * identical to a table showing everything there is, and the difference between
 * those two readings is whether an absent field was checked or never asked for.
 */
import { Eyebrow, GhostButton } from "./ui.jsx";

export default function FieldPicker({
  groups,
  /** What the bar calls them. Each screen keeps its own word. */
  eyebrow = "Fields",
  allColumns,
  visible,
  onChange,
  open,
  onToggleOpen,
  children,
}) {
  const add = (names) => onChange(Array.from(new Set(visible.concat(names))));
  const drop = (names) => onChange(visible.filter((name) => !names.includes(name)));

  return (
    <>
      <div className="flex items-center justify-between gap-3 flex-wrap px-6 py-3.5 bg-subtle border-y border-divider">
        <div className="flex items-center gap-3.5 flex-wrap">
          <Eyebrow>{eyebrow}</Eyebrow>
          {children}
        </div>
        <div className="flex items-center gap-1.5 flex-wrap">
          <span className="font-mono text-[11px] text-muted-foreground">
            {visible.length} of {allColumns.length} fields
          </span>
          <GhostButton active={open} onClick={onToggleOpen}>
            Choose fields
          </GhostButton>
        </div>
      </div>

      {open && (
        <div className="scroll-thin flex flex-col gap-3.5 p-6 max-h-80 overflow-auto border-b border-divider">
          {groups.map(([id, label, groupColumns]) => {
            const names = groupColumns.map((column) => column[0]);
            return (
              <div key={id} className="flex flex-col gap-1.5">
                <div className="flex items-center gap-2">
                  <Eyebrow>{label}</Eyebrow>
                  <GhostButton size="sm" onClick={() => add(names)}>
                    all
                  </GhostButton>
                  <GhostButton size="sm" onClick={() => drop(names)}>
                    none
                  </GhostButton>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {groupColumns.map(([name, , columnLabel]) => {
                    const on = visible.includes(name);
                    return (
                      <button
                        key={name}
                        type="button"
                        title={name}
                        aria-pressed={on}
                        onClick={() => (on ? drop([name]) : add([name]))}
                        className={`h-6 px-2.5 rounded-md border text-[11px] cursor-pointer transition-colors ${
                          on
                            ? "bg-primary/10 border-primary/40 text-primary"
                            : "bg-card border-border text-muted-foreground hover:bg-muted"
                        }`}
                      >
                        {columnLabel || name}
                      </button>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </>
  );
}
