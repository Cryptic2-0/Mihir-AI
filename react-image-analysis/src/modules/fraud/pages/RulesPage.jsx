/**
 * Stage rules — what each rung of the ladder means, rewritten in plain English.
 *
 * One of the fifty-nine questions the vision model is asked carries almost all
 * of the judgement: `construction_stage`, whose definitions say what each rung
 * LOOKS LIKE. Two thousand characters decide whether a column stub reads as
 * foundation or as structure. Until now that wording needed a code change.
 *
 * The loop is: write what should change, generate, read what changed, publish.
 *
 * **The wording and the stages are edited separately.** "Change it" edits what
 * the stages MEAN; the server refuses a body that drops a live stage or invents
 * one, so that diff is always rung-by-rung. "Edit stages" changes WHICH stages
 * there are -- add, rename, move, delete -- and each of those publishes a version
 * whose definition lines are rewritten to match, server-side.
 *
 * **Publishing is live on the next photograph and is not measured.** That is a
 * deliberate trade and worth knowing: prompt wording in this service has broken
 * things quietly before. Every publish is a version, the one before it is one
 * press away, and every reading records which version produced it.
 */
import { useCallback, useEffect, useMemo, useState } from "react";

import {
  Badge,
  Chip,
  Field,
  GhostButton,
  Modal,
  Notice,
  PageState,
  PrimaryButton,
  Section,
  Segmented,
  Select,
  Spinner,
  areaClass,
  fieldClass,
} from "../components/ui.jsx";
import {
  activateStageRules,
  addStage,
  defineStage,
  deleteStage,
  deleteStageDraft,
  draftStageRules,
  getStageRules,
  moveStage,
  publishStageRules,
  renameStage,
  saveStageDraft,
} from "../api.js";
import { count, shortDate } from "../lib/format.js";
import { useDelayed } from "../lib/useDelayed.js";
import { ScreenSkeleton } from "../components/Skeleton.jsx";
import WatchControls from "../components/WatchControls.jsx";
import VerdictRulesPanel from "./VerdictRulesPanel.jsx";

/**
 * One body as `{rung: definition}`, plus whatever preamble sat above the rungs.
 *
 * The definitions are one line each, beginning `rung_name: `, and the opening
 * lines are guidance about how to judge rather than a rung. Splitting them apart
 * is what lets the comparison below be per rung instead of per character.
 */
function parse(body, stages) {
  const known = new Set(stages);
  const rungs = {};
  const preamble = [];
  for (const line of String(body || "").split("\n")) {
    const at = line.indexOf(":");
    const head = at > 0 ? line.slice(0, at).trim() : "";
    if (head && known.has(head)) {
      rungs[head] = line.slice(at + 1).trim();
    } else if (line.trim()) {
      preamble.push(line.trim());
    }
  }
  return { rungs, preamble: preamble.join(" ") };
}

/**
 * The name of a rung, in its own box, to the left of what it means.
 *
 * Kept as one component because the layout below is the same in both places --
 * the wording in force, and the comparison against a candidate -- and the whole
 * point of the shape is that a name lines up with its definition however many
 * definitions are stacked beside it.
 *
 * `step` is the position for a ladder rung and null for an off-ladder answer,
 * which is the distinction the two lists further down draw.
 */
function RungName({ rung, step }) {
  const name = String(rung);
  // The stored key read as a person would say it. The key itself stays
  // underneath rather than being replaced: it is what the response schema, the
  // database column and every stage reading hold, so somebody matching a
  // reading against a definition is looking for that exact string.
  const said = name.replace(/_/g, " ").replace(/^./, (first) => first.toUpperCase());
  return (
    <span
      className="shrink-0 sm:w-52 px-3.5 py-3 rounded-2xl border border-divider bg-subtle
        flex items-center gap-2.5"
    >
      {step != null && (
        <span
          className="shrink-0 w-6 h-6 grid place-items-center rounded-full
            bg-primary/10 text-primary text-[11px] font-semibold tabular-nums"
        >
          {step}
        </span>
      )}
      <span className="flex min-w-0 flex-col gap-0.5">
        <span className="text-xs font-semibold leading-tight text-foreground">{said}</span>
     
      </span>
    </span>
  );
}

/** The prose of one definition, in its own box beside the name. */
function Definition({ children, tone = "plain" }) {
  const skin = {
    plain: "border-divider bg-card text-foreground/85",
    was: "border-divider bg-card text-muted-foreground line-through decoration-destructive/50",
    now: "border-primary/40 bg-primary/5 text-foreground",
  }[tone];
  return (
    <span className={`px-3.5 py-2.5 rounded-2xl border text-xs leading-relaxed ${skin}`}>
      {children}
    </span>
  );
}

/** A trash bin, for the one button here that throws work away. */
function TrashIcon() {
  return (
    <svg
      viewBox="0 0 16 16"
      className="w-3.5 h-3.5"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M2.5 4.5h11" />
      <path d="M6.5 4.5V3a.5.5 0 0 1 .5-.5h2a.5.5 0 0 1 .5.5v1.5" />
      <path d="M4 4.5l.6 8a1 1 0 0 0 1 .9h4.8a1 1 0 0 0 1-.9l.6-8" />
      <path d="M6.75 7v4M9.25 7v4" />
    </svg>
  );
}

/** The step between two definitions of one rung: down, and labelled. */
function Changes() {
  return (
    <span className="flex items-center gap-1.5 pl-2 text-[10px] text-muted-foreground">
      <svg
        viewBox="0 0 16 16"
        className="w-3.5 h-3.5 shrink-0"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
        aria-hidden="true"
      >
        <path d="M8 2v9" strokeLinecap="round" />
        <path d="M4.5 8.5 8 12l3.5-3.5" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      changes
    </span>
  );
}

/**
 * One rung, and what it means. The name to the left, the definition to the
 * right, in the same alignment the comparison uses.
 *
 * The definitions used to be printed as the raw block the model is sent -- ten
 * lines of `rung_name: prose` in a monospace box. That is the storage format,
 * not a reading format: the names ran into their own definitions, the opening
 * guidance looked like a rung, and the only way to find one rung was to read
 * past the others.
 */
