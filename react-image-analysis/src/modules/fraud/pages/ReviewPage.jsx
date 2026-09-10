/**
 * Head office -- gate 4, the one place a person overrules the machine.
 *
 * Everything before this gate is arithmetic and model time. Gate 0 reads the
 * bytes for four milliseconds and costs nothing, gate 1 spends $0.002828
 * embedding and describing, gate 2 spends $0.000776 deciding whether to send the
 * photograph back, gate 3 spends between $0.0009 and $0.0045 judging a pair. Not
 * one of those has a person in it, and two of their outcomes were serious enough
 * that nobody wanted them final: a fraud finding, which accuses a named field
 * executive of filing somebody else's photograph, and a challenge, which is a
 * field executive accusing the door of being wrong about theirs. Both land here,
 * and this is the last gate before a photograph becomes a permanent floor
 * reading.
 *
 * **Oldest first, and this screen never sorts by default.** Every undecided row
 * is a photograph held out of `floor_readings` until somebody says something, so
 * the row at the top is the one that has been held longest -- the opposite order
 * from Verdict and Turned away, both read newest first, and the difference is the
 * difference between a log and a worklist. The table's sort is left unset so the
 * server's order is what shows; clicking a heading is then a deliberate act
 * rather than the state the screen opens in.
 *
 * **Two grounds, one queue, badged -- not two screens.** A fraud finding and a
 * released challenge arrive for opposite reasons, but what a reviewer has to DO
 * about them is identical: look at the photograph, look at what was said, and
 * answer yes or no with a sentence. Two screens would have produced two backlogs
 * to abandon instead of one. So the queue is one list, every row carries a chip
 * per ground, the counters and the two filter buttons split it by ground, and a
 * row carrying BOTH -- challenged in at the door and then flagged by the fraud
 * check, which is normal and is two independent reasons to look at it -- shows
 * both chips. See app/api/v1/endpoints/review.py, which argues the same case from
 * the other side of the wire.
 *
 * **A decision needs a note, and the button says so before the server does.** The
 * API answers a blank one with a 400, and this row is the only record anywhere of
 * why a flagged photograph was let through or why an objecting field executive
 * was overruled. Rather than let that 400 come back as a mystery, the two buttons
 * are disabled until there is a sentence and the placeholder says why they are.
 *
 * **After a ruling the screen re-reads rather than patching a row.** The funnel
 * state is the server's answer: the ruling is saved before `image_pipeline` is
 * moved and that move is deliberately never fatal, so a decision that stuck with
 * a funnel row that did not is a real outcome this screen has to be able to show.
 * It asks `GET /pipeline/{image_id}` afterwards and reports the state it finds --
 * `cleared`, `closed`, or nothing at all where no state is kept.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import { DealerName, ProjectName, UserName } from "../components/Subject.jsx";
import PairView, { Line } from "../components/PairView.jsx";
import {
  Badge,
  Btn,
  Chip,
  Field,
  GhostButton,
  ImageFrame,
  Modal,
  Notice,
  PageState,
  Pager,
  Section,
  Segmented,
  Spinner,
  Stat,
  StatRow,
  areaClass,
  fieldClass,
} from "../components/ui.jsx";
import {
  decideReview,
  getIntakeChallenges,
  getIntakeChecks,
  getPipelineItem,
  getReviewQueue,
  getVerdict,
  intakePhotoUrl,
  reopenReview,
} from "../api.js";
import { EMPTY, count, humanize, shortDate } from "../lib/format.js";

const PAGE = 25;

// The column holds 1024 characters and the API refuses a longer note rather than
// cutting it -- deliberately, so a reviewer never learns afterwards that the half
// of their reasoning that mattered is not in the row. The count is shown as it
// gets close, which is the only warning there can be before the refusal.
const NOTE_LIMIT = 1024;
const NOTE_WARN_AT = 900;

// How far back the two supporting reads look. Neither is a filter on the row
// being opened -- `GET /intake/challenges` takes no id, and `GET /intake` takes no
// intake id either -- so both are pages that get searched for an exact
// `intake_id` match. That match is on a key, so it either finds the right row or
// finds nothing; what it cannot do is find the WRONG row, which is the failure
// app/core/workflow_build.py exists because of. A row older than these windows
// simply shows its refusal without the rules and the sentence behind it, and the
// panel says which of the two it could not read.
const OBJECTIONS_READ = 500;
const CHECKS_READ = 200;

const SHOW = [
  { value: "queue", label: "Waiting" },
  { value: "decided", label: "Ruled on" },
];

// The two grounds, in `app/core/review_record.REASONS` order, with the sentence
// each one means. Nothing here invents a third: a ground this build has never
// heard of falls through to `humanize`, because `ReviewStore.open` accepts one and
// a row carrying it is still a photograph somebody is waiting on.
const GROUNDS = {
  // The machine's own finding, and the one that accuses a person -- so it takes
  // the solid fill, which on every other screen in this app means "this is the
  // thing you came to find".
  fraud: {
    label: "Fraud check",
    tone: "flagged",
    sentence:
      "The fraud check flagged the pair. A person decides whether the flag stands before " +
      "the photograph is allowed to become a permanent floor reading.",
  },
  // A person objecting to the machine. Outlined and not solid, on purpose: a
  // challenge is a legitimate thing for a field executive to do and reads as an
  // accusation against them if it is drawn with the same weight as a fraud
  // finding. It reaches here whatever gate 3 concluded -- a clean fraud check is
  // evidence for the reviewer, not a substitute for one.
  challenge: {
    label: "Objection",
    tone: "checked",
    sentence:
      "The door refused this photograph and the person at the site objected their way past " +
      "it. It reaches head office whatever the fraud check then said.",
  },
};

const DECISION_WORD = { true: "Let through", false: "Flag upheld" };
const DECISION_TONE = { true: "clear", false: "flagged" };

/**
 * How long ago a stored timestamp was, in seconds. Null when it cannot be read.
 *
 * Every timestamp this service writes is LOCAL time as '%Y-%m-%d %H:%M:%S', from
 * `datetime.now()`, so it is parsed against this browser's own clock: a date-time
 * with no offset is local by the language's own rule, and reading these as UTC
 * would put every row five and a half hours out -- which on a queue whose whole
 * subject is how long somebody has been waiting is the difference between "just
 * now" and "since this morning".
 *
 * **Null and not zero where the timestamp is missing or unreadable.** An unknown
 * start is not an age of nothing, and the server takes the same line on
 * `seconds_in_state` for the same reason: a row no query can date is the first
 * thing worth looking at, not the freshest.
 */
