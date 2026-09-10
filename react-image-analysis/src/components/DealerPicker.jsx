/**
 * Reach a dealer by what it *is*, rather than by remembering its number.
 *
 * Two screens start from a dealer — Area search and Side by side — and both used
 * to open with a bare number field. That is the answer to a question a reviewer
 * has no way to ask: they think "the masons round here", not "40219". So this is
 * a type, then the dealers of that type, and the number it settles on is written
 * back through `onChange` into the field the page already had.
 *
 * The type is `account_type_tbl` — Dealer, Sub Dealer, Mason/Contractor, IHB
 * Owner, Petty Contractor, Engineer, Distributor. Deliberately *not*
 * `dealer_master.dealer_type`, which holds the account's standing (Active,
 * Dormant, Rejected) and answers an unrelated question.
 *
 * Two things about the second list are worth knowing.
 *
 * It holds **only dealers with a photograph to search** — one with a visit logged
 * at or after the server's `DB_MIN_DATE`. The master has 350,000 IHB Owners and
 * most have no visits at all; offering one of those means suggesting a choice the
 * search then refuses, which reads as the screen being broken rather than the
 * dealer being empty.
 *
 * And it is **debounced, not live**, because that filter is an indexed lookup per
 * candidate: under a second for a small type, about five for the largest. Firing
 * it per keystroke would be one such query per character typed.
 *
 * The page keeps the dealer number; this only writes to it. That is what lets the
 * plain number field stay the shortest way in for anyone who already has one.
 */
import { useEffect, useState } from "react";

import { Field, Notice, fieldClass } from "./ui.jsx";
import { getDealerTypes, getDealersOfType } from "../api.js";
import { count } from "../lib/format.js";

/** How many dealers one type may offer before the list asks to be narrowed. */
const PAGE = 200;

export default function DealerPicker({ baseUrl, live, value, onChange, labels = {} }) {
  const {
    type: typeLabel = "dealer type",
    typeHint = "What the dealer is — from account_type_tbl, not the account's standing. The counts are the whole master; only the dealers with a photograph to search are offered below.",
    find: findLabel = "find",
    findHint = "The start of the dealer number. Not the code, not the name.",
    dealer: dealerLabel = "dealer",
  } = labels;

  const [types, setTypes] = useState([]);
  const [typeId, setTypeId] = useState("");
  const [typeError, setTypeError] = useState("");
  const [query, setQuery] = useState("");
  const [dealers, setDealers] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  /**
   * The types, once. One indexed join over the master — about half a second,
   * unlike everything else these screens ask for — so it loads on arrival
   * rather than behind a button.
   */
  useEffect(() => {
    if (!live) return undefined;
    const controller = new AbortController();
    getDealerTypes(baseUrl, controller.signal)
      .then((body) => setTypes(body.types || []))
      .catch((exc) => !controller.signal.aborted && setTypeError(exc.message));
    return () => controller.abort();
  }, [baseUrl, live]);

  /** The dealers of the chosen type, re-asked as the search box is typed in. */
  useEffect(() => {
    if (!live || !typeId) {
      setDealers(null);
      setError("");
      return undefined;
    }
    const controller = new AbortController();
    const timer = setTimeout(() => {
      setLoading(true);
      setError("");
      getDealersOfType(baseUrl, typeId, query.trim(), PAGE, controller.signal)
        .then(setDealers)
        .catch((exc) => {
          if (controller.signal.aborted) return;
          setError(exc.message);
          setDealers(null);
        })
        .finally(() => !controller.signal.aborted && setLoading(false));
    }, query ? 400 : 0);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [baseUrl, live, typeId, query]);

  const listed = dealers?.dealers || [];
  // Blank unless the page's current number is one this list offers — a number
  // typed straight into the field below must not appear as though it were
  // chosen from a type it may not belong to.
  const selected = listed.some((option) => option.dealer_id === value) ? value : "";

  return (
    <div className="flex flex-col gap-2 px-3 py-2.5 rounded-md border border-border bg-subtle">
      <Field label={typeLabel} hint={typeHint}>
        <select
          value={typeId}
          onChange={(event) => {
            setTypeId(event.target.value);
            setQuery("");
          }}
          disabled={!live || types.length === 0}
          className={fieldClass}
        >
          <option value="">
            {types.length ? "any type — type a number below" : "loading…"}
          </option>
          {types.map((option) => (
            <option key={option.account_type_id} value={String(option.account_type_id)}>
              {option.account_title} ({count(option.dealers)})
            </option>
          ))}
        </select>
      </Field>

      {typeError && <Notice tone="bad">{typeError}</Notice>}

      {typeId && (
        <>
          <Field label={findLabel} hint={findHint}>
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="dealer number"
              inputMode="numeric"
              spellCheck="false"
              className={fieldClass}
            />
          </Field>

          <Field label={dealerLabel}>
            <select
              value={selected}
              onChange={(event) => onChange(event.target.value)}
              disabled={loading || listed.length === 0}
              className={fieldClass}
            >
              <option value="">
                {loading
                  ? "looking…"
                  : listed.length
                    ? `${count(listed.length)} to choose from`
                    : "none with a photograph to search"}
              </option>
              {listed.map((option) => (
                // The name is the label; the number stays the VALUE, which is
                // what the form submits and what the API takes. An `<option>`
                // may hold no elements, so this is the one place a name cannot
                // be a component -- and the number moves to the tooltip, where
                // two accounts sharing a name can still be told apart.
                <option
                  key={option.dealer_id}
                  value={option.dealer_id}
                  title={`${option.dealer_name || "unnamed dealer"} · dealer ${option.dealer_id}`}
                >
                  {option.dealer_name || "unnamed dealer"}
                </option>
              ))}
            </select>
          </Field>

          {error && <Notice tone="bad">{error}</Notice>}
          {dealers?.message && !error && (
            <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
              {dealers.message}
              {dealers.truncated ? " Type above to narrow it." : ""}
            </p>
          )}
        </>
      )}
    </div>
  );
}
