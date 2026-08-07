# Visit Verification — design system

The reviewer-facing surface over the fraud-detection API. A field visit selfie
arrives with a user, a dealer and a GPS fix; someone has to decide whether it
is a real visit. Two screens do that work:

| Screen | Endpoint | What the reviewer does |
| --- | --- | --- |
| **Ingest** | `POST /api/v1/main/ingest` | Put images into the corpus and read back `urls.csv` |
| **Match** | `POST /api/v1/main/match`, `POST /api/v1/fraud/check` | Ask what the corpus already holds that looks like this |

This directory is the whole system. Nothing in it imports from
[frontend/](../frontend/), which is being replaced.

```
design/
  tokens.css              Semantic tokens. Both themes. The only file with a colour in it.
  system.css              Component layer. Depends on tokens.css and nothing else.
  tailwind.preset.js      Same tokens as Tailwind scale names, for the React port.
  react/primitives.jsx    The three components that carry a rule, in React.
  preview/index.html      Start here.
  preview/*.html          Component and page previews, one @dsCard each.
```

## Look at it

```bash
python -m http.server 8080 --directory design
# then open http://localhost:8080/preview/
```

Every preview has a **Switch theme** button in its top strip.

## Two themes, one vocabulary

The theme choice has not been made. Both are real and complete; pick one by
setting a single attribute on `<html>`.

| | `data-theme="neutral"` | `data-theme="forensic"` |
| --- | --- | --- |
| Modes | light + dark, follows `prefers-color-scheme` | dark only |
| Accent | blue | signal teal |
| Ground | near-white / near-black | deeper, colder |
| Reads as | ordinary internal product | evidence review |

Forensic is dark-only on purpose: its whole argument is that chrome recedes so
verdict colour is the only thing on screen with any saturation. A light
forensic theme would be a neutral theme with a different accent, which is what
neutral already is.

Switching later costs one attribute. Reskinning to Shyam Steel brand colours
later costs one file — `tokens.css` — because no component references a hex.

## The three rules

These are the parts a new contributor gets wrong.

**1. Verdict colour is never decorative.** `--clean` / `--alert` /
`--duplicate` render `FraudCheckResponse.verdict` and nothing else. If a
surface is red, something is a duplicate. Not an error toast, not a required
field, not a delete button. The `VerdictBadge` union type enforces it in
React; in CSS it is a review rule.

Ingest row status is the one sanctioned reuse: `error` → duplicate colour,
`partial` → alert, `success` → clean. It maps onto the same three-way severity,
so it borrows the badge rather than inventing a fourth colour language.

**2. A score is never shown without the threshold it is judged against.** 0.86
is meaningless. 0.86 against a 0.82 bar is a finding. `ScoreMeter` draws the
threshold as a tick on the bar; omit it only when the number is being reported
rather than judged (`agreement` has no bar).

**3. High similarity is the bad result.** Everywhere else in software a high
match score is good news. Here 0.99 against another user's selfie *is* the
fraud. So the severity ramp runs cold → hot as the score rises:

| Token | Meaning |
| --- | --- |
| `--sev-0` | far below any threshold |
| `--sev-1` | approaching |
| `--sev-2` | over `FRAUD_HIGH_THRESHOLD` |
| `--sev-3` | over `FRAUD_DUPLICATE_THRESHOLD` |

The same number means confidence on the Match screen, not risk. One component,
two tones: `<ScoreMeter tone="severity" | tone="confidence" />`. Confidence uses
`--accent` flat, no ramp.

## Decisions worth knowing

**The table is the product.** Both screens are CSV surfaces — `URL_COLUMNS`
(15), `SCENE_COLUMNS` (~30), `MATCH_COLUMNS` (25). So the table is built for a
spreadsheet, not a list: sticky header, sticky first column, horizontal scroll
owned by the wrapper, 32px rows so about twenty fit above the fold. Columns are
declared by *role* (`num` / `id` / `text` / `bool`), so adding a field to
`app/core/image_fields.py` needs one line in a column spec and no styling
decision.