function agoSeconds(value) {
  const text = String(value || "").trim();
  if (!text) return null;
  const at = new Date(text.replace(" ", "T"));
  if (Number.isNaN(at.getTime())) return null;
  return (Date.now() - at.getTime()) / 1000;
}

/**
 * A wait, worded at the scale a reviewer acts on. EMPTY where there is no answer.
 *
 * Coarse on purpose. Nobody works this queue to the second, and the decision the
 * column exists for -- "has anybody looked at this today" -- is made in hours and
 * days. A negative wait is drawn as "just now" rather than as a negative number:
 * it means the row was stamped by a clock ahead of this browser's, which is a
 * fault about the clocks and not a finding about the photograph.
 *
 * PipelinePage has the same wording over `seconds_in_state`, which the server
 * computes rather than the browser. The two are deliberately not shared through
 * `lib/format.js` in this pass -- see the note there in the handover.
 */
function waited(seconds) {
  if (seconds === null || seconds === undefined) return EMPTY;
  if (seconds < 90) return "just now";
  const minutes = seconds / 60;
  if (minutes < 90) return `${Math.round(minutes)} min`;
  const hours = minutes / 60;
  if (hours < 36) return `${Math.round(hours)} h`;
  const days = hours / 24;
  return days < 2 ? "1 day" : `${Math.round(days)} days`;
}

/** The grounds on one row as chips. Always all of them: both is normal. */
function Grounds({ reasons }) {
  const grounds = reasons || [];
  if (!grounds.length) {
    // A row opened by something that recorded no ground. That is a gap in the
    // writer rather than a row with nothing wrong with it, and it must not read
    // as "nothing to see" -- somebody is still waiting on it.
    return <Badge word="none">No ground recorded</Badge>;
  }
  return (
    <span className="inline-flex items-center gap-1.5 flex-wrap">
      {grounds.map((ground) => (
        <Badge key={ground} word={GROUNDS[ground]?.tone || "none"}>
          {GROUNDS[ground]?.label || humanize(ground)}
        </Badge>
      ))}
    </span>
  );
}

/**
 * The fraud half of one row: the pair, the numbers off it, and the model's sentence.
 *
 * `pair` is the saved comparison as `GET /compare/{id}` hands it out, which is
 * what `PairView` takes on Verdict and on Workflow -- the same panel, so a
 * reviewer who learned to read it there does not have to learn it again here.
 *
 * Where the pair could not be read the three numbers the review row carries of
 * its own -- the verdict, the kind and the cosine -- are drawn instead, with a
 * line saying the pair itself is missing. That is not the same as there being no
 * pair: a challenge released with no neighbours in the corpus has no comparison
 * at all, and this panel is not drawn for it.
 */
function FraudEvidence({ row, pair, baseUrl, missing }) {
  const flags = pair?.flags || [];
  const sentence = flags.find((flag) => flag.detail)?.detail || pair?.judgement?.summary || "";
  return (
    <div className="flex flex-col gap-4 min-w-0">
      <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
        What the fraud check found
      </span>

      {/* The model's own sentence about this pair, first: it is what decides
          which way the decision goes, and every number under it is the working. */}
      {sentence && (
        <p className="m-0 text-sm text-foreground/85 leading-relaxed border-l-2 border-primary/40 pl-3">
          {sentence}
        </p>
      )}

      {pair ? (
        <PairView row={pair} baseUrl={baseUrl} />
      ) : !row.comparison_id ? (
        /* No pair AT ALL, which is the case this table exists for: a challenge
           released with no neighbours in the corpus produces no comparison, and
           so no id to approve -- which is why `image_reviews` is keyed on the
           photograph and `image_approvals` could not be used. It is emphatically
           not a clean fraud check, and a panel that drew an empty box here would
           be read as one. */
        <p className="m-0 text-xs text-muted-foreground leading-relaxed">
          No comparison is recorded behind this row, so there is no pair to disagree with by
          eye. That is not a clean fraud check: it means nothing was ever judged — a
          photograph with no neighbours in the corpus produces no pair at all.
        </p>
      ) : (
        <div className="flex flex-col gap-2 min-w-0">
          {missing && <Notice tone="warn">{missing}</Notice>}
          <div>
            <Line label="verdict">{row.verdict ? humanize(row.verdict) : null}</Line>
            <Line label="fraud">{row.fraud_kind ? humanize(row.fraud_kind) : null}</Line>
            <Line label="alike">
              {row.cosine === null || row.cosine === undefined ? null : row.cosine.toFixed(4)}
            </Line>
          </div>
        </div>
      )}

      <div className="flex flex-wrap gap-1.5">
        {row.verdict && <Chip label="verdict">{humanize(row.verdict)}</Chip>}
        {row.fraud_kind && <Chip label="fraud">{humanize(row.fraud_kind)}</Chip>}
        {row.cosine !== null && row.cosine !== undefined && (
          <Chip label="cosine">{row.cosine.toFixed(4)}</Chip>
        )}
        {row.comparison_id && <Chip label="pair">{row.comparison_id.slice(0, 12)}</Chip>}
      </div>
    </div>
  );
}