function RungCard({ rung, definition, step }) {
  return (
    <div className="flex flex-col sm:flex-row items-stretch gap-2.5 sm:gap-4">
      <RungName rung={rung} step={step} />
      <span className="flex-1 min-w-0 flex flex-col">
        <Definition>
          {definition || (
            <em className="text-muted-foreground">
              Not defined in the wording in force — the model is asked for this value and
              never told what it looks like.
            </em>
          )}
        </Definition>
      </span>
    </div>
  );
}

/**
 * One rung, and how its definition differs between two bodies.
 *
 * Unchanged reads as one box, so a rung nobody touched takes one line and looks
 * like the wording in force does. Changed stacks the two: what it said, the
 * labelled step down, what it will say. Never side by side -- these are
 * sentences, and two columns of prose halve the width of both for a comparison
 * that is read top to bottom anyway.
 */
function RungDiff({ rung, was, now }) {
  const changed = (was || "") !== (now || "");
  return (
    // `items-start` rather than `items-stretch`: on a changed rung the right
    // side is two boxes and a step, and a name box stretched down all three
    // leaves the name floating in the middle, level with nothing.
    <div
      className={`flex flex-col sm:flex-row gap-2 sm:gap-3 ${
        changed ? "sm:items-start" : "sm:items-stretch"
      }`}
    >
      <RungName rung={rung} step={null} />
      <span className="flex-1 min-w-0 flex flex-col gap-1">
        <Definition tone={changed ? "was" : "plain"}>{was || "(nothing)"}</Definition>
        {changed && (
          <>
            <Changes />
            <Definition tone="now">{now || "(nothing)"}</Definition>
          </>
        )}
      </span>
    </div>
  );
}

/** The whole comparison: the guidance line, then every rung in ladder order. */
function Diff({ was, now, stages }) {
  const before = parse(was, stages);
  const after = parse(now, stages);
  const changedCount = stages.filter(
    (rung) => (before.rungs[rung] || "") !== (after.rungs[rung] || ""),
  ).length;
  const preambleChanged = before.preamble !== after.preamble;

  return (
    <div className="flex flex-col gap-2">
      <span className="text-[11px] text-muted-foreground">
        {/* The no-rung-but-guidance case is a real one and read as "0 rungs
            changed, and the opening guidance" until it was given its own
            sentence: an instruction added to the opening lines touches no rung
            and is still a change to how every photograph is judged. */}
        {changedCount
          ? `${count(changedCount)} rung${changedCount === 1 ? "" : "s"} changed`
            + (preambleChanged ? ", and the opening guidance" : "")
          : preambleChanged
            ? "Only the opening guidance changed — no rung definition moved."
            : "Nothing changed."}
      </span>

      <div className="flex flex-col gap-2.5">
        {/* The opening guidance is not a rung, but it changes the same way and
            is read in the same alignment, so it is drawn as one. */}
        {preambleChanged && (
          <RungDiff rung="how to judge" was={before.preamble} now={after.preamble} />
        )}
        {stages.map((rung) => (
          <RungDiff
            key={rung}
            rung={rung}
            was={before.rungs[rung]}
            now={after.rungs[rung]}
          />
        ))}
      </div>
    </div>
  );
}

/**
 * The rungs of one body, drawn the way "what is in force" draws them.
 *
 * Shared by the live panel and the modal that opens on a published version, so
 * reading v3 looks exactly like reading what is live -- which is the comparison
 * a person is making when they open it.
 */
