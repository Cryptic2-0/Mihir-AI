/**
 * The other axis of whoever is open: the IHBs a field employee files against, or the
 * people who file against an IHB.
 *
 * `CounterpartCard` is the few that answer "where do they work" at a glance, ranked by
 * visits; `CounterpartsModal` is its "See all", the whole ranked list, paged, in any of
 * the three orders. One list either way, because the question is the same one -- is this
 * filing spread across an area, or concentrated on a handful of accounts.
 *
 * **The order is not cosmetic.** A list of 1,034 IHBs cut to the busiest few by visit
 * count can hold every finding off screen -- measured on a real employee: the fourteen
 * busiest IHBs carried none of his 36 examined photographs. So the popup's order is a
 * control, and it is served by the API rather than by re-sorting the page that came back.
 *
 * Choosing a row narrows the visits to that one counterpart, as it did on the old rail.
 */
import { useEffect, useState } from "react";

import SeeAllModal from "./SeeAllModal.jsx";
import { Eyebrow, GhostButton, Notice, Pager, SearchInput, Segmented, Spinner } from "./ui.jsx";
import { getHistoryBreakdown } from "../api.js";
import { EMPTY, count } from "../lib/format.js";

/** A page of the popup. Fifty rows is a screenful and a half and one cheap read. */
const PER = 50;

const ORDERS = [
  { value: "visits", label: "Most visits", words: "most visits first" },
  { value: "examined", label: "Most read", words: "most photographs read first" },
  { value: "flagged", label: "Most flagged", words: "most flagged first" },
];

/** "IHB" or "field employee" for whichever side the list is of. */
function nounFor(kind) {
  return kind === "user" ? "IHB" : "field employee";
}

function plural(n, noun) {
  return `${count(n)} ${noun}${n === 1 ? "" : "s"}`;
}

/**
 * What this service found at one counterpart, or that it has looked at nothing.
 *
 * "Nothing turned away" would be a claim, and on a row whose photographs nobody
 * has opened it is a false one. So a row with no reads says so instead, which is
 * the same rule the page's own coverage line follows.
 */
export function Findings({ row, known }) {
  if (!known) {
    return <span className="text-[11px] text-muted-foreground">findings not known</span>;
  }
  if (!row.examined) {
    return <span className="text-[11px] text-muted-foreground">none examined</span>;
  }
  const parts = [];
  if (row.refused) parts.push(`${count(row.refused)} turned away`);
  if (row.flagged) parts.push(`${count(row.flagged)} flagged`);
  return (
    <span className={`text-[11px] ${row.flagged ? "text-destructive" : "text-muted-foreground"}`}>
      {parts.length
        ? `${parts.join(" · ")} of ${count(row.examined)} read`
        : `${count(row.examined)} read, nothing found`}
    </span>
  );
}

/** One row of the card: who, how many, a bar for the proportion, and the findings. */
function CardRow({ active, onClick, label, value, share, note }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-current={active || undefined}
      className={`w-full text-left px-3 py-2 rounded-2xl border flex flex-col gap-1.5
        cursor-pointer transition-colors focus-visible:outline-none
        focus-visible:ring-[3px] focus-visible:ring-ring/40 ${
        active
          ? "bg-primary/5 border-primary/25"
          : "bg-transparent border-transparent hover:bg-muted"
      }`}
    >
      <span className="flex items-baseline justify-between gap-2.5 min-w-0">
        <span
          className={`text-[13px] truncate ${
            active ? "font-semibold text-primary" : "font-medium text-foreground/85"
          }`}
        >
          {label}
        </span>
        <span
          className={`font-mono text-[11px] tabular-nums shrink-0 ${
            active ? "font-semibold text-primary" : "text-muted-foreground"
          }`}
        >
          {value}
        </span>
      </span>
      <span className="h-1 w-full rounded-full bg-muted overflow-hidden block">
        <span
          className={`block h-full rounded-full ${active ? "bg-primary" : "bg-border"}`}
          style={{ width: `${Math.max(2, Math.round(share * 100))}%` }}
        />
      </span>
      {note}
    </button>
  );
}