/**
 * The challenge half: what the door refused, and what the objector said back.
 *
 * Three facts, and the screen is careful to keep them apart. The refusal is the
 * gate's, and it STANDS -- releasing a photograph never overwrote the verdict,
 * because that verdict is the evidence the intake rules get re-fitted against.
 * The rules tripped are the gate's too, and the whole list is drawn rather than
 * only the one that carried the refusal: the argument being made is often about a
 * second rule that fired quietly. The sentence is the objector's, and it is the
 * only thing on this panel written by somebody who was actually at the site.
 *
 * `released` is three-state and **null renders as nothing**. Null means the
 * question was never reached -- the release is switched off, or the objection was
 * to an ACCEPT, which asks for the photograph to be kept out and releases
 * nothing. False means a release was tried and could not be done: a refused
 * upload with no link and no kept original has no bytes left to ingest. Drawing a
 * cross for the null would be inventing a decision nobody took.
 */
function ChallengeEvidence({ row, check, objection, baseUrl, missing }) {
  const rules = check?.reasons || [];
  return (
    <div className="flex flex-col gap-4 min-w-0">
      <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
        What the door refused, and the objection to it
      </span>

      <div className="grid grid-cols-1 sm:grid-cols-[minmax(180px,240px)_minmax(0,1fr)] gap-5">
        <div className="flex flex-col gap-2 min-w-0">
          {/* The thumbnail kept at check time, and the original link only as a
              fallback: a refused upload has no link at all, and where there IS
              one the thumbnail still loads without a round trip to S3. */}
          <ImageFrame
            src={
              row.has_photo && row.intake_id
                ? intakePhotoUrl(baseUrl, row.intake_id)
                : check?.source_url || ""
            }
            alt=""
            maxHeight="300px"
          />
          {!row.has_photo && (
            <span className="text-[11px] text-muted-foreground">
              No photo was kept for this check. A reviewer asked to decide without a picture
              should know that is why.
            </span>
          )}
        </div>

        <div className="flex flex-col gap-4 min-w-0">
          <div className="flex flex-col gap-1">
            <span className="text-[11px] text-muted-foreground">The refusal</span>
            <div className="flex flex-wrap gap-1.5">
              {row.primary_reason ? (
                <Badge word="flagged">{humanize(row.primary_reason)}</Badge>
              ) : (
                <span className="text-[11px] text-muted-foreground">
                  No door rule is recorded against this row.
                </span>
              )}
            </div>
          </div>

          {rules.length > 0 && (
            <div className="flex flex-col gap-1">
              <span className="text-[11px] text-muted-foreground">Rules tripped</span>
              <div className="flex flex-wrap gap-1.5">
                {rules.map((rule) => (
                  <Badge key={rule} word={rule === row.primary_reason ? "flagged" : "none"}>
                    {humanize(rule)}
                  </Badge>
                ))}
              </div>
            </div>
          )}

          {objection?.reason ? (
            <div className="flex flex-col gap-1">
              <span className="text-[11px] text-muted-foreground">
                What the objector said
              </span>
              <p className="m-0 text-sm text-foreground/85 leading-relaxed border-l-2 border-border pl-3">
                {objection.reason}
                {objection.challenger && (
                  <span className="text-muted-foreground"> — {objection.challenger}</span>
                )}
              </p>
            </div>
          ) : null}

          <div className="flex flex-wrap gap-1.5">
            {check?.verdict && <Chip label="door">{humanize(check.verdict)}</Chip>}
            {check?.stage && <Chip label="decided by">{humanize(check.stage)}</Chip>}
            {check?.checked_at && <Chip label="checked">{shortDate(check.checked_at)}</Chip>}
            {/* Three-state, and the null is drawn as nothing at all. */}
            {objection?.released === true && <Badge word="indexed">Released</Badge>}
            {objection?.released === false && (
              <Badge word="error">Release could not be done</Badge>
            )}
            {objection?.released_at && (
              <Chip label="released">{shortDate(objection.released_at)}</Chip>
            )}
          </div>

          {missing && <Notice tone="warn">{missing}</Notice>}
        </div>
      </div>
    </div>
  );
}

/**
 * The form a ruling is made on: a name, a sentence, and two buttons.
 *
 * The name is a name the caller types and not an authenticated identity -- this
 * service has no authentication and does not pretend to -- and the API accepts it
 * empty, because an unsigned decision is worth more than a decision nobody could
 * record. It is remembered in `localStorage` all the same: retyping it on every
 * row is how a reviewer ends up leaving it blank.
 *
 * The sentence is required, and the buttons stay disabled without it. That is the
 * 400 the API would answer with, moved to where somebody can act on it.
 */