function RungList({ body, stages, ladder, offLadder }) {
  const parsed = useMemo(() => parse(body, stages), [body, stages]);
  return (
    <div className="flex flex-col gap-4">
      {parsed.preamble && (
        <RungCard rung="how to judge" definition={parsed.preamble} step={null} />
      )}
      <div className="flex flex-col gap-2">
        <span className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
          The ladder — earliest first · {count(ladder.length)} rungs
        </span>
        <div className="flex flex-col gap-3">
          {ladder.map((rung, index) => (
            <RungCard
              key={rung}
              rung={rung}
              definition={parsed.rungs[rung]}
              step={index + 1}
            />
          ))}
        </div>
      </div>
      {offLadder.length > 0 && (
        <div className="flex flex-col gap-2">
          <span className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
            Off the ladder — real answers, no position
          </span>
          {/* Held apart rather than listed as rungs 8 and 9. Work on a building
              that already stands is not a point on the sequence for building
              one, and "indeterminate" is the model saying it cannot tell --
              neither is comparable with the rungs above. */}
          <div className="flex flex-col gap-3">
            {offLadder.map((rung) => (
              <RungCard key={rung} rung={rung} definition={parsed.rungs[rung]} step={null} />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

/**
 * The stages themselves, editable: rename, move, delete, add.
 *
 * Every press here publishes a new version -- the stage list and the matching
 * definition lines change together, server-side, so the list and the wording
 * can never disagree and the version history can roll either back. That is also
 * why nothing is batched: one press, one version, one line in the history saying
 * what changed.
 *
 * **A name is never given to a second stage.** The server answers 409 with the
 * next free `_v1`, `_v2`, and this offers it rather than making anyone guess --
 * old findings still carry the taken name, and reusing it would point them at the
 * wrong stage.
 *
 * **Delete takes nothing away from history.** The stage leaves the list the model
 * is offered; its row, and every finding that cites it, stays. Deleted and retired
 * stages are listed at the bottom for that reason.
 */
function StageEditor({ baseUrl, data, onAnswer, onError }) {
  const rows = data?.stage_rows || [];
  const rungs = rows.filter((row) => row.kind === "ladder")
    .sort((a, b) => (a.position ?? 0) - (b.position ?? 0));
  const off = rows.filter((row) => row.kind === "off_ladder");
  const gone = rows.filter((row) => row.deleted);
  const [busy, setBusy] = useState("");
  const [renaming, setRenaming] = useState(null);
  // Each stage's own sentence, edited on its own row.
  const [defining, setDefining] = useState(null);
  const [deleting, setDeleting] = useState(null);
  const [conflict, setConflict] = useState(null);
  const [draft, setDraft] = useState({ name: "", definition: "", position: "", kind: "ladder" });

  async function run(key, call, retry) {
    setBusy(key);
    setConflict(null);
    onError("");
    try {
      onAnswer(await call());
      return true;
    } catch (exc) {
      if (exc.status === 409 && exc.body?.proposed) {
        setConflict({ message: exc.message, proposed: exc.body.proposed, retry });
      } else {
        onError(exc.message);
      }
      return false;
    } finally {
      setBusy("");
    }
  }

  async function define(row, definition) {
    if (await run(`define-${row.stage_id}`, () => defineStage(baseUrl, row.stage_id, definition))) {
      setDefining(null);
    }
  }

  async function rename(row, name) {
    const retry = (proposed) => rename(row, proposed);
    if (await run(`rename-${row.stage_id}`, () => renameStage(baseUrl, row.stage_id, name), retry)) {
      setRenaming(null);
    }
  }

  async function add(name) {
    const position = draft.kind === "ladder" && draft.position !== "" ? Number(draft.position) : null;
    const retry = (proposed) => add(proposed);
    const done = await run(
      "add",
      () => addStage(baseUrl, { name, definition: draft.definition, position, kind: draft.kind }),
      retry,
    );
    if (done) setDraft({ name: "", definition: "", position: "", kind: draft.kind });
  }

  // Both ends only. A stage can be moved anywhere afterwards with the arrows, and
  // a row per rung made the list as long as the ladder for a choice nobody made.
  const positions = [
    { value: "", label: "At the end" },
    { value: "0", label: "First" },
  ];

  // Render functions, not components: a component defined in here is a new type
  // on every render, which remounts the rename box and drops its focus per key.
  function actions(row, index, total, movable) {
    const key = row.stage_id;
    if (deleting === key) {
      return (
        <span className="flex items-center gap-1.5 whitespace-nowrap">
          <span className="text-[11px] text-muted-foreground">Delete?</span>
          <GhostButton
            size="sm"
            disabled={Boolean(busy)}
            onClick={async () => {
              if (await run(`delete-${key}`, () => deleteStage(baseUrl, key))) setDeleting(null);
            }}
          >
            Delete
          </GhostButton>
          <GhostButton size="sm" onClick={() => setDeleting(null)}>Keep</GhostButton>
        </span>
      );
    }
    return (
      <span className="flex items-center gap-1 whitespace-nowrap">
        {movable && (
          <>
            <GhostButton
              size="sm"
              title="Move up"
              disabled={Boolean(busy) || index === 0}
              onClick={() => run(`move-${key}`, () => moveStage(baseUrl, key, index - 1))}
            >
              ↑
            </GhostButton>
            <GhostButton
              size="sm"
              title="Move down"
              disabled={Boolean(busy) || index === total - 1}
              onClick={() => run(`move-${key}`, () => moveStage(baseUrl, key, index + 1))}
            >
              ↓
            </GhostButton>
          </>
        )}
        <GhostButton
          size="sm"
          disabled={Boolean(busy)}
          onClick={() => setRenaming({ id: key, value: row.name })}
        >
          Rename
        </GhostButton>
        <GhostButton
          size="sm"
          disabled={Boolean(busy) || row.role === "fallback"}
          title={
            row.role === "fallback"
              ? "What an unreadable floor falls back to. It can be renamed, not deleted."
              : undefined
          }
          onClick={() => setDeleting(key)}
        >
          Delete
        </GhostButton>
      </span>
    );
  }

  function renderRow(row, index, total, movable) {
    const editing = renaming?.id === row.stage_id;
    return (
      <div key={row.stage_id} className="flex flex-col sm:flex-row items-stretch gap-2.5 sm:gap-4">
        {editing ? (
          <span className="shrink-0 sm:w-52 flex flex-col gap-1.5">
            <input
              className={fieldClass}
              value={renaming.value}
              autoFocus
              onChange={(event) => setRenaming({ ...renaming, value: event.target.value })}
              onKeyDown={(event) => {
                if (event.key === "Enter") rename(row, renaming.value);
                if (event.key === "Escape") setRenaming(null);
              }}
            />
            <span className="flex gap-1.5">
              <GhostButton
                size="sm"
                disabled={Boolean(busy) || !renaming.value.trim()}
                onClick={() => rename(row, renaming.value)}
              >
                Save
              </GhostButton>
              <GhostButton size="sm" onClick={() => setRenaming(null)}>Cancel</GhostButton>
            </span>
          </span>
        ) : (
          <RungName rung={row.name} step={movable ? index + 1 : null} />
        )}
        <span className="flex-1 min-w-0 flex flex-col gap-1.5">
          {defining?.id === row.stage_id ? (
            <>
              <textarea
                className={areaClass}
                rows={2}
                autoFocus
                value={defining.value}
                onChange={(event) => setDefining({ ...defining, value: event.target.value })}
              />
              <span className="flex gap-1.5">
                <GhostButton
                  size="sm"
                  disabled={Boolean(busy) || !defining.value.trim()}
                  onClick={() => define(row, defining.value)}
                >
                  Save definition
                </GhostButton>
                <GhostButton size="sm" onClick={() => setDefining(null)}>Cancel</GhostButton>
              </span>
            </>
          ) : (
            // `flex` and full width, not a bare button: `Definition` is an inline
            // span, and inside an inline-block button a two-line definition breaks
            // into fragments that each draw their own border -- the box tears across
            // the lines. As a flex item it is blockified and the border wraps it all.
            <button
              type="button"
              className="flex w-full min-w-0 flex-col text-left cursor-text"
              title="Click to rewrite what this stage looks like"
              onClick={() => setDefining({ id: row.stage_id, value: row.definition || "" })}
            >
              <Definition>
                {row.definition || (
                  <em className="text-muted-foreground">
                    Nothing said about this stage yet — the model is asked for it and never
                    told what it looks like. Click to write it.
                  </em>
                )}
              </Definition>
            </button>
          )}
        </span>
        <span className="shrink-0 flex items-center">
          {actions(row, index, total, movable)}
        </span>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-4">
      {conflict && (
        <Notice tone="warn">
          <span className="flex flex-col gap-2">
            <span>{conflict.message}</span>
            <span>
              <GhostButton
                size="sm"
                disabled={Boolean(busy)}
                onClick={() => conflict.retry?.(conflict.proposed)}
              >
                Use {conflict.proposed}
              </GhostButton>
            </span>
          </span>
        </Notice>
      )}

      <div className="flex flex-col gap-2">
        <span className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
          The ladder — earliest first · {count(rungs.length)} rungs
        </span>
        <div className="flex flex-col gap-3">
          {rungs.map((row, index) => renderRow(row, index, rungs.length, true))}
        </div>
      </div>

      {off.length > 0 && (
        <div className="flex flex-col gap-2">
          <span className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
            Off the ladder — real answers, no position
          </span>
          <div className="flex flex-col gap-3">
            {off.map((row, index) => renderRow(row, index, off.length, false))}
          </div>
        </div>
      )}

      {/* Adding. The definition is required: a stage the model is offered and
          never told the meaning of is a stage its readings will not use. */}
      <div className="flex flex-col gap-3 p-4 rounded-2xl border border-divider bg-subtle">
        <span className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
          Add a stage
        </span>
        <div className="flex flex-col sm:flex-row gap-3">
          <Field label="Name" hint="Saved as lowercase with underscores.">
            <input
              className={fieldClass}
              value={draft.name}
              placeholder="brickwork"
              onChange={(event) => setDraft({ ...draft, name: event.target.value })}
            />
          </Field>
          <Field label="Kind">
            <Segmented
              options={[
                { value: "ladder", label: "On the ladder" },
                { value: "off_ladder", label: "Off the ladder" },
              ]}
              value={draft.kind}
              onChange={(kind) => setDraft({ ...draft, kind })}
            />
          </Field>
          {draft.kind === "ladder" && (
            <Field label="Position">
              <Select
                value={draft.position}
                onChange={(position) => setDraft({ ...draft, position })}
                options={positions}
              />
            </Field>
          )}
        </div>
        <Field label="What it looks like in a photograph">
          <textarea
            className={areaClass}
            rows={2}
            value={draft.definition}
            placeholder="brick or block walls rising between standing columns, with no plaster on them yet"
            onChange={(event) => setDraft({ ...draft, definition: event.target.value })}
          />
        </Field>
        <div className="flex items-center gap-2">
          <PrimaryButton
            onClick={() => add(draft.name)}
            busy={busy === "add"}
            disabled={Boolean(busy) || !draft.name.trim() || !draft.definition.trim()}
          >
            Add stage
          </PrimaryButton>
          <span className="text-[11px] text-muted-foreground">
            Publishes a new version. Photographs already read keep the stages they were read
            under.
          </span>
        </div>
      </div>

      {gone.length > 0 && (
        <details>
          <summary className="text-[11px] text-muted-foreground cursor-pointer">
            Deleted and retired stages — {count(gone.length)}, kept so older findings still
            resolve
          </summary>
          <div className="mt-2 flex flex-wrap gap-1.5">
            {gone.map((row) => (
              <Chip key={row.stage_id} label={`#${row.stage_id}`}>
                {row.name}
              </Chip>
            ))}
          </div>
        </details>
      )}
    </div>
  );
}

/**
 * One body, opened: read it, or compare it with what is live.
 *
 * The whole point of keeping a wording -- published or still a draft -- is being
 * able to read it before betting the next few thousand photographs on it, so
 * this shows the definitions themselves rather than a summary line. Shared by
 * both tables because the question is the same in both cases, and the answer to
 * "how does this differ from what is live" must not be drawn two ways.
 *
 * The body is already on the row from `GET /rules/stages`; nothing is fetched
 * when this opens.
 */
function BodyModal({
  title, aside, note, body, stages, ladder, offLadder, liveBody, sameNote, onClose,
}) {
  const [compare, setCompare] = useState(false);
  const same = (body || "") === (liveBody || "");

  return (
    <Modal open onClose={onClose} maxWidth="960px" title={title} aside={aside}>
      <div className="flex flex-col gap-4">
        {note}

        <div className="flex items-center gap-2 flex-wrap">
          <GhostButton size="sm" onClick={() => setCompare((on) => !on)} disabled={same}>
            {compare ? "Read the definitions" : "Compare with what is live"}
          </GhostButton>
          {same && <span className="text-[11px] text-muted-foreground">{sameNote}</span>}
        </div>

        {compare && !same ? (
          // Left is live, right is this body -- so the arrow reads "if you made
          // this live, it would change to", which is the decision on offer.
          <Diff was={liveBody} now={body} stages={stages} />
        ) : (
          <RungList body={body} stages={stages} ladder={ladder} offLadder={offLadder} />
        )}
      </div>
    </Modal>
  );
}

/** A published version, opened. */
function VersionModal({ row, liveBody, onClose, onActivate, ...rest }) {
  const isLive = Boolean(row.active);
  return (
    <BodyModal
      {...rest}
      body={row.body}
      liveBody={liveBody}
      onClose={onClose}
      title={
        <span className="flex items-center gap-2 flex-wrap min-w-0">
          <span className="font-mono text-sm font-semibold">v{row.version}</span>
          {/* Only the live one is badged. `Badge` has no word for "an ordinary
              row" and borrowing one that means something else on other screens
              is how a vocabulary stops meaning anything. */}
          {isLive ? (
            <Badge word="clear">live</Badge>
          ) : (
            <span className="text-[11px] text-muted-foreground">not live</span>
          )}
          {row.author && <Chip label="by">{row.author}</Chip>}
          {row.created_at && <Chip label="published">{shortDate(row.created_at)}</Chip>}
        </span>
      }
      aside={
        !isLive && (
          <GhostButton size="sm" onClick={() => onActivate(row.version)}>
            Make this live
          </GhostButton>
        )
      }
      note={
        row.summary ? (
          <p className="m-0 text-xs text-foreground/85">{row.summary}</p>
        ) : (
          <p className="m-0 text-[11px] text-muted-foreground">
            Published with no note on what changed.
          </p>
        )
      }
      sameNote={
        isLive
          ? "This is the wording every photograph is being read under."
          : "Word for word what is live, so there is nothing to compare."
      }
    />
  );
}

/**
 * A saved draft, opened.
 *
 * Three ways out, and the order is deliberate: keep working on it, put it live,
 * or throw it away. `problems` is shown here rather than only at the moment of
 * publishing, because a draft is allowed to be half-written and the person
 * reopening it a week later needs to know which half.
 */
function DraftModal({ row, liveBody, onClose, onEdit, onPublish, onDelete, ...rest }) {
  const ready = !(row.problems || []).length;
  return (
    <BodyModal
      {...rest}
      body={row.body}
      liveBody={liveBody}
      onClose={onClose}
      title={
        <span className="flex items-center gap-2 flex-wrap min-w-0">
          <span className="font-mono text-sm font-semibold">draft {row.draft_id}</span>
          {ready ? (
            <Badge word="clear">every rung defined</Badge>
          ) : (
            <Badge word="flagged">not publishable yet</Badge>
          )}
          {row.author && <Chip label="by">{row.author}</Chip>}
          {row.updated_at && <Chip label="saved">{shortDate(row.updated_at)}</Chip>}
        </span>
      }
      aside={
        <span className="flex items-center gap-2">
          <GhostButton size="sm" onClick={() => onEdit(row)}>
            Continue editing
          </GhostButton>
          <GhostButton size="sm" onClick={() => onPublish(row)} disabled={!ready}>
            Publish
          </GhostButton>
          <GhostButton size="sm" onClick={() => onDelete(row.draft_id)}>
            Delete
          </GhostButton>
        </span>
      }
      note={
        <div className="flex flex-col gap-2">
          {row.summary ? (
            <p className="m-0 text-xs text-foreground/85">{row.summary}</p>
          ) : (
            <p className="m-0 text-[11px] text-muted-foreground">
              Saved with no note on what it changes.
            </p>
          )}
          {(row.problems || []).length > 0 && (
            <Notice tone="bad">{row.problems.join(" ")}</Notice>
          )}
          {row.notes && (
            // What the person was TRYING to change, in their own words. Kept
            // because without it the body is all there is and the intent is gone.
            <div className="p-3 rounded-2xl border border-divider bg-subtle flex flex-col gap-1">
              <span className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
                What was asked for
              </span>
              <span className="text-xs text-foreground/85 whitespace-pre-line">
                {row.notes}
              </span>
            </div>
          )}
          <span className="text-[11px] text-muted-foreground">
            Nothing on the reading path looks at a draft. No photograph has been read under
            this wording{row.based_on ? `, and it was written against v${row.based_on}` : ""}.
          </span>
        </div>
      }
      sameNote="Word for word what is live, so there is nothing to compare."
    />
  );
}

/**
 * Two rule sets live on this screen: what each construction stage means, and
 * what decides a verdict. One tab each.
 */
export default function RulesPage(props) {
  const [tab, setTab] = useState("stages");
  return (
    <div className="flex flex-col gap-6">
      <Segmented
        options={[
          { value: "stages", label: "Stage rules" },
          { value: "verdict", label: "Verdict rules" },
        ]}
        value={tab}
        onChange={setTab}
        className="self-start"
      />
      {tab === "verdict"
        ? <VerdictRulesPanel baseUrl={props.baseUrl} live={props.live} />
        : <StageRulesPage {...props} />}
    </div>
  );
}

function StageRulesPage({ baseUrl, live, onChanged, revision }) {
  const [data, setData] = useState(null);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [said, setSaid] = useState("");
  // Legal and worth a second look: two live stages with near-identical names, a
  // role left with no live stage. Replaced by each stage edit's own answer.
  const [warnings, setWarnings] = useState([]);
  const [editingStages, setEditingStages] = useState(false);

  // What the person is asking for, and what came back.
  const [rules, setRules] = useState("");
  const [draft, setDraft] = useState(null);
  const [drafting, setDrafting] = useState(false);
  const [publishing, setPublishing] = useState(false);
  // The candidate, editable. A generation that dropped a rung is still a good
  // starting point for a hand edit, which is why the body is offered back as
  // text rather than only as a verdict.
  const [candidate, setCandidate] = useState("");
  const [summary, setSummary] = useState("");
  const [saving, setSaving] = useState(false);
  // The saved draft being worked on, or null for a candidate that has never been
  // saved. Saving again with this id overwrites that draft rather than leaving a
  // trail of near-identical rows: a draft is a workspace, the versions are the
  // history.
  const [draftId, setDraftId] = useState(null);
  // Which published version is open. The number, not the row: the list is
  // replaced wholesale by every publish and activation, and holding the row
  // would leave the overlay showing a stale `live` badge after a rollback.
  const [openVersion, setOpenVersion] = useState(null);
  const [openDraft, setOpenDraft] = useState(null);

  const load = useCallback(
    (signal) => {
      if (!live) return;
      setBusy(true);
      getStageRules(baseUrl, {}, signal)
        .then((body) => {
          setData(body);
          setError("");
          setLoaded(true);
        })
        .catch((exc) => {
          // `loaded` deliberately not set: a first load that failed has nothing
          // to show, and the card says so rather than drawing an empty editor.
          if (exc.name !== "AbortError") setError(exc.message);
        })
        .finally(() => {
          if (!signal?.aborted) setBusy(false);
        });
    },
    [baseUrl, live],
  );

  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [load, revision]);

  const stages = data?.stages || [];
  // The ladder and the off-ladder answers come split from the API rather than
  // being sliced here: which values carry a position is the server's fact, and a
  // frontend taking "the last two" would be wrong the moment one is added.
  const ladder = data?.ladder || stages;
  const offLadder = data?.off_ladder || [];
  const liveBody = data?.live_body || "";
  const versions = data?.versions || [];
  const drafts = data?.drafts || [];
  // Looked up rather than held, so an activation or a publish while the overlay
  // is open redraws it instead of leaving a stale `live` badge on screen.
  const opened = useMemo(
    () => versions.find((one) => one.version === openVersion) || null,
    [versions, openVersion],
  );
  const openedDraft = useMemo(
    () => drafts.find((one) => one.draft_id === openDraft) || null,
    [drafts, openDraft],
  );
  // Whether there is anything to save or publish. The editor is open whenever
  // there is, which is what lets a hand-written body exist without a model call.
  const editing = Boolean(candidate.trim());

  async function generate() {
    if (drafting || !rules.trim()) return;
    setDrafting(true);
    setError("");
    setSaid("");
    try {
      // `against` is whatever is on screen: iterating on a draft beats starting
      // again from what is published every time somebody refines a rule.
      const answer = await draftStageRules(baseUrl, rules, candidate || liveBody);
      setDraft(answer);
      setCandidate(answer.body || "");
    } catch (exc) {
      setError(exc.message);
    } finally {
      setDrafting(false);
    }
  }

  /** Empty the workspace. Called after a publish, and by `discardDraft`. */
  function clearEditor() {
    setDraft(null);
    setCandidate("");
    setRules("");
    setSummary("");
    setDraftId(null);
  }

  /**
   * Keep the candidate without putting it live. No model call, so no cost.
   *
   * An invalid body is saved on purpose -- half-written is the normal state of a
   * draft -- so this reports what came back rather than refusing.
   */
  async function saveDraft() {
    if (saving || !candidate.trim()) return;
    setSaving(true);
    setError("");
    try {
      const saved = await saveStageDraft(baseUrl, {
        body: candidate,
        author: "admin",
        summary: summary.trim(),
        notes: rules.trim(),
        // What it was written against, so a draft offered up two publishes later
        // can be seen to be stale.
        based_on: data?.active?.version ?? null,
        model: draft?.model || "",
        cost_usd: draft?.cost_usd ?? null,
        draft_id: draftId,
      });
      setDraftId(saved.draft_id);
      setSaid(
        (saved.problems || []).length
          ? `Saved as draft ${saved.draft_id}. It cannot be published yet: `
            + saved.problems.join(" ")
          : `Saved as draft ${saved.draft_id}. Nothing is live until you publish it.`,
      );
      load();
    } catch (exc) {
      setError(exc.message);
    } finally {
      setSaving(false);
    }
  }

  async function publish(body = candidate, note = summary, fromDraft = draftId) {
    if (publishing || !String(body || "").trim()) return;
    setPublishing(true);
    setError("");
    try {
      const answer = await publishStageRules(
        baseUrl, body, "admin", String(note || "").trim(), fromDraft ?? null,
      );
      setData(answer);
      setSaid(answer.message || "Published.");
      clearEditor();
    } catch (exc) {
      setError(exc.message);
    } finally {
      setPublishing(false);
    }
  }

  /** Load a saved draft back into the editor to keep working on it. */
  function edit(row) {
    setOpenDraft(null);
    setDraftId(row.draft_id);
    setCandidate(row.body || "");
    setRules(row.notes || "");
    setSummary(row.summary || "");
    // The generation metadata is the saved row's, not a fresh call's. Kept so
    // saving again does not claim a hand edit was written by the model.
    setDraft(row.model ? { model: row.model, cost_usd: row.cost_usd } : null);
    setSaid(`Draft ${row.draft_id} is in the editor below.`);
  }

  async function removeDraft(id) {
    setError("");
    try {
      const answer = await deleteStageDraft(baseUrl, id);
      setData(answer);
      setOpenDraft(null);
      if (draftId === id) setDraftId(null);
      setSaid(answer.message || `Draft ${id} deleted.`);
      return true;
    } catch (exc) {
      setError(exc.message);
      return false;
    }
  }

  /**
   * Throw the candidate away, and the saved draft with it.
   *
   * This used to be "Start again", which only emptied the editor -- a draft
   * already saved stayed in the list, so the button both did less than it looked
   * like and left a row nobody meant to keep. The workspace is only cleared once
   * the delete has actually gone through.
   */
  async function discardDraft() {
    if (draftId && !(await removeDraft(draftId))) return;
    clearEditor();
  }

  async function activate(version) {
    setError("");
    try {
      const answer = await activateStageRules(baseUrl, version);
      setData(answer);
      setSaid(answer.message || `v${version} is live.`);
    } catch (exc) {
      setError(exc.message);
    }
  }

  // Whether what is live differs from what ships in the code. Worth saying on
  // its own: it is the difference between "somebody changed this" and "this is
  // how it came".
  const overridden = useMemo(
    () => Boolean(data) && data.live_body !== data.default_body,
    [data],
  );

  // Nothing for a fast first load; the ladder's shape in shimmer for a slow one.
  const slowFirstLoad = useDelayed(!loaded && !error);
  if (!loaded) {
    // The switch is drawn even here. The watcher does not depend on the stage
    // rules loading, and a record database that is down is exactly when
    // somebody needs to be able to turn it off.
    return (
      <div className="flex flex-col gap-6">
        <WatchControls baseUrl={baseUrl} live={live} onChanged={onChanged} />
        {error ? (
          <PageState
            kind="database"
            title="The stage rules did not load"
            detail={error}
            action="Try again"
            onRetry={() => load()}
          />
        ) : slowFirstLoad ? (
          <ScreenSkeleton tiles={0} rows={10} columns={3} label="Loading the stage rules" />
        ) : null}
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-6">
      {/* The watcher lives here rather than on a screen of its own: it is two
          presses and five numbers, and everything it finds is on Pipeline. */}
      <WatchControls baseUrl={baseUrl} live={live} onChanged={onChanged} />

      {!live && <Notice tone="warn">Not connected — nothing to show.</Notice>}
      {!data?.saving && (
        <Notice tone="warn">
          {data?.message
            || "No record database is configured, so no version can be kept and every "
               + "photograph is read under the wording in the code."}
        </Notice>
      )}
      {error && <Notice tone="bad">{error}</Notice>}
      {said && <Notice tone="ok">{said}</Notice>}

      {warnings.map((warning) => (
        <Notice key={warning} tone="warn">{warning}</Notice>
      ))}

      {/* What is in force, said plainly before anything editable. */}
      <Section
        title="Published Rules"
        aside={
          <span className="flex items-center gap-2">
            {overridden ? (
              <Badge word="flagged">v{data.active?.version ?? "?"} published</Badge>
            ) : (
              <Badge word="clear">the wording in the code</Badge>
            )}
            {data?.saving && (
              <GhostButton
                size="sm"
                active={editingStages}
                onClick={() => setEditingStages((on) => !on)}
              >
                {editingStages ? "Done" : "Edit stages"}
              </GhostButton>
            )}
          </span>
        }
      >
        <div className="flex flex-col gap-4">
          {editingStages ? (
            <StageEditor
              baseUrl={baseUrl}
              data={data}
              onError={setError}
              onAnswer={(answer) => {
                setData(answer);
                setSaid(answer.message || "");
                setWarnings(answer.warnings || []);
              }}
            />
          ) : (
            // The opening guidance, which is not a rung and used to be printed
            // as though it were the first one.
            <RungList
              body={liveBody}
              stages={stages}
              ladder={ladder}
              offLadder={offLadder}
            />
          )}

          {overridden && data.active?.summary && (
            <span className="text-[11px] text-muted-foreground">{data.active.summary}</span>
          )}
        </div>
      </Section>

      {/* The loop. Three presses, and each one is explicit: generate spends a
          Gemini call, save spends nothing, publish is the only one a photograph
          ever sees. Nothing here happens on its own. */}
      <Section
        title="Change it"
        subtitle="Write what should change. Contradicting the current wording is how you
          change it — the note wins."
      >
        <div className="flex flex-col gap-3">
          <textarea
            className={areaClass}
            rows={5}
            value={rules}
            onChange={(event) => setRules(event.target.value)}
            placeholder={
              "A slab still standing on its props has not finished being cast.\n"
              + "Column stubs coming out of footings are still foundation, not slab_cast.\n"
              + "Boundary walls on their own do not mean work has started."
            }
          />
          <div className="flex items-center gap-2 flex-wrap">
            <PrimaryButton onClick={generate} busy={drafting} disabled={!rules.trim()}>
              {drafting ? "Generating…" : "Generate with Gemini"}
            </PrimaryButton>
            {/* The way in that costs nothing. Without it the only route to an
                editable body was a $0.005 generation, which is a strange toll
                to pay for the privilege of typing. */}
            <GhostButton
              size="sm"
              onClick={() => {
                setCandidate(liveBody);
                setDraft(null);
                setDraftId(null);
                setSaid("Editing what is live. Nothing has changed yet.");
              }}
              disabled={editing}
              title={editing ? "There is already a candidate in the editor" : undefined}
            >
              Edit the wording myself
            </GhostButton>
            {busy && <Spinner />}
          </div>

          {editing && (
            <div className="flex flex-col gap-3 pt-2 border-t border-divider">
              <div className="flex items-center gap-2 flex-wrap">
                {draftId ? (
                  <Chip label="draft">{draftId}</Chip>
                ) : (
                  <span className="text-[11px] text-muted-foreground">not saved yet</span>
                )}
                {draft?.publishable === true && <Badge word="clear">every rung defined</Badge>}
                {draft?.publishable === false && (
                  <Badge word="flagged">not publishable yet</Badge>
                )}
                {draft?.model && <Chip label="model">{draft.model}</Chip>}
                {draft?.seconds != null && <Chip label="took">{draft.seconds}s</Chip>}
                <GhostButton
                  size="sm"
                  onClick={discardDraft}
                  disabled={saving || publishing}
                  title={
                    draftId
                      ? `Delete draft ${draftId} and empty the editor`
                      : "Throw this candidate away"
                  }
                >
                  <span className="inline-flex items-center gap-1.5">
                    <TrashIcon />
                    {draftId ? "Delete draft" : "Discard"}
                  </span>
                </GhostButton>
              </div>

              {draft?.problems?.length > 0 && (
                <Notice tone="bad">{draft.problems.join(" ")}</Notice>
              )}

              <Diff was={liveBody} now={candidate} stages={stages} />

              <details>
                <summary className="text-[11px] text-muted-foreground cursor-pointer">
                  Edit the text by hand
                </summary>
                <textarea
                  className={`${areaClass} mt-2 font-mono text-[11px]`}
                  rows={14}
                  value={candidate}
                  onChange={(event) => setCandidate(event.target.value)}
                />
              </details>

              <div className="flex items-center gap-2 flex-wrap">
                <input
                  className="flex-1 min-w-48 h-9 px-3 rounded-full border border-border bg-card
                    text-xs outline-none focus-visible:border-ring focus-visible:ring-[3px]
                    focus-visible:ring-ring/40"
                  value={summary}
                  onChange={(event) => setSummary(event.target.value)}
                  placeholder="One line on what changed, for the history"
                />
                {/* Save is a GhostButton and publish is the primary one on
                    purpose: saving is the reversible half. */}
                <GhostButton
                  onClick={saveDraft}
                  disabled={saving || !candidate.trim() || !data?.saving}
                >
                  {saving ? "Saving…" : draftId ? "Save draft" : "Save as draft"}
                </GhostButton>
                <PrimaryButton
                  onClick={() => publish()}
                  busy={publishing}
                  disabled={!candidate.trim() || !data?.saving}
                >
                  {publishing ? "Publishing…" : "Publish"}
                </PrimaryButton>
              </div>
              <p className="m-0 text-[11px] text-muted-foreground">
                A draft is kept and read by nothing. Publishing is live on the next
                photograph; readings already stored were read under whatever was in force at
                the time, and each one records which version that was.
              </p>
            </div>
          )}
        </div>
      </Section>

      {/* Candidates kept and not live. A row opens. */}
      {drafts.length > 0 && (
        <Section
          title="Saved drafts"
          subtitle="Candidates kept without being published. Nothing on the reading path looks
            at these — no photograph has been read under any of them."
          aside={
            <span className="text-xs text-muted-foreground">{count(drafts.length)} saved</span>
          }
          bodyless
        >
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-xs">
              <thead>
                <tr className="text-left text-[10px] uppercase tracking-wide text-muted-foreground">
                  <th className="px-6 py-2 font-semibold">Draft</th>
                  <th className="px-3 py-2 font-semibold">Saved</th>
                  <th className="px-3 py-2 font-semibold">By</th>
                  <th className="px-3 py-2 font-semibold">What it changes</th>
                  <th className="px-3 py-2 font-semibold">Written against</th>
                  <th className="px-6 py-2 font-semibold text-right">State</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-divider border-t border-divider">
                {drafts.map((one) => {
                  const ready = !(one.problems || []).length;
                  return (
                    <tr
                      key={one.draft_id}
                      onClick={() => setOpenDraft(one.draft_id)}
                      className="cursor-pointer hover:bg-muted"
                    >
                      <td className="px-6 py-3 align-top whitespace-nowrap">
                        <span className="flex items-center gap-2">
                          <button
                            type="button"
                            onClick={(event) => {
                              event.stopPropagation();
                              setOpenDraft(one.draft_id);
                            }}
                            className="font-mono text-xs font-semibold text-foreground underline
                              decoration-transparent hover:decoration-inherit
                              focus-visible:outline-none focus-visible:ring-[3px]
                              focus-visible:ring-ring/40 rounded"
                          >
                            {one.draft_id}
                          </button>
                          {one.model ? (
                            <Chip label="by">{one.model}</Chip>
                          ) : (
                            <span className="text-[11px] text-muted-foreground">by hand</span>
                          )}
                        </span>
                      </td>
                      <td className="px-3 py-3 align-top whitespace-nowrap text-muted-foreground">
                        {one.updated_at ? shortDate(one.updated_at) : "—"}
                      </td>
                      <td className="px-3 py-3 align-top whitespace-nowrap">
                        {one.author || <span className="text-muted-foreground">—</span>}
                      </td>
                      <td className="px-3 py-3 align-top text-foreground/85">
                        {one.summary || <span className="text-muted-foreground">no note</span>}
                      </td>
                      <td className="px-3 py-3 align-top whitespace-nowrap text-muted-foreground">
                        {one.based_on ? `v${one.based_on}` : "the code"}
                      </td>
                      <td className="px-6 py-3 align-top text-right whitespace-nowrap">
                        {ready ? (
                          <Badge word="clear">ready</Badge>
                        ) : (
                          <Badge word="flagged">{count(one.problems.length)} problem(s)</Badge>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </Section>
      )}

      {/* Every wording ever published, oldest never discarded. A row opens. */}
      <Section
        title="Every version published"
        subtitle="One row per publish, kept for as long as the database holds. Open one to read
          its definitions or compare them with what is live."
        aside={
          <span className="text-xs text-muted-foreground">
            {versions.length ? `${count(versions.length)} published` : "none yet"}
          </span>
        }
        bodyless
      >
        {versions.length === 0 ? (
          <p className="m-0 px-6 py-4 text-[11px] text-muted-foreground">
            Nothing has been published, so every photograph is read under the definitions in
            the code. The first publish becomes v1 and stays on this list.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-xs">
              <thead>
                <tr className="text-left text-[10px] uppercase tracking-wide text-muted-foreground">
                  <th className="px-6 py-2 font-semibold">Version</th>
                  <th className="px-3 py-2 font-semibold">Published</th>
                  <th className="px-3 py-2 font-semibold">By</th>
                  <th className="px-3 py-2 font-semibold">What changed</th>
                  <th className="px-6 py-2 font-semibold text-right">Rollback</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-divider border-t border-divider">
                {versions.map((one) => (
                  <tr
                    key={one.version}
                    onClick={() => setOpenVersion(one.version)}
                    className={`cursor-pointer hover:bg-muted ${
                      one.active ? "bg-primary/5" : ""
                    }`}
                  >
                    <td className="px-6 py-3 align-top whitespace-nowrap">
                      <span className="flex items-center gap-2">
                        {/* The focusable thing in the row, so the overlay is
                            reachable by keyboard as well as by click. */}
                        <button
                          type="button"
                          onClick={(event) => {
                            event.stopPropagation();
                            setOpenVersion(one.version);
                          }}
                          className="font-mono text-xs font-semibold text-foreground underline
                            decoration-transparent hover:decoration-inherit
                            focus-visible:outline-none focus-visible:ring-[3px]
                            focus-visible:ring-ring/40 rounded"
                        >
                          v{one.version}
                        </button>
                        {one.active && <Badge word="clear">live</Badge>}
                      </span>
                    </td>
                    <td className="px-3 py-3 align-top whitespace-nowrap text-muted-foreground">
                      {one.created_at ? shortDate(one.created_at) : "—"}
                    </td>
                    <td className="px-3 py-3 align-top whitespace-nowrap">
                      {one.author || <span className="text-muted-foreground">—</span>}
                    </td>
                    <td className="px-3 py-3 align-top text-foreground/85">
                      {one.summary || <span className="text-muted-foreground">no note</span>}
                    </td>
                    <td className="px-6 py-3 align-top text-right whitespace-nowrap">
                      {one.active ? (
                        <span className="text-[11px] text-muted-foreground">in force</span>
                      ) : (
                        <GhostButton
                          size="sm"
                          onClick={(event) => {
                            event.stopPropagation();
                            activate(one.version);
                          }}
                        >
                          Make live
                        </GhostButton>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      {opened && (
        <VersionModal
          row={opened}
          stages={stages}
          ladder={ladder}
          offLadder={offLadder}
          liveBody={liveBody}
          onClose={() => setOpenVersion(null)}
          onActivate={(version) => {
            setOpenVersion(null);
            activate(version);
          }}
        />
      )}

      {openedDraft && (
        <DraftModal
          row={openedDraft}
          stages={stages}
          ladder={ladder}
          offLadder={offLadder}
          liveBody={liveBody}
          onClose={() => setOpenDraft(null)}
          onEdit={edit}
          onPublish={(row) => {
            setOpenDraft(null);
            publish(row.body, row.summary, row.draft_id);
          }}
          onDelete={removeDraft}
        />
      )}
    </div>
  );
}
