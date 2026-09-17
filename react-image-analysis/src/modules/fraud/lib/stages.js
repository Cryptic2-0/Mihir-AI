/**
 * What the screens know about the construction stages in force.
 *
 * Stages are rows on the server now -- added, renamed and deleted without a
 * deploy -- so no screen may test for a literal name. "Is this the finished rung",
 * "is this an answer with no position", "what is this old name called now" are
 * asked here instead, off the ladder `GET /progress/stages` last returned.
 *
 * The starting values are the ladder that ships, so a screen drawn before the
 * fetch lands looks exactly as it always has.
 */
import { humanize } from "./format.js";

let known = {
  terminal: "complete",
  start: "not_started",
  offLadder: new Set(["renovation", "indeterminate"]),
  renamed: {},
};

/** Take in a `GET /progress/stages` answer. Every screen that fetches it calls this. */
export function rememberLadder(body) {
  if (!body) return;
  const rows = body.stages || [];
  known = {
    terminal: rows.find((row) => row.role === "terminal")?.stage ?? null,
    start: rows.find((row) => row.role === "start")?.stage ?? null,
    offLadder: new Set(body.off_ladder || []),
    renamed: body.renamed || {},
  };
}

/** The current name for a stage a finding stored under an older one. */
export function liveStage(stage) {
  return stage ? known.renamed[stage] || stage : stage;
}

export function isTerminalStage(stage) {
  return Boolean(stage) && liveStage(stage) === known.terminal;
}

export function isStartStage(stage) {
  return Boolean(stage) && liveStage(stage) === known.start;
}

export function isOffLadderStage(stage) {
  return Boolean(stage) && known.offLadder.has(liveStage(stage));
}

export function stageWord(stage) {
  if (!stage) return "No stage";
  return humanize(liveStage(stage));
}

/**
 * The weight a rung is drawn at, using tones `BADGE_TONES` actually defines.
 *
 * `flagged` is deliberately not for a rung: `ui.jsx` reserves that solid fill for
 * "the single fact the whole section exists to surface", and a site partway up
 * its ladder is the ordinary case.
 */
export function stageTone(stage) {
  if (!stage) return "none";
  if (isTerminalStage(stage)) return "clear";
  if (isOffLadderStage(stage)) return "none";
  return "near";
}
