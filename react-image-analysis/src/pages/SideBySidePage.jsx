/**
 * Side by side: the same question Area search asks, answered by looking.
 *
 * It calls exactly the same endpoint as Area search and takes the same three
 * things — a dealer number, a distance, and how many photographs to bring back.
 * What differs is who it is for. Area search is instrumented: it reports the two
 * MySQL scans, the radix sort against the heap selection, the image ids, the S3
 * links. This screen reports none of that, on purpose. Nothing here is a
 * millisecond, an id, a route or a vector, because the decision this screen
 * exists for — *is that the same photograph or not* — is made with the eyes, and
 * every technical figure on the page is one more thing between the reviewer and
 * the two pictures.
 *
 * So the page is in two halves, and they are in the order the work is done in.
 *
 * **The top half is the ask, and what it would cost to answer it properly.** The
 * counts are the honest part and they are kept: "the photos near this dealer"
 * and "the photos near this dealer that we have already added" are different
 * claims, and only the second one can be shown. So the screen says how many are
 * missing, what adding them would cost, and waits to be told. Money is not a
 * technical detail — it is the one number a reviewer is being asked to approve —
 * so it stays, in plain words.
 *
 * **The bottom half is the comparison.** Two photographs at a usable size, side
 * by side on the same ground, and under them one row per photograph with
 * everything the visit table knows about it. The pictures in that table are the
 * control: press one and it goes up into the bar. That is the whole interaction,
 * and it is why the table draws a thumbnail at all — a table of dates and
 * distances would make the reviewer press each row to find out which photograph
 * it is talking about.
 *
 * **The screen itself has not changed, and the decision under it has.** Picking
 * two photographs still works exactly as it did. What was a percentage read
 * against three configured thresholds is now a percentage handed to a model along
 * with both questionnaires, both visit rows, the account and the nearest few
 * other photographs the corpus holds — and what comes back is the verdict, plus
 * the construction stage, the floor, the safety and activity readings, and
 * whether this looks like a fraudulent visit record. That answer gets its own
 * panel under the two pictures, because it is a different kind of finding from
 * "these are the same photograph": one is about the pair, the other is about what
 * the pair shows.
 *
 * **"How many at once" is a real control and it is here rather than on Area
 * search** because this is the screen where somebody will add a whole circle.
 * One at a time, a hundred photographs is a hundred sequential S3 downloads
 * before they are ever model calls, and most of that is waiting. The one thing
 * the field warns about is the interaction with the ceiling, which runs the
 * opposite way to the obvious guess: the ceiling has to reserve every lane's
 * worst case *at the same time*, so a ceiling set too low finishes fewer photos
 * the more lanes it is given. The notice says so with the number to raise it to.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { DealerName, UserName } from "../components/Subject.jsx";

import {
  ApprovalButtons,
  Badge,
  Chip,
  Field,
  GhostButton,
  ImageFrame,
  Notice,
  PrimaryButton,
  Progress,
  Section,
  Segmented,
  Stat,
  StatRow,
  Toggle,
  fieldClass,
} from "../components/ui.jsx";
import DataTable, { nextSort } from "../components/DataTable.jsx";
import DealerPicker from "../components/DealerPicker.jsx";
import FieldPicker from "../components/FieldPicker.jsx";
import JudgementPanel from "../components/JudgementPanel.jsx";
import { clearApproval, runAreaSearch, runCompare, setApproval } from "../api.js";
import {
  AREA_ALL_COLUMNS,
  AREA_DEFAULT_COLUMNS,
  AREA_GROUPS,
} from "../lib/fields.js";
import { EMPTY, count, dayOnly, days, metres, usd } from "../lib/format.js";

/* The worst case the server reserves per photograph before it starts it — the
   vision retries included. Held here only to work out the smallest ceiling that
   will not throttle the lanes, which is the one number the reviewer cannot
   derive from anything on screen. */
const WORST_CASE_PER_PHOTO = 0.0119;

/** How many photographs can be in flight at once. The server's ceiling too. */
const MAX_AT_ONCE = 8;

/** The four questions one circle answers, in the words a reviewer would use. */
const ORDERS = [
  { value: "score", label: "Most alike" },
  { value: "distance", label: "Nearest" },
  { value: "recent", label: "Newest" },
  { value: "oldest", label: "Oldest" },
];

/**
 * A similarity as a percentage, not as four decimals.
 *
 * 0.9412 is a figure to argue about; 94% is a figure to act on, and the action
 * here is "look at the two photographs". The band beside it carries the meaning
 * anyway, so the extra digits decide nothing on this screen.
 */
function alike(score) {
  if (score === null || score === undefined) return EMPTY;
  return `${Math.round(Number(score) * 100)}%`;
}