/**
 * The top few counterparts, and the way into the rest.
 *
 * @param data     The breakdown, or null before it arrives.
 * @param status   `ready`, `loading` or `unavailable`.
 * @param chosenId The counterpart the visits are narrowed to, if any. Pressing it again
 *   lets go of it.
 */
export function CounterpartCard({ data, status = "ready", kind, chosenId, onChoose, onSeeAll }) {
  const rows = data?.counterparts || [];
  const total = data?.counterpart_total || 0;
  const most = rows.reduce((top, one) => Math.max(top, one.visits || 0), 0) || 1;
  const noun = nounFor(kind);
  const more = total - rows.length;

  return (
    <section className="bg-card border border-border/80 rounded-2xl shadow-xs min-w-0 flex flex-col">
      <div className="flex items-center justify-between gap-3 px-5 py-3.5 border-b border-divider">
        <span className="flex flex-col min-w-0">
          <h3 className="m-0 text-[13px] font-semibold text-foreground truncate">
            {kind === "user" ? "Where they work" : "Who files here"}
          </h3>
          <span className="text-[11px] text-muted-foreground">
            {data ? `${plural(total, noun)} · most visits first` : "—"}
          </span>
        </span>
        {more > 0 && (
          <GhostButton size="sm" onClick={onSeeAll}>
            See all {count(total)}
          </GhostButton>
        )}
      </div>

      <div className="p-2 flex flex-col gap-0.5">
        {status === "loading" && !rows.length && (
          <span className="px-3 py-3 text-[11px] text-muted-foreground inline-flex items-center gap-2">
            <Spinner /> Reading the {noun}s…
          </span>
        )}
        {status === "unavailable" && (
          <span className="px-3 py-3 text-[11px] text-muted-foreground">
            The {noun} list could not be read.
          </span>
        )}
        {rows.map((one) => (
          <CardRow
            key={one.id}
            active={String(chosenId) === String(one.id)}
            onClick={() => onChoose(String(chosenId) === String(one.id) ? null : one)}
            label={one.label || `${noun} ${one.id}`}
            value={count(one.visits)}
            share={(one.visits || 0) / most}
            note={<Findings row={one} known={data?.known !== false} />}
          />
        ))}
        {status === "ready" && data && !rows.length && (
          <span className="px-3 py-3 text-[11px] text-muted-foreground">
            No {noun} has been filed against in this window.
          </span>
        )}
        {more > 0 && (
          <span className="px-3 py-2 text-[11px] text-muted-foreground">
            {plural(more, noun)} more · {count(data.rest_visits || 0)} visits
          </span>
        )}
      </div>
    </section>
  );
}

/**
 * The whole ranked list, paged, in the order chosen.
 *
 * The search box narrows the fifty on screen -- the API has no name search here -- and
 * says so when it comes up empty, rather than letting "nothing matches" read as "this
 * person never filed against them".
 */