**Null renders as an em dash, never as a blank cell.** In a CSV of model
answers, "the probe returned no value for this field" and "the column scrolled
off" are different facts and the reviewer has to tell them apart. This matters
directly: the comparison *skips* a field the stored record has no value for
rather than counting it against the match, so a visible null explains a score
that would otherwise look wrong.

**All four fraud stages are always drawn.** They always run, so a collapsed
list would make "checked and clean" indistinguishable from "not checked". A
stage that did not fire is dimmed and still states what it looked at. A fired
stage is marked on its leading edge — four tinted rows read as a heat map,
four rows with a coloured edge read as a list of findings.

**The evidence pair is symmetric.** Same size, same ground, `object-fit:
contain`, no crop, on both sides. The reviewer is deciding whether two
photographs are the same photograph; any asymmetry in the presentation is a
thumb on the scale.

**Cost is a control, not a footnote.** Bulk ingest is the one action here that
spends real money ($0.002828/image measured, vision output ~67% of it). The
estimate sits on the button and the dropzone, before the run — and the progress
bar reports count, failures and running spend, the three things that would make
someone stop it.

**Mono for anything a machine produced.** Ids, hashes, scores, coordinates,
timestamps, URLs, column names — always `--font-mono` with `tabular-nums`. In a
reviewer's table the eye scans a column of digits; figures that do not line up
are a defect, not a preference. It also makes a transposed digit visible in an
input *before* the request goes out.

## Porting to React

Stack: React + Vite + Tailwind + shadcn/ui.

```js
// frontend/tailwind.config.js
import preset from "../design/tailwind.preset.js";
export default {
  presets: [preset],
  content: ["./index.html", "./src/**/*.{js,jsx,ts,tsx}"],
};
```

```js
// frontend/src/main.jsx — before Tailwind's own layers
import "../../design/tokens.css";
```

Then `bg-surface`, `text-fg-muted`, `border-border-strong`, `text-duplicate`,
`bg-sev-2` all resolve to the variables and retheme themselves when
`data-theme` flips.

Most of the system is stock shadcn/ui restyled through the preset —
Button, Input, Tabs, Checkbox, Table, Progress, Card need no bespoke code.
Three components do, and they are written out in
[react/primitives.jsx](react/primitives.jsx):

- `VerdictBadge` — the union type is the guard for rule 1
- `ScoreMeter` — carries rules 2 and 3, and the null-is-not-zero case
- `CsvTable` — column specs for `URL_COLUMNS` and `MATCH_COLUMNS`

`system.css` is the same components in plain CSS. It exists so the previews
run with no build step and so the system is readable without knowing Tailwind.
Porting to React does not require it; keeping both in step does require
touching two files, so once the React app is real, `system.css` becomes
preview-only.

## Claude Design

Every file in `preview/` opens with a `<!-- @dsCard group="…" -->` marker, so
the bundle uploads to a claude.ai design-system project as-is and the pane
builds its card index from those markers. Groups used: `Overview`,
`Foundations`, `Components`, `Pages`.

## Not built yet

Scoped out of this pass, listed so the gaps are deliberate rather than
forgotten:

- **Review actions.** The stages report; they do not gate the write, and there
  is currently no accept/reject verdict a human can record. If reviewers are
  meant to adjudicate rather than just read, that is a new API field and a new
  component.
- **Scenes browser** (`/api/v1/scenes`) and **stats** (`/api/v1/images/stats`)
  have no screen. Both are `CsvTable` plus stat tiles — no new vocabulary.
- **Map view.** Stage 3 is inherently spatial and the data has coordinates. A
  map would need a tile source, which is a dependency decision, not a design
  one.
- **Bulk queue.** These screens check one image at a time against a corpus.
  Triaging a day's 60k visits is a different screen with a different density
  argument.