/**
 * What a similarity means, in plain words on the badge vocabulary's own tones.
 *
 * The words are this screen's and the weights are the app's: the finding is
 * solid, the second look is muted, the ordinary outcome is outlined. 0.90 is the
 * bar this service is calibrated on and 0.75 is where a reviewer should still
 * look twice.
 */
function verdict(score) {
  if (score === null || score === undefined) return ["none", "not compared"];
  if (score >= 0.9) return ["flagged", "same photo?"];
  if (score >= 0.75) return ["near", "close"];
  return ["clear", "different"];
}

/**
 * One match, flattened into the column names the table sorts and filters by.
 *
 * Three things are folded together here and they come from three places: the
 * ranking (`score`, `distance_m`), the visit row joined out of `dealerhistory`,
 * and `fields` — the 55-field questionnaire the vision model filled in when the
 * photograph was ingested. The last is the reason this is a flatten rather than
 * a set of accessors: those field names are the questionnaire's own, so a column
 * added to `docs/image_fields.md` appears here without this function changing.
 *
 * `note` is computed rather than stored. The two things that change what a row
 * means — the dealer's own photograph found inside its own circle, and a
 * different visit holding the very same picture — are facts about the row's
 * relationship to the reference, and neither is a field of anything.
 */
function toRow(match) {
  const visit = match.visit || {};
  return {
    ...(match.fields || {}),
    score: match.score,
    distance_m: match.distance_m,
    image_id: match.image_id,
    indexed: match.indexed,
    source_url: match.source_url,
    note: match.is_reference
      ? "the dealer's own photo"
      : match.same_image
        ? "the very same picture, filed again"
        : null,
    visit_date: visit.visit_date,
    visit_entry_timestamp: visit.entry_timestamp,
    visit_post_user: visit.post_user,
    visit_dealer_id: visit.dealer_id,
    visit_location: visit.location,
    visit_latitude: visit.latitude,
    visit_longitude: visit.longitude,
    // Kept off the columns and read by the pinned cell, which needs the match
    // itself to put it in the bar above.
    __match: match,
  };
}

/** One photograph in the bar, or the space where one would go. */
function Slot({ match, place, onClear }) {
  const [tone, word] = verdict(match?.score);
  return (
    <div className="flex flex-col gap-3 min-w-0">
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-semibold text-foreground/85">{place}</span>
        {match ? (
          <GhostButton size="sm" onClick={onClear}>
            Remove
          </GhostButton>
        ) : (
          <span className="text-[11px] text-muted-foreground">empty</span>
        )}
      </div>

      {match ? (
        <>
          <ImageFrame
            src={match.source_url}
            alt={`Visit photograph, ${dayOnly(match.visit?.visit_date) || "undated"}`}
            ratio="3/4"
            maxHeight="420px"
          />
          <div className="flex items-center justify-between gap-2">
            <span className="font-mono tabular-nums text-lg font-bold">{alike(match.score)}</span>
            <Badge word={tone}>{word}</Badge>
          </div>
          <div className="flex flex-wrap gap-1.5">
            <Chip label="away">{metres(match.distance_m)}</Chip>
            {match.visit?.visit_date && <Chip label="on">{dayOnly(match.visit.visit_date)}</Chip>}
            {match.visit?.dealer_id && (
              <Chip label="dealer">
                <DealerName id={match.visit.dealer_id} name={match.visit.dealer_name} />
              </Chip>
            )}
            {match.visit?.post_user && (
              <Chip label="by">
                <UserName id={match.visit.post_user} />
              </Chip>
            )}
          </div>
          {match.visit?.location && (
            <span className="text-[11px] text-muted-foreground leading-relaxed">
              {match.visit.location}
            </span>
          )}
        </>
      ) : (
        <div
          className="grid place-items-center rounded-lg border border-dashed border-border bg-subtle px-4 text-center"
          style={{ aspectRatio: "3/4", maxHeight: "420px" }}
        >
          <span className="text-xs text-muted-foreground leading-relaxed">
            Pick a photo below to place it here.
          </span>
        </div>
      )}
    </div>
  );
}