export function CounterpartsModal({
  baseUrl, kind, subjectId, chosenId, onChoose, onClose, revision, covered,
}) {
  const [sort, setSort] = useState("visits");
  const [offset, setOffset] = useState(0);
  const [filter, setFilter] = useState("");
  // `key` says what the data was read for, so a page still in flight for the last
  // order is never drawn under this one.
  const [got, setGot] = useState({ key: "", data: null, error: "" });
  const key = `${sort}|${offset}`;

  useEffect(() => {
    const controller = new AbortController();
    getHistoryBreakdown(
      baseUrl, kind, subjectId, { limit: PER, offset, sort }, controller.signal,
    )
      .then((data) => setGot({ key, data, error: "" }))
      .catch((exc) => {
        if (exc.name !== "AbortError") setGot({ key, data: null, error: exc.message });
      });
    return () => controller.abort();
  }, [baseUrl, kind, subjectId, sort, offset, revision, key]);

  const noun = nounFor(kind);
  const current = got.key === key;
  const data = current ? got.data : null;
  const total = data?.counterpart_total ?? got.data?.counterpart_total ?? 0;
  const known = (data || got.data)?.known !== false;
  const rows = (data || got.data)?.counterparts || [];
  const needle = filter.trim().toLowerCase();
  const shown = needle
    ? rows.filter((one) => String(one.label || "").toLowerCase().includes(needle)
      || String(one.id).startsWith(needle))
    : rows;
  const words = ORDERS.find((one) => one.value === sort)?.words;

  return (
    <SeeAllModal
      title={kind === "user" ? "All IHBs" : "All field employees"}
      subtitle={got.data || data ? `${plural(total, noun)}, ${words}` : "Reading the list…"}
      covered={covered}
      busy={!current}
      onClose={onClose}
      toolbar={(
        <div className="flex items-center gap-3 flex-wrap">
          <SearchInput
            value={filter}
            onChange={setFilter}
            placeholder={kind === "user" ? "find an IHB" : "find a field employee"}
            className="w-56"
          />
          <Segmented
            value={sort}
            onChange={(next) => {
              setSort(next);
              setOffset(0);
            }}
            options={ORDERS.map(({ value, label }) => ({ value, label }))}
          />
        </div>
      )}
      note={needle
        ? `Searching these ${count(rows.length)} only — the pager has the rest.`
        : `Click a row to show only its visits. “None examined” is not a clean record.`}
      range={total ? `${count(offset + 1)}–${count(Math.min(offset + PER, total))} of ${count(total)}` : null}
      pager={<Pager total={total} limit={PER} offset={offset} onOffset={setOffset} />}
    >
      {got.error && current && <Notice tone="bad">{got.error}</Notice>}
      {!got.data && !got.error && (
        <span className="text-xs text-muted-foreground inline-flex items-center gap-2">
          <Spinner /> Reading the list…
        </span>
      )}
      {(got.data || data) && (
        <table className="w-full text-xs border-collapse">
          <thead>
            <tr className="text-left">
              <th className="py-2 pr-3"><Eyebrow>{kind === "user" ? "IHB" : "Field employee"}</Eyebrow></th>
              <th className="py-2 pr-3 text-right"><Eyebrow>Visits</Eyebrow></th>
              <th className="py-2 pr-3 text-right"><Eyebrow>Read</Eyebrow></th>
              <th className="py-2 pr-3 text-right"><Eyebrow>Turned away</Eyebrow></th>
              <th className="py-2 text-right"><Eyebrow>Flagged</Eyebrow></th>
            </tr>
          </thead>
          <tbody>
            {shown.map((one) => {
              const active = String(chosenId) === String(one.id);
              return (
                <tr
                  key={one.id}
                  onClick={() => onChoose(one)}
                  className={`border-t border-divider cursor-pointer hover:bg-subtle ${
                    active ? "bg-primary/5" : ""
                  }`}
                >
                  <td className="py-2 pr-3 min-w-0">
                    <button
                      type="button"
                      onClick={(event) => {
                        event.stopPropagation();
                        onChoose(one);
                      }}
                      className={`p-0 border-0 bg-transparent text-left cursor-pointer text-[13px] ${
                        active ? "font-semibold text-primary" : "font-medium text-foreground"
                      }`}
                    >
                      {one.label || `${noun} ${one.id}`}
                    </button>
                  </td>
                  <td className="py-2 pr-3 text-right font-mono tabular-nums">{count(one.visits)}</td>
                  <td className="py-2 pr-3 text-right font-mono tabular-nums">
                    {known ? count(one.examined) : EMPTY}
                  </td>
                  <td className="py-2 pr-3 text-right font-mono tabular-nums">
                    {known ? count(one.refused) : EMPTY}
                  </td>
                  <td
                    className={`py-2 text-right font-mono tabular-nums ${
                      known && one.flagged ? "text-destructive font-semibold" : ""
                    }`}
                  >
                    {known ? count(one.flagged) : EMPTY}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {(got.data || data) && !shown.length && (
        <span className="text-[11px] text-muted-foreground">
          {needle
            ? `Nothing on this page of ${noun}s matches “${filter.trim()}”.`
            : `No ${noun} has been filed against in this window.`}
        </span>
      )}
    </SeeAllModal>
  );
}