function DecisionForm({ reviewer, onReviewer, note, onNote, onApprove, onReject, busy }) {
  const sentence = note.trim();
  const tooLong = note.length > NOTE_LIMIT;
  const why = sentence
    ? undefined
    : "Write why first — a rejection closes this photograph for good and an approval " +
      "overrides the fraud check, and neither can be argued with afterwards without a sentence.";
  return (
    <div className="flex flex-col gap-3 pt-4 border-t border-divider">
      <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
        The ruling
      </span>

      <div className="flex flex-wrap gap-3">
        <Field label="Who is deciding" className="max-w-56">
          <input
            value={reviewer}
            onChange={(event) => onReviewer(event.target.value)}
            spellCheck="false"
            placeholder="your name"
            aria-label="Who is deciding"
            className={fieldClass}
          />
        </Field>
      </div>

      <Field
        label="Why"
        hint={
          note.length >= NOTE_WARN_AT
            ? `${count(note.length)} of ${count(NOTE_LIMIT)} characters. Longer than that is ` +
              "refused rather than cut short, so it cannot lose the half that mattered."
            : "The only record there will ever be of this decision. It is what the field " +
              "executive it lands on gets to argue with."
        }
      >
        <textarea
          value={note}
          onChange={(event) => onNote(event.target.value)}
          rows={3}
          placeholder="Required — say why. Without it the decision is refused."
          aria-label="Why"
          className={areaClass}
        />
      </Field>

      {tooLong && (
        <Notice tone="bad">
          {count(note.length)} characters. The column holds {count(NOTE_LIMIT)} and the API
          refuses a longer note rather than cutting it. Shorten it.
        </Notice>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <Btn
          kind="primary"
          onClick={onApprove}
          busy={busy}
          disabled={!sentence || tooLong}
          title={why || "Let it through to a stage reading"}
        >
          Approve — let it through
        </Btn>
        <Btn
          kind="destructive"
          onClick={onReject}
          busy={busy}
          disabled={!sentence || tooLong}
          title={why || "Uphold the flag. The photograph is closed and gate 5 never sees it."}
        >
          Reject — uphold the flag
        </Btn>
        <span className="text-[11px] text-muted-foreground">
          Approving sends it to a floor reading. Rejecting closes it for good.
        </span>
      </div>
    </div>
  );
}

/** One row opened: the evidence for each ground it carries, then the ruling. */
function ReviewDetail({
  row,
  context,
  baseUrl,
  onClose,
  onPrev,
  onNext,
  onNavigate,
  reviewer,
  onReviewer,
  note,
  onNote,
  onApprove,
  onReject,
  onReopen,
  busy,
  error,
}) {
  if (!row) return null;
  const grounds = row.reason || [];
  const decided = row.decision === true || row.decision === false;
  // The fraud panel is drawn for a row with a pair behind it, whichever ground
  // opened it: a challenge that was then compared has a comparison, and the
  // reviewer needs to see it. The challenge panel is drawn for the ground, not
  // for the intake id -- a released challenge always has a door rule to show.
  const showFraud = Boolean(row.comparison_id) || grounds.includes("fraud");
  const showChallenge = grounds.includes("challenge") || Boolean(row.primary_reason);
  return (
    <Modal
      open
      onClose={onClose}
      onPrev={onPrev}
      onNext={onNext}
      maxWidth="920px"
      title={
        <span className="flex items-center gap-3 flex-wrap min-w-0">
          <Grounds reasons={grounds} />
          <span className="text-xs text-muted-foreground truncate">
            <DealerName id={row.dealer_id} name={row.dealer_name} />
          </span>
        </span>
      }
      aside={
        <div className="flex items-center gap-3">
          {decided && (
            <GhostButton
              size="sm"
              onClick={onReopen}
              disabled={busy}
              title="Put it back on the queue. The earlier sentence stays where it is."
            >
              Reopen
            </GhostButton>
          )}
          {/* The same photograph, followed through every gate. Handing over the
              corpus id means the Workflow screen scopes itself to THIS row. */}
          {onNavigate && row.image_id && (
            <GhostButton
              size="sm"
              title="Follow this photograph through the whole pipeline"
              onClick={() =>
                onNavigate("workflow", {
                  subject: {
                    image_id: row.image_id,
                    source_url: context.pair?.left_url || "",
                    comparison_ids: row.comparison_id ? [row.comparison_id] : [],
                    label: row.dealer_name || "this photo",
                  },
                })
              }
            >
              View in workflow →
            </GhostButton>
          )}
        </div>
      }
    >
      {/* Why this row is here at all, in words, once per ground. A reviewer
          meeting the queue for the first time cannot be expected to know that a
          chip reading "Objection" means a person overruled the door. */}
      <div className="flex flex-col gap-2">
        {grounds.map((ground) => (
          <p
            key={ground}
            className="m-0 text-xs text-muted-foreground leading-relaxed border-l-2 border-border pl-3"
          >
            {GROUNDS[ground]?.sentence ||
              "This row was opened on a ground this screen does not recognise. Somebody is " +
                "still waiting on it."}
          </p>
        ))}
      </div>

      {context.loading && (
        <span className="inline-flex items-center gap-1.5 text-[11px] text-muted-foreground">
          <Spinner />
          Reading the evidence behind this row…
        </span>
      )}

      {showFraud && (
        <FraudEvidence
          row={row}
          pair={context.pair}
          baseUrl={baseUrl}
          missing={context.pairMissing}
        />
      )}

      {showChallenge && (
        <ChallengeEvidence
          row={row}
          check={context.check}
          objection={context.objection}
          baseUrl={baseUrl}
          missing={context.doorMissing}
        />
      )}

      <div className="flex flex-wrap gap-1.5">
        <Chip label="waiting">{waited(agoSeconds(row.opened_at))}</Chip>
        {row.opened_at && <Chip label="opened">{shortDate(row.opened_at)}</Chip>}
        {row.image_id && <Chip label="image">{row.image_id.slice(0, 12)}</Chip>}
        {row.intake_id && <Chip label="check">{row.intake_id.slice(0, 12)}</Chip>}
      </div>

      {/* A ruling already made. `decided_at` with a null `decision` is a reopened
          row and reads correctly: somebody ruled at that moment, and the ruling
          has since been taken off -- so the sentence is drawn whenever there is
          one, and the badge only where there is a decision standing. */}
      {(decided || row.note) && (
        <div className="flex flex-col gap-2 pt-4 border-t border-divider">
          <div className="flex flex-wrap items-center gap-2">
            {decided && (
              <Badge word={DECISION_TONE[row.decision]}>{DECISION_WORD[row.decision]}</Badge>
            )}
            {!decided && row.decided_at && (
              <span className="text-[11px] text-muted-foreground">
                Ruled on and reopened — it is waiting again.
              </span>
            )}
            {row.reviewer && (
              <span className="text-[11px] text-muted-foreground">by {row.reviewer}</span>
            )}
            {row.decided_at && (
              <span className="text-[11px] text-muted-foreground">
                {shortDate(row.decided_at)}
              </span>
            )}
          </div>
          {row.note && (
            <p className="m-0 text-xs text-foreground/85 leading-relaxed border-l-2 border-border pl-3">
              {row.note}
            </p>
          )}
        </div>
      )}

      {/* The refusal, where the press happened. It is also on the screen behind
          this overlay, and behind it is exactly where a reviewer cannot see it:
          the note they wrote is still in the box, the button did nothing, and the
          sentence saying why was drawn under a modal. */}
      {error && <Notice tone="bad">{error}</Notice>}

      {!decided && (
        <DecisionForm
          reviewer={reviewer}
          onReviewer={onReviewer}
          note={note}
          onNote={onNote}
          onApprove={onApprove}
          onReject={onReject}
          busy={busy}
        />
      )}
    </Modal>
  );
}

export default function ReviewPage({ baseUrl, live, revision, onChanged, onNavigate }) {
  // Opens on the work, not the archive.
  const [show, setShow] = useState("queue");
  const [ground, setGround] = useState("");
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState({
    items: [],
    total: 0,
    counts: {},
    depth: 0,
    oldest: null,
    saving: true,
    // Which page `items` actually holds. Not the same as `offset`, which changes
    // the moment somebody pages: the two differ for as long as a fetch is out,
    // and that gap is what tells a pending page turn whether its rows landed.
    loadedOffset: 0,
  });
  // Whether the first answer has come back. Every counter here starts at zero and
  // "0 waiting" is a finding -- it must not be drawn until it is one.
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // The server's account of the last ruling, kept until the next one. Not what
  // was pressed: `decision` comes back off the freshly-read row and `state` off
  // `image_pipeline`, so a ruling that stuck with a funnel row that did not move
  // says so here instead of being reported as a clean pass.
  const [ruling, setRuling] = useState(null);
  const [deciding, setDeciding] = useState("");
  const [sort, setSort] = useState({ key: null, dir: "desc" });

  // The open row, by id rather than by object: a re-read behind the overlay
  // reopens the fresh row instead of pinning the one that was on screen.
  const [openId, setOpenId] = useState("");
  // The same id written synchronously. `openId` is only visible to the next
  // render, so two arrow presses inside one frame -- what holding the key down
  // does -- both read the index of the row BEFORE either of them, and the second
  // is silently lost. Every open goes through `openRow`.
  const openIdRef = useRef("");
  const [note, setNote] = useState("");
  const openRow = useCallback((id) => {
    openIdRef.current = id;
    setOpenId(id);
    // The note belongs to the row it was written about. Carrying it to the next
    // one is how a sentence about a duplicate photograph ends up filed against
    // somebody else's objection.
    setNote("");
  }, []);
  // A step that ran off the end of the page: which page it waits for, and which
  // end of it to open when it arrives.
  const [stepTo, setStepTo] = useState(null);

  // Remembered, because it is the same person all afternoon. A preference, like
  // the list-or-grid choice on Verdict and Turned away, and kept under its own
  // key beside theirs.
  const [reviewer, setReviewer] = useState(
    () => window.localStorage.getItem("vv.reviewer") || "",
  );
  useEffect(() => window.localStorage.setItem("vv.reviewer", reviewer), [reviewer]);

  // What the evidence reads came back with for the open row. Held apart from the
  // row itself because it is fetched per open and can fail on its own: a pair
  // that could not be read must not blank the ruling form beside it.
  const [context, setContext] = useState({
    imageId: "",
    loading: false,
    pair: null,
    check: null,
    objection: null,
    pairMissing: "",
    doorMissing: "",
  });

  const load = useCallback(
    (signal) => {
      if (!live) return;
      setBusy(true);
      getReviewQueue(
        baseUrl,
        {
          limit: PAGE,
          offset,
          reason: ground || undefined,
          // Omitted rather than false for the queue: the API reads an absent
          // `decided` as the queue already, and there is deliberately no option
          // for both halves at once.
          decided: show === "decided" ? true : undefined,
        },
        signal,
      )
        .then((body) => {
          setData({
            items: body.items || [],
            total: body.total || 0,
            counts: body.counts || {},
            depth: body.depth || 0,
            oldest: body.oldest || null,
            saving: body.saving !== false,
            loadedOffset: offset,
          });
          setError("");
          setLoaded(true);
        })
        .catch((exc) => {
          // `loaded` is deliberately not set: a first load that failed has no
          // numbers to show, and the screen says so on its own card rather than
          // drawing zeroes with an error strip over them.
          if (exc.name !== "AbortError") setError(exc.message);
        })
        .finally(() => {
          if (!signal?.aborted) setBusy(false);
        });
    },
    [baseUrl, live, offset, ground, show],
  );

  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [load, revision]);

  const { items, total, counts, depth, oldest, saving, loadedOffset } = data;
  const openAt = items.findIndex((one) => one.image_id === openId);
  const open = openAt >= 0 ? items[openAt] : null;
  const pages = Math.max(Math.ceil(total / PAGE), 1);
  const page = Math.floor(offset / PAGE);

  /**
   * The evidence behind the open row: the pair, the door's check, the objection.
   *
   * Three reads, in parallel, each allowed to fail on its own. None of them is
   * fatal: a reviewer can still rule with the numbers the review row itself
   * carries, and a panel that refused to draw because a supporting read failed
   * would hold up a photograph over a missing thumbnail.
   *
   * The two door reads are searched for an exact `intake_id`, never for a
   * plausible-looking nearest row -- see the note on OBJECTIONS_READ.
   */
  useEffect(() => {
    if (!open || !live) {
      setContext({
        imageId: "",
        loading: false,
        pair: null,
        check: null,
        objection: null,
        pairMissing: "",
        doorMissing: "",
      });
      return undefined;
    }
    const controller = new AbortController();
    const imageId = open.image_id;
    const intakeId = String(open.intake_id || "").trim();
    const wantsDoor = Boolean(intakeId);
    setContext((current) =>
      current.imageId === imageId
        ? { ...current, loading: true }
        : {
            imageId,
            loading: true,
            pair: null,
            check: null,
            objection: null,
            pairMissing: "",
            doorMissing: "",
          },
    );

    const pairRead = open.comparison_id
      ? getVerdict(baseUrl, open.comparison_id, controller.signal).catch((exc) => {
          if (exc.name === "AbortError") throw exc;
          return { __failed: exc.message };
        })
      : Promise.resolve(null);
    const objectionRead = wantsDoor
      ? getIntakeChallenges(baseUrl, { limit: OBJECTIONS_READ }, controller.signal)
          .then((body) =>
            (body.challenges || []).find(
              (one) => String(one.intake_id || "").trim() === intakeId,
            ) || null,
          )
          .catch((exc) => {
            if (exc.name === "AbortError") throw exc;
            return { __failed: exc.message };
          })
      : Promise.resolve(null);
    // Narrowed to the account and to the refusals, which on a real dealer is a
    // handful of rows. Skipped entirely without an account number: an upload with
    // no dealer on it cannot be narrowed, and reading 200 unrelated refusals to
    // look for one id is a page of somebody else's photographs.
    const checkRead =
      wantsDoor && open.dealer_id
        ? getIntakeChecks(
            baseUrl,
            { limit: CHECKS_READ, verdict: "reupload", dealer_id: open.dealer_id },
            controller.signal,
          )
            .then((body) =>
              (body.checks || []).find(
                (one) => String(one.intake_id || "").trim() === intakeId,
              ) || null,
            )
            .catch((exc) => {
              if (exc.name === "AbortError") throw exc;
              return { __failed: exc.message };
            })
        : Promise.resolve(null);

    Promise.all([pairRead, objectionRead, checkRead])
      .then(([pair, objection, check]) => {
        if (controller.signal.aborted) return;
        const pairFailed = pair && pair.__failed;
        const objectionFailed = objection && objection.__failed;
        const checkFailed = check && check.__failed;
        setContext({
          imageId,
          loading: false,
          pair: pairFailed ? null : pair,
          objection: objectionFailed ? null : objection,
          check: checkFailed ? null : check,
          pairMissing: pairFailed
            ? `The saved comparison could not be read (${pair.__failed}). The numbers below are ` +
              "the ones the review row carries; the two photographs are not."
            : "",
          doorMissing: objectionFailed
            ? `The objections queue could not be read (${objection.__failed}), so the sentence ` +
              "the objector wrote is not shown."
            : checkFailed
              ? `The intake log could not be read (${check.__failed}), so the full list of rules ` +
                "this photograph tripped is not shown."
              : "",
        });
      })
      .catch((exc) => {
        if (exc.name !== "AbortError") {
          setContext((current) => ({ ...current, loading: false }));
        }
      });

    return () => controller.abort();
  }, [open, baseUrl, live]);

  /**
   * Step one row, turning the page when the step runs off the end of it.
   *
   * The same stepper Verdict and Turned away carry, and it is worth more here
   * than on either: this is a worklist read top to bottom, and a stepper confined
   * to the loaded rows stops every twenty-five.
   */
  function step(by) {
    const at = items.findIndex((one) => one.image_id === openIdRef.current);
    const next = at + by;
    if (next >= 0 && next < items.length) {
      openRow(items[next].image_id);
      return;
    }
    const toPage = page + by;
    if (toPage < 0 || toPage >= pages) return;
    const toOffset = toPage * PAGE;
    setStepTo({ offset: toOffset, edge: by > 0 ? "first" : "last" });
    setOffset(toOffset);
  }

  // The page a step asked for has landed: open the end it was walking towards.
  // Keyed on `loadedOffset` and not `offset` -- `offset` changes when the fetch
  // STARTS, and resolving on that would open a row of the page being left behind.
  useEffect(() => {
    if (!stepTo || loadedOffset !== stepTo.offset) return;
    if (!items.length) {
      setStepTo(null);
      return;
    }
    const at = stepTo.edge === "first" ? 0 : items.length - 1;
    openRow(items[at].image_id);
    setStepTo(null);
  }, [stepTo, loadedOffset, items, openRow]);

  /**
   * Record one ruling, then ask the server what became of the photograph.
   *
   * Two reads follow the write and neither is optional. `GET /pipeline/{id}` is
   * where the funnel state comes from: the API saves the ruling BEFORE it moves
   * the row and the move is never fatal, so "approved" and "still `in_review`" is
   * a real pair of facts and the screen has to be able to say so. And the list is
   * re-read rather than patched, because a decided row leaves the queue -- a page
   * of twenty-five minus one is twenty-four plus whatever moved up.
   */
  async function decide(row, approved) {
    const sentence = note.trim();
    if (!sentence || deciding) return;
    setDeciding(row.image_id);
    try {
      const ruled = await decideReview(baseUrl, row.image_id, {
        approved,
        reviewer: reviewer.trim(),
        note: sentence,
      });
      let state = "";
      try {
        state = (await getPipelineItem(baseUrl, row.image_id))?.state || "";
      } catch {
        // No funnel row, no state kept, or the read failed. The ruling stands
        // either way and is already saved; this is the sentence on the banner
        // getting shorter, not an error to put in front of the reviewer.
        state = "";
      }
      setRuling({
        imageId: ruled?.image_id || row.image_id,
        // Off the server's row, not off the button.
        decision: ruled?.decision,
        reviewer: ruled?.reviewer || "",
        state,
      });
      setError("");
      openRow("");
      load();
      onChanged?.();
    } catch (exc) {
      setError(exc.message);
    } finally {
      setDeciding("");
    }
  }

  /** Take a ruling off. No note: the earlier sentence stays exactly where it is. */
  async function reopen(row) {
    if (deciding) return;
    setDeciding(row.image_id);
    try {
      await reopenReview(baseUrl, row.image_id);
      let state = "";
      try {
        state = (await getPipelineItem(baseUrl, row.image_id))?.state || "";
      } catch {
        state = "";
      }
      setRuling({ imageId: row.image_id, decision: null, reviewer: "", state, reopened: true });
      setError("");
      openRow("");
      load();
      onChanged?.();
    } catch (exc) {
      setError(exc.message);
    } finally {
      setDeciding("");
    }
  }

  // The two grounds as counters and as the split. `_open` while the queue is
  // showing, `_total` while the log is: a button reading "Fraud · 0" over a log of
  // forty decided fraud findings is the wrong number in the wrong place.
  const half = show === "decided" ? "total" : "open";
  const groundCounts = Object.keys(GROUNDS).map((key) => ({
    key,
    label: GROUNDS[key].label,
    rows: counts[`${key}_${half}`] || 0,
  }));
  const ruled = (counts.approved || 0) + (counts.rejected || 0);

  const rows = items.map((row) => ({
    ...row,
    grounds: (row.reason || []).map((one) => GROUNDS[one]?.label || humanize(one)).join(" · "),
    ground_list: row.reason || [],
    waiting: waited(agoSeconds(row.opened_at)),
    dealer: row.dealer_name || (row.dealer_id ? "unnamed dealer" : null),
    // Null stays null: an unjudged pair is not `different`, and no pair at all is
    // not a clean fraud check.
    fraud_check: row.fraud_kind
      ? humanize(row.fraud_kind)
      : row.verdict
        ? humanize(row.verdict)
        : null,
    door: row.primary_reason ? humanize(row.primary_reason) : null,
    // Three-state, and the null is the ordinary case here: it is every row on the
    // queue. Nothing is drawn for it.
    ruling_label:
      row.decision === true || row.decision === false ? DECISION_WORD[row.decision] : null,
  }));

  const columns = [
    ["grounds", "badge", "Why it's here", (row) => <Grounds reasons={row.ground_list} />],
    ["waiting", "text", show === "decided" ? "Since" : "Waiting"],
    ["dealer", "id", "Dealer", (row) => (
      <DealerName id={row.dealer_id} name={row.dealer_name} />
    )],
    ["project", "id", "Project", (row) => (
      <ProjectName id={row.project_id} dealerId={row.dealer_id} name={row.project_name} />
    )],
    ["fraud_check", "text", "Fraud check"],
    ["cosine", "score", "Alike"],
    ["door", "id", "Door rule"],
    ...(show === "decided"
      ? [
          [
            "ruling_label",
            "badge",
            "Ruling",
            (row) =>
              row.ruling_label ? (
                <Badge word={DECISION_TONE[row.decision]}>{row.ruling_label}</Badge>
              ) : (
                // A reopened row inside the log: decided once, and waiting again.
                <span className="text-[11px] text-muted-foreground">waiting again</span>
              ),
          ],
        ]
      : []),
  ];

  const emptyMessage =
    show === "decided"
      ? ground
        ? `Nothing has been ruled on under “${GROUNDS[ground]?.label || ground}”.`
        : "Nothing has been ruled on yet."
      : ground
        ? `Nothing is waiting under “${GROUNDS[ground]?.label || ground}”. Clear the ground to see the rest.`
        : "Nothing is waiting on a person. Every flagged photograph and every objection has been ruled on.";

  // Before the first answer: the card, not the screen. After every hook, so the
  // hook order is the same down both branches.
  if (!loaded) {
    return error ? (
      <PageState
        kind="database"
        title="The head office queue did not load"
        detail={error}
        action="Try again"
        onRetry={() => load()}
      />
    ) : (
      <PageState
        kind="loading"
        title="Loading the queue…"
        detail="Reading what is waiting on a person."
      />
    );
  }

  return (
    <div className="flex flex-col gap-6">
      {/* Over the whole table, never over the page: a ground filter or a small
          limit must not be able to make a backlog look shallow. */}
      <StatRow min="130px" size="sm">
        <Stat
          label="Waiting"
          value={count(depth)}
          note="held on a person"
          tone={depth > 0 ? "danger" : "default"}
        />
        <Stat
          label={GROUNDS.fraud.label}
          value={count(counts.fraud_open || 0)}
          note="flagged, undecided"
        />
        <Stat
          label={GROUNDS.challenge.label}
          value={count(counts.challenge_open || 0)}
          note="objections, undecided"
        />
        <Stat
          label="Longest wait"
          value={oldest ? waited(agoSeconds(oldest)) : EMPTY}
          // An `oldest` that stops moving while `Waiting` stays put is what an
          // abandoned queue looks like from outside, and it is the only way this
          // service can see that nobody is reviewing.
          note={oldest ? "the oldest undecided row" : "nothing outstanding"}
        />
        <Stat label="Ruled on" value={count(ruled)} note="decisions recorded" tone="muted" />
      </StatRow>

      {/* One button per ground, with how many rows carry it. The two do NOT add
          up to the total, deliberately: a photograph challenged in and then
          flagged is counted under both, because it is two independent reasons to
          look at it. */}
      <Section bodyLayout="flex flex-wrap items-center gap-2">
        {groundCounts.map((one) => (
          <GhostButton
            key={one.key}
            size="sm"
            active={ground === one.key}
            onClick={() => {
              setGround(ground === one.key ? "" : one.key);
              setOffset(0);
            }}
          >
            {one.label} · {count(one.rows)}
          </GhostButton>
        ))}
        <span className="text-[11px] text-muted-foreground">
          A photograph can carry both grounds, so these two do not add up to the total.
        </span>
      </Section>

      {ruling && (
        <Notice tone={ruling.reopened ? "warn" : "ok"}>
          {ruling.reopened ? (
            <>
              The ruling on <strong>{ruling.imageId.slice(0, 12)}</strong> was taken off. It is
              waiting again, and the sentence behind the earlier decision is still on the row.
            </>
          ) : (
            <>
              {ruling.decision === true
                ? "Let through"
                : ruling.decision === false
                  ? "Flag upheld"
                  : "Recorded"}{" "}
              on <strong>{ruling.imageId.slice(0, 12)}</strong>
              {ruling.reviewer ? ` by ${ruling.reviewer}` : ""}.{" "}
              {/* Where the funnel actually put it, asked rather than assumed. The
                  ruling is saved before the state is moved and that move is never
                  fatal, so a state that did not follow is worth saying out loud. */}
              {ruling.state ? (
                <>
                  The pipeline now holds it at <strong>{humanize(ruling.state)}</strong>.
                </>
              ) : (
                <>No pipeline state came back for it, so the funnel may not have moved.</>
              )}
            </>
          )}
        </Notice>
      )}

      <Section
        title="Waiting on head office"
        aside={<span className="text-xs text-muted-foreground">{count(total)} row(s)</span>}
        bodyless
      >
        <div className="px-6 py-3.5 border-b border-divider flex flex-wrap items-center gap-3">
          <Segmented
            options={SHOW}
            value={show}
            onChange={(next) => {
              setShow(next);
              setOffset(0);
              openRow("");
            }}
          />
          {ground && (
            <GhostButton
              size="sm"
              onClick={() => {
                setGround("");
                setOffset(0);
              }}
            >
              Clear ground
            </GhostButton>
          )}
          <GhostButton size="sm" onClick={() => load()}>
            Refresh
          </GhostButton>
          {busy && (
            <span className="ml-auto inline-flex items-center gap-1.5 text-[11px] text-muted-foreground">
              <Spinner />
              Loading…
            </span>
          )}
        </div>

        {!live && (
          <div className="px-6 pt-4">
            <Notice tone="warn">Not connected — nothing to show.</Notice>
          </div>
        )}
        {!saving && (
          <div className="px-6 pt-4">
            <Notice tone="warn">
              No record database is configured, so there is no review table at all. This queue is
              empty for that reason and not because nothing was ever flagged — and nothing can
              open a row while it stays that way.
            </Notice>
          </div>
        )}
        {error && (
          <div className="px-6 pt-4">
            <Notice tone="bad">{error}</Notice>
          </div>
        )}

        {/* Dimmed, not blanked, while the next page is out: the rows on screen are
            the page you just left, and greying them says so without the table
            collapsing and jumping the pager out from under the cursor. */}
        <div
          className={`transition-opacity duration-150 motion-reduce:transition-none ${
            busy ? "opacity-45" : "opacity-100"
          }`}
          aria-busy={busy}
        >
          <DataTable
            plain
            columns={columns}
            rows={rows}
            // Unset by default, so what shows is the server's order -- oldest
            // first on the queue, newest first on the log. Sorting is then
            // something somebody asked for.
            sort={sort}
            onSort={(key) => setSort((current) => nextSort(current, key))}
            onSelectRow={(row) => openRow(row.image_id)}
            rowKey={(row, index) => row.image_id || index}
            maxHeight="60vh"
            emptyMessage={emptyMessage}
          />
        </div>

        <div className="px-6 py-3.5 border-t border-divider flex items-center justify-between gap-3 flex-wrap">
          <span className="text-[11px] text-muted-foreground">
            {show === "decided"
              ? "Newest ruling first. Reopen one to put it back on the queue."
              : "Oldest first — somebody is waiting on every row. Click one to rule on it."}
          </span>
          <span className="ml-auto mr-2 text-[11px] text-muted-foreground tabular-nums shrink-0">
            {total
              ? `${count(offset + 1)}–${count(Math.min(offset + PAGE, total))} of ${count(total)}`
              : null}
          </span>
          <Pager total={total} limit={PAGE} offset={offset} onOffset={setOffset} />
        </div>
      </Section>

      <ReviewDetail
        row={open}
        context={context}
        baseUrl={baseUrl}
        onNavigate={onNavigate}
        reviewer={reviewer}
        onReviewer={setReviewer}
        note={note}
        onNote={setNote}
        busy={Boolean(deciding)}
        error={error}
        onApprove={() => open && decide(open, true)}
        onReject={() => open && decide(open, false)}
        onReopen={() => open && reopen(open)}
        onClose={() => {
          openRow("");
          setStepTo(null);
        }}
        // Disabled while a page turn is in flight: a second press would queue a
        // step against rows that are about to be replaced.
        onPrev={stepTo ? null : openAt > 0 || page > 0 ? () => step(-1) : null}
        onNext={
          stepTo
            ? null
            : openAt >= 0 && (openAt < items.length - 1 || page < pages - 1)
              ? () => step(1)
              : null
        }
      />
    </div>
  );
}