/**
 * The two pictures, judged against each other and kept.
 *
 * Every percentage elsewhere on this screen is a similarity to the **reference** —
 * the dealer's own latest photograph — and two numbers against a third picture say
 * nothing about each other. Two photographs both at 88% of the reference can be the
 * same picture or two different walls of one building. This is the only control here
 * that scores the two in the bar against *each other*, which is the comparison the
 * reviewer is actually making, and the only one whose answer outlives the tab.
 *
 * ─── It is now three layers deep, and only the third spends ──────────────────
 *
 *   1. a free local look at the two files — blur, exposure, size
 *   2. the cosine between the two stored readings, and the three fixed bars
 *   3. one model call over both pictures and everything the first two know
 *
 * The **percentage is no longer the verdict.** It is the number the model was
 * given, along with both questionnaires, both visit rows, the account, and the
 * nearest few other photographs the corpus holds — and what the model concluded
 * from all of that is the word beside it. What the bars would have said is kept
 * too, and the panel says so when the two disagree.
 *
 * So the button now spends about a fifth of a cent, and it says so before it is
 * pressed rather than after. **Ask the fixed bars instead** turns layer three off
 * for one press: the same cosine, the same three bars, nothing spent — which is
 * what a reviewer walking a hundred pairs wants, and what an install with no
 * Gemini reachable gets by default.
 */
function Decide({ baseUrl, live, picked, dealerId, onSaved }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [answer, setAnswer] = useState(null);
  const [error, setError] = useState("");
  // Whether to ask the model. On by default because the model verdict IS the
  // feature; off is the cheap escape hatch, not the normal path.
  const [ask, setAsk] = useState(true);
  // Mid tick-or-cross. Its own flag rather than reusing `busy`: pressing
  // approve must not look like the pair is being re-judged.
  const [deciding, setDeciding] = useState(false);

  const pair = picked.map((one) => one.source_url).join("|");
  // A new pair is a new question, so last pair's verdict must not sit under it.
  useEffect(() => {
    setAnswer(null);
    setError("");
    setNote("");
  }, [pair]);

  async function save() {
    if (busy || picked.length < 2) return;
    setBusy(true);
    setError("");
    try {
      const body = await runCompare(baseUrl, {
        left_url: picked[0].source_url,
        right_url: picked[1].source_url,
        dealer_id: dealerId?.trim() || undefined,
        note: note.trim() || undefined,
        judge: ask ? undefined : false,
      });
      setAnswer(body);
      onSaved?.(body);
    } catch (exc) {
      setError(exc.message);
    } finally {
      setBusy(false);
    }
  }

  // Patches just the three approval fields onto the standing answer, in place
  // -- the same rule `VerdictPage.applyApproval` follows, and for the same
  // reason: the server's reply is a fresh `ComparisonVerdict`, and everything
  // else on it already matches what is on screen.
  function applyApproval(patch) {
    setAnswer((current) =>
      current && {
        ...current,
        approved: patch.approved ?? null,
        approved_by: patch.approved_by ?? null,
        approved_at: patch.approved_at ?? null,
      },
    );
  }

  async function decide(approved) {
    if (deciding || !answer?.comparison_id) return;
    setDeciding(true);
    setError("");
    try {
      const updated = await setApproval(baseUrl, answer.comparison_id, approved);
      applyApproval(updated);
    } catch (exc) {
      setError(exc.message);
    } finally {
      setDeciding(false);
    }
  }

  async function clearDecision() {
    if (deciding || !answer?.comparison_id) return;
    setDeciding(true);
    setError("");
    try {
      await clearApproval(baseUrl, answer.comparison_id);
      applyApproval({ approved: null, approved_by: null, approved_at: null });
    } catch (exc) {
      setError(exc.message);
    } finally {
      setDeciding(false);
    }
  }

  if (picked.length < 2) return null;

  const judged = answer?.decided_by === "judgement";

  return (
    <>
      <Section
        title="Are these the same photograph?"
        aside={
          answer ? (
            <Badge word={answer.tone}>{answer.label}</Badge>
          ) : (
            <span className="text-xs text-muted-foreground">nothing has been recorded yet</span>
          )
        }
      >
        {!answer && (
          <p className="m-0 text-xs text-muted-foreground leading-relaxed">
            The percentages above compare each photo to the dealer's reference photo, not
            to each other. This compares the two directly, asks the model to decide, and
            saves the answer to the <strong>Verdict</strong> screen.
          </p>
        )}

        {answer && (
          <>
            <div className="flex items-baseline gap-3 flex-wrap">
              <span className="font-mono tabular-nums text-3xl font-bold">
                {answer.similarity_pct === null || answer.similarity_pct === undefined
                  ? EMPTY
                  : `${answer.similarity_pct}%`}
              </span>
              <span className="text-sm font-semibold text-foreground/85">{answer.label}</span>
              <Chip label="decided by">{judged ? "the model" : "the fixed bars"}</Chip>
              {answer.saved ? (
                <Chip label="kept">yes</Chip>
              ) : (
                <Chip label="kept">not saved</Chip>
              )}
            </div>

            {/* A person's own tick or cross, apart from the model's verdict
                above -- see `ApprovalButtons`. Only offered once the pair is
                actually kept: approving a row nothing was saved for has
                nothing to attach itself to. */}
            {answer.saved && (
              <div className="flex items-center gap-2.5">
                <ApprovalButtons
                  value={answer.approved}
                  busy={deciding}
                  onApprove={() => decide(true)}
                  onDisapprove={() => decide(false)}
                  onClear={clearDecision}
                />
                <span className="text-xs text-muted-foreground">
                  {answer.approved === true
                    ? `Approved${answer.approved_by ? ` by ${answer.approved_by}` : ""}`
                    : answer.approved === false
                      ? `Disapproved${answer.approved_by ? ` by ${answer.approved_by}` : ""}`
                      : "Not decided yet"}
                </span>
              </div>
            )}

            <p className="m-0 text-xs text-muted-foreground leading-relaxed">{answer.message}</p>
            <div className="flex flex-wrap gap-1.5">
              {answer.days_apart !== null && answer.days_apart !== undefined && (
                <Chip label="taken">
                  {answer.days_apart === 0 ? "same day" : days(answer.days_apart)}
                </Chip>
              )}
              {answer.distance_m !== null && answer.distance_m !== undefined && (
                <Chip label="apart">{metres(answer.distance_m)}</Chip>
              )}
              {answer.same_dealer === false && <Chip label="dealers">two different</Chip>}
              {answer.same_user === false && <Chip label="logged by">two different</Chip>}
              {answer.cost_usd > 0 && <Chip label="cost">{usd(answer.cost_usd)}</Chip>}
            </div>
            {answer.reasons?.length > 0 && (
              <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
                {answer.reasons.join("; ")}.
              </p>
            )}
            {!answer.saved && (
              <Notice tone="warn">
                Answer stands, but wasn't saved — no record database configured, so it won't
                appear on the Verdict screen.
              </Notice>
            )}
          </>
        )}

        <Field
          label="Anything to add"
          hint="Kept with the verdict and shown on the Verdict screen."
        >
          <input
            value={note}
            onChange={(event) => setNote(event.target.value)}
            placeholder="optional"
            className={fieldClass}
          />
        </Field>

        {/* The one control here that decides whether money is spent, so it is a
            real control with the price on it and not a line of small print. */}
        <Toggle
          label="Ask the model to decide"
          note="One call over both photos, both questionnaires, both visit rows, the account,
                and the nearest few other photos. Answers construction stage, floor, safety
                and activity readings, and fraud likelihood. Costs about $0.002. Off: the
                three fixed thresholds decide, for free."
          checked={ask}
          onChange={setAsk}
        />

        <PrimaryButton onClick={save} busy={busy} disabled={!live}>
          {busy
            ? ask
              ? "Judging…"
              : "Comparing…"
            : answer
              ? "Decide it again"
              : ask
                ? "Judge these two and record it"
                : "Compare these two and record it"}
        </PrimaryButton>
        {error && <Notice tone="bad">{error}</Notice>}
        <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
          One row per pair, regardless of order — recording the same two again replaces the
          last answer. Worth re-running as the corpus grows: the photos don't change, but
          what's filed near them does.
        </p>
      </Section>

      {/* What the model concluded. Its own panel and not a paragraph inside the
          one above, because it is a different kind of answer: that one is about
          two photographs being the same, this one is about what they show. */}
      {answer && (
        <JudgementPanel
          judgement={answer.judgement}
          band={answer.band}
          verdict={answer.verdict}
          decidedBy={answer.decided_by}
        />
      )}
    </>
  );
}

export default function SideBySidePage({ baseUrl, live, onChanged }) {
  const [dealerId, setDealerId] = useState("");
  const [radius, setRadius] = useState(500);
  const [topK, setTopK] = useState(20);
  const [sortBy, setSortBy] = useState("score");

  // The two controls on the adding step. `atOnce` is the lane count the server
  // takes; `maxCost` is the same ceiling every other screen here sets.
  const [atOnce, setAtOnce] = useState(4);
  const [maxCost, setMaxCost] = useState(0.5);

  const [running, setRunning] = useState(false);
  const [adding, setAdding] = useState(false);
  const [progress, setProgress] = useState(0);
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");

  // The bar: at most two, in the order they were pressed.
  const [picked, setPicked] = useState([]);

  // Which of the fifty-odd columns the table shows, and what is compared
  // against what. `markDiff` is measured against the FIRST picked photograph
  // rather than a query row — this screen has no query, and the photograph in
  // the left-hand slot is what every other row is being judged against.
  const [visibleColumns, setVisibleColumns] = useState(AREA_DEFAULT_COLUMNS);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [markDiff, setMarkDiff] = useState(true);
  const [sort, setSort] = useState({ key: null, dir: "desc" });

  const tick = useRef(null);

  const startTicking = useCallback((slow = false) => {
    setProgress(4);
    // Two unindexed scans of a 3.3M-row table is about eight seconds, so the bar
    // creeps rather than pretending to know. Adding photographs is a different
    // shape again — as long as the circle is big.
    tick.current = setInterval(
      () => setProgress((p) => Math.min(96, p + (slow ? 1 : 3))),
      slow ? 600 : 240,
    );
  }, []);

  const stopTicking = useCallback(() => {
    if (tick.current) clearInterval(tick.current);
    tick.current = null;
    setProgress(100);
    setTimeout(() => {
      setRunning(false);
      setAdding(false);
      setProgress(0);
    }, 400);
  }, []);

  useEffect(() => () => tick.current && clearInterval(tick.current), []);

  /**
   * One press.
   *
   * `embedMissing` is the whole difference between the two of them: false reads
   * what is already there and spends nothing, true adds what is missing first.
   * The same fields go up both times, deliberately — the second press has to ask
   * about the identical circle, or it would add photographs nobody was quoted
   * for.
   */
  async function run(embedMissing = false, order = sortBy, keepPicked = false) {
    if (running || !dealerId.trim()) return;
    setError("");
    if (!embedMissing && !keepPicked) {
      // A new circle is a new set of photographs, so the bar is cleared with it:
      // two pictures from the dealer searched a minute ago, sitting above a
      // table about a different one, is the one thing this screen must not show.
      setResult(null);
      setPicked([]);
    }
    setRunning(true);
    setAdding(embedMissing);
    startTicking(embedMissing);
    try {
      const body = await runAreaSearch(baseUrl, {
        dealer_id: dealerId.trim(),
        radius_m: radius,
        top_k: topK,
        // Passed rather than read off the state, because the order control
        // re-runs the search in the same tick it sets it.
        sort_by: order,
        embed_missing: embedMissing ? true : undefined,
        max_cost: embedMissing ? maxCost : undefined,
        concurrency: embedMissing ? atOnce : undefined,
      });
      setResult(body);
    } catch (exc) {
      setError(exc.message);
    } finally {
      stopTicking();
    }
  }

  /**
   * A different question about the same circle, so it is a new request.
   *
   * Re-sorting the rows on screen would be wrong and would look right: the
   * screen holds the top so-many of one order, and the top so-many of another is
   * a different set of photographs. The bar survives it — those two were chosen
   * by hand and are still about this dealer.
   */
  function changeOrder(next) {
    if (next === sortBy) return;
    setSortBy(next);
    if (result && !running) run(false, next, true);
  }

  /**
   * Press a photograph: into the bar, or out of it again.
   *
   * With both places full the older one goes, so pressing down a column walks
   * the second slot through the list while the first stays put — which is the
   * comparison a reviewer is actually making.
   */
  function togglePick(match) {
    setPicked((current) => {
      const link = match.source_url;
      if (current.some((one) => one.source_url === link)) {
        return current.filter((one) => one.source_url !== link);
      }
      if (current.length < 2) return [...current, match];
      return [current[1], match];
    });
  }

  const matches = result?.matches || [];
  // A quotation rather than an answer: the circle holds photographs the corpus
  // does not, and the second press is what approves adding them.
  const planned = Boolean(result?.planned && result?.need_embed > 0);
  const spent = Number(result?.spent_usd || 0);
  const ran = result
    ? result.embedded > 0 || result.embed_failed > 0 || result.embed_skipped > 0
    : false;

  // The smallest ceiling that will not throttle the lanes. Below it the run
  // finishes FEWER photographs than one at a time would, because a lane that has
  // not come back has not yet given back the difference between its worst case
  // and what it really cost.
  const ceilingFloor = atOnce * WORST_CASE_PER_PHOTO;
  const throttled = maxCost > 0 && maxCost < ceilingFloor;

  const pickedLinks = picked.map((one) => one.source_url);
  const rows = matches.map(toRow);
  // The left-hand photograph, as a row, so the table can mark what differs from
  // it. Null until something is picked — nothing is "different" from nothing.
  const anchor = picked[0] ? toRow(picked[0]) : null;
  // Two of the shared columns are re-drawn in this screen's own register. The
  // rest are `fmt`'s: an enum is an enum wherever it is read. But a similarity
  // is 0.8825 on Match and "88% · close" here, and this screen exists precisely
  // to keep the reviewer looking at photographs rather than at four decimals.
  const chosenColumns = AREA_ALL_COLUMNS.filter((column) =>
    visibleColumns.includes(column[0]),
  ).map((column) => {
    if (column[0] === "score") {
      return [
        ...column.slice(0, 3),
        (row) => {
          const [tone, word] = verdict(row.score);
          return (
            <span className="flex items-center gap-2 justify-end">
              <span className="font-mono tabular-nums font-semibold">{alike(row.score)}</span>
              <Badge word={tone}>{word}</Badge>
            </span>
          );
        },
      ];
    }
    if (column[0] === "note") {
      return [
        ...column.slice(0, 3),
        (row) =>
          row.note ? (
            <span
              className={`text-[11px] ${
                row.__match?.same_image && !row.__match?.is_reference
                  ? "font-medium text-destructive"
                  : "text-muted-foreground"
              }`}
            >
              {row.note}
            </span>
          ) : (
            <span className="text-muted-foreground">{EMPTY}</span>
          ),
      ];
    }
    return column;
  });
  // The pinned first column: the thumbnail and the control that puts it in the
  // bar. `source_url` is its sort key, because a column has to sort by
  // something and the link is the one value behind the picture.
  const columns = [
    [
      "source_url",
      "photo",
      "Photo",
      (row) => {
        const match = row.__match;
        const on = pickedLinks.includes(match.source_url);
        const place = pickedLinks.indexOf(match.source_url);
        return (
          <button
            type="button"
            onClick={(event) => {
              event.stopPropagation();
              togglePick(match);
            }}
            aria-pressed={on}
            title={on ? "Remove from comparison" : "Add to comparison"}
            className={`flex items-center gap-2 p-1 rounded-md border cursor-pointer transition-colors ${
              on ? "border-primary bg-primary/10" : "border-border bg-card hover:bg-muted"
            }`}
          >
            <span className="block w-10 shrink-0">
              <ImageFrame
                src={match.source_url}
                alt="Visit photograph"
                ratio="3/4"
                maxHeight="54px"
                className="rounded-sm"
              />
            </span>
            <span className="text-[10px] font-semibold text-muted-foreground w-10 text-left leading-tight">
              {on ? (place === 0 ? "first" : "second") : "compare"}
            </span>
          </button>
        );
      },
    ],
    ...chosenColumns,
  ];

  return (
    <div className="flex flex-col gap-6">
      {/* ── The top half: the ask, and what answering it costs ──────────────── */}
      <div className="grid grid-cols-1 xl:grid-cols-[minmax(320px,360px)_minmax(0,1fr)] gap-6 items-start">
        <Section title="Which dealer, and how far">
          <p className="m-0 text-xs text-muted-foreground leading-relaxed">
            Visit photos near this dealer, ranked against the dealer's own latest photo.
            Free to view. Shows how many haven't been added yet and waits for confirmation.
          </p>

          {/* Pick the dealer by what it is, for the reviewer who is working
              through the masons in a district rather than from a list of
              numbers. It fills in the box below, which stays the shortest way
              in for anyone who already has the number. */}
          <DealerPicker
            baseUrl={baseUrl}
            live={live}
            value={dealerId}
            onChange={setDealerId}
            labels={{
              type: "Kind of dealer",
              typeHint:
                "Dealer, mason, or IHB owner. Counts include everyone of that kind; only those with photos are offered below.",
              find: "Search for one",
              findHint: "Start of the dealer number only — not the code or name.",
              dealer: "Pick the dealer",
            }}
          />

          <Field label="Dealer number">
            <input
              value={dealerId}
              onChange={(event) => setDealerId(event.target.value)}
              onKeyDown={(event) => event.key === "Enter" && run()}
              placeholder="e.g. 40219"
              spellCheck="false"
              className={fieldClass}
            />
          </Field>

          <div className="flex gap-2">
            <Field label="Metres around it">
              {/* min matches step, or the box is permanently invalid. 50 m is also
                  the smallest circle worth drawing: handset GPS error alone is
                  tens of metres. */}
              <input
                type="number"
                min="50"
                step="50"
                value={radius}
                onChange={(event) => setRadius(Number(event.target.value))}
                className={`${fieldClass} tabular-nums`}
              />
            </Field>
            <Field label="How many photos">
              {/* Up to a thousand, which is the server's ceiling. Every one of
                  them is a row in the table below with a thumbnail in it, so a
                  big number is a slow table long before it is a slow search. */}
              <input
                type="number"
                min="1"
                max="1000"
                value={topK}
                onChange={(event) => setTopK(Number(event.target.value))}
                className={`${fieldClass} tabular-nums`}
              />
            </Field>
          </div>

          <Field
            label="Show me the"
            hint="Changes which photos come back, not just their order — nearest 20 and most-alike 20 are different sets. Re-runs the search for free."
          >
            <Segmented
              options={ORDERS}
              value={sortBy}
              onChange={changeOrder}
              className="w-full"
            />
          </Field>

          <PrimaryButton
            onClick={() => run(false)}
            busy={running && !adding}
            disabled={!live || !dealerId.trim()}
          >
            {running && !adding ? "Looking…" : "Show the photos"}
          </PrimaryButton>
          {running && <Progress value={progress} />}
          {!live && <Notice tone="warn">Not connected — nothing to show.</Notice>}
          {error && <Notice tone="bad">{error}</Notice>}
        </Section>

        <div className="flex flex-col gap-4 min-w-0">
          {!result && !error && (
            <Section title="Nothing yet">
              <p className="m-0 text-xs text-muted-foreground">
                Enter a dealer number and press <strong>Show the photos</strong>. Photos near
                that dealer appear here — pick any two to compare.
              </p>
            </Section>
          )}

          {result && (
            <>
              <StatRow min="150px">
                <Stat
                  label="Photos here"
                  value={count(result.in_radius)}
                  note={`within ${metres(result.radius_m)}`}
                />
                <Stat
                  label="Ready to look at"
                  value={count(result.scored)}
                  note="already added"
                />
                <Stat
                  label="Not added yet"
                  value={count(result.not_indexed)}
                  note="so they are not below"
                  tone={result.not_indexed > 0 ? "danger" : "default"}
                />
                <Stat
                  label="Showing"
                  value={count(matches.length)}
                  note={ORDERS.find((one) => one.value === result.sort_by)?.label.toLowerCase()}
                />
              </StatRow>

              {/* What everything below is being compared against. A picture, not
                  a link: the question this screen answers is visual, and the
                  reference is half of it. */}
              {result.reference_url && (
                <Section title="Compared against">
                  <div className="flex items-center gap-4">
                    <div className="w-[72px] shrink-0">
                      <ImageFrame
                        src={result.reference_url}
                        alt="The dealer's own latest photograph"
                        ratio="3/4"
                        maxHeight="96px"
                        className="rounded-md"
                      />
                    </div>
                    <p className="m-0 text-xs text-muted-foreground leading-relaxed">
                      This dealer's latest photo. Every percentage below measures how closely
                      a match resembles it.
                    </p>
                  </div>
                </Section>
              )}

              {/* The quotation. The counts above already say what is missing;
                  this is what fixing it costs and the button that agrees to it.
                  A whole panel and not a line of small print, because it is the
                  only control on this screen that spends. */}
              {planned && (
                <Section title={`Add the other ${count(result.need_embed)}?`}>
                  <p className="m-0 text-xs text-muted-foreground leading-relaxed">
                    {count(result.need_embed)} photograph(s) near this dealer haven't been
                    added, so they're not in the table and can't be compared yet. Adding them
                    costs about{" "}
                    <strong className="font-semibold text-foreground">
                      {usd(result.estimated_cost_usd)}
                    </strong>{" "}
                    total, paid once — nothing spent yet.
                  </p>

                  <div className="flex flex-wrap gap-2">
                    <Field
                      label="How many at once"
                      hint="Each photo downloads before anything else, so running several at once finishes sooner. Max 8; returns diminish past a handful."
                    >
                      <input
                        type="number"
                        min="1"
                        max={MAX_AT_ONCE}
                        value={atOnce}
                        onChange={(event) => setAtOnce(Number(event.target.value))}
                        className={`${fieldClass} tabular-nums`}
                      />
                    </Field>
                    <Field
                      label="Stop after (dollars)"
                      hint="Reserved per photo before it starts. Run stops at the first unaffordable one and reports how many are left; 0 means no ceiling."
                    >
                      <input
                        type="number"
                        min="0"
                        step="0.05"
                        value={maxCost}
                        onChange={(event) => setMaxCost(Number(event.target.value))}
                        className={`${fieldClass} tabular-nums`}
                      />
                    </Field>
                  </div>

                  {throttled && (
                    <Notice tone="warn">
                      A ceiling must cover all {count(atOnce)} lanes at once; {usd(maxCost, 2)}{" "}
                      doesn't — this run would finish <strong>fewer</strong> photos than one at
                      a time. Raise it to at least {usd(ceilingFloor, 2)}, or lower how many at
                      once.
                    </Notice>
                  )}

                  {result.need_embed > 500 && (
                    <Notice tone="warn">
                      Daily allowance is about 1,000 readings; each photo takes two, so{" "}
                      {count(result.need_embed)} needs about {count(result.need_embed * 2)} —
                      over a day's worth. The run stops when the allowance does. Use a smaller
                      circle, or finish tomorrow.
                    </Notice>
                  )}

                  <PrimaryButton
                    onClick={() => run(true)}
                    busy={adding}
                    disabled={!live || !dealerId.trim()}
                  >
                    {adding
                      ? `Adding ${count(result.need_embed)}…`
                      : `Add all ${count(result.need_embed)}`}
                  </PrimaryButton>
                  <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
                    Newest first, {count(atOnce)} at a time. If the ceiling stops the run, press{" "}
                    <strong>Show the photos</strong> again to continue from where it left off.
                  </p>
                </Section>
              )}

              {/* What the second press actually did. */}
              {ran && (
                <Section
                  title="What was added"
                  aside={<Chip label="at once">{result.concurrency}</Chip>}
                >
                  <StatRow min="140px">
                    <Stat label="Added" value={count(result.embedded)} note="now in the table" />
                    <Stat label="Cost" value={usd(spent)} note="this run" />
                    <Stat
                      label="Would not open"
                      value={count(result.embed_failed)}
                      note="the picture could not be read"
                      tone={result.embed_failed > 0 ? "danger" : "default"}
                    />
                    <Stat
                      label="Left out"
                      value={count(result.embed_skipped)}
                      note="stopped by the ceiling"
                      tone={result.embed_skipped > 0 ? "danger" : "default"}
                    />
                  </StatRow>
                  {result.embed_skipped > 0 && (
                    <Notice tone="warn">
                      The {usd(maxCost, 2)} ceiling stopped the run with{" "}
                      {count(result.embed_skipped)} photograph(s) untouched — it reserves each
                      one's worst case up front, so it admits fewer than a simple estimate
                      suggests. Raise it, or press <strong>Show the photos</strong> again to
                      continue; what's already added won't be billed twice.
                    </Notice>
                  )}
                </Section>
              )}

              {!planned && result.not_indexed > 0 && (
                <Notice tone="warn">
                  {count(result.not_indexed)} photograph(s) near this dealer haven't been added,
                  so they're not in the table below.
                </Notice>
              )}
            </>
          )}
        </div>
      </div>

      {/* ── The bottom half: the two pictures, then everything about them ───── */}
      {result && (
        <>
          <Section
            title="Side by side"
            aside={
              <div className="flex items-center gap-2">
                <span className="text-xs text-muted-foreground">
                  {picked.length === 0
                    ? "pick two from the table"
                    : picked.length === 1
                      ? "pick one more"
                      : "pressing another replaces the right-hand one"}
                </span>
                {picked.length > 0 && (
                  <GhostButton size="sm" onClick={() => setPicked([])}>
                    Clear
                  </GhostButton>
                )}
              </div>
            }
          >
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-6">
              <Slot
                match={picked[0]}
                place="First"
                onClear={() => setPicked((current) => current.slice(1))}
              />
              <Slot
                match={picked[1]}
                place="Second"
                onClear={() => setPicked((current) => current.slice(0, 1))}
              />
            </div>
          </Section>

          {/* The decision, and the only thing on this screen that outlives the
              tab. It sits directly under the two pictures because that is where
              it is made — not at the bottom, past fifty columns of readings that
              had no part in it. */}
          <Decide
            baseUrl={baseUrl}
            live={live}
            picked={picked}
            dealerId={dealerId}
            onSaved={onChanged}
          />

          <Section
            title="Everything we know about these photos"
            aside={
              <span className="text-xs text-muted-foreground">
                press a picture to put it above
              </span>
            }
            bodyless
          >
            <FieldPicker
              groups={AREA_GROUPS}
              allColumns={AREA_ALL_COLUMNS}
              visible={visibleColumns}
              onChange={setVisibleColumns}
              open={pickerOpen}
              onToggleOpen={() => setPickerOpen((open) => !open)}
            >
              <label className="flex items-center gap-2 cursor-pointer text-xs text-muted-foreground">
                <input
                  type="checkbox"
                  checked={markDiff}
                  onChange={(event) => setMarkDiff(event.target.checked)}
                />
                Mark what differs from the first photo
              </label>
            </FieldPicker>

            <DataTable
              columns={columns}
              rows={rows}
              diffAgainst={markDiff ? anchor : null}
              sort={sort}
              onSort={(key) => setSort((current) => nextSort(current, key))}
              rowKey={(row, index) => `${row.source_url}-${index}`}
              maxHeight="70vh"
              emptyMessage="Nothing near this dealer has been added yet. See the panel above for count and cost."
            />

            <div className="px-6 py-3.5 border-t border-divider text-[11px] text-muted-foreground leading-relaxed">
              Columns past the visit fields are what the vision model read from the photo on
              ingest — subject, materials, signboard, people, and screen-photograph
              indicators. A null shows as an em dash: unanswered, not answered "no". Photos
              added before this questionnaire existed have none of it.
            </div>
          </Section>
        </>
      )}
    </div>
  );
}
