# Visit Verification — design system

The reviewer-facing surface over the fraud-detection API. A field visit selfie
arrives with a user, a dealer and a GPS fix; someone has to decide whether it is
a real visit. Four screens do that work:

| Screen | Endpoints | What the reviewer does |
| --- | --- | --- |
| **Ingest** | `GET /main/db/links`, `POST /main/db/ingest`, `POST /main/ingest`, `GET /main/urls` | Put images into the corpus, under a cost ceiling, and read back the URL log |
| **Match** | `POST /main/match` | Ask what the corpus already holds that looks like this |
| **History** | `GET /main/matches` | Read back every check that has run |
| **Corpus** | `GET /main/corpus` | See what the index holds and where the money went |

This directory is the system as a standalone, framework-free reference.

> **The shipped frontend no longer runs these tokens.** As of 2026-08-14,
> [frontend/](../frontend/) is Tailwind v4 over the CRM console's shadcn scale —
> one neutral grey, `primary` and `destructive`, and the console's six palettes
> switchable from the header. What is below still documents the reasoning (the
> four rules hold, and are what the React port was built against), but the
> `--vv-*` names, the five themes and the `data-theme` attribute live in this
> directory only. Porting `tokens.css` and `system.css` to the same scale has not
> been done.

```
design/
  tokens.css              Semantic tokens. Five themes. The only file with a colour in it.
  system.css              Component layer. Depends on tokens.css and nothing else.
  tailwind.preset.js      Same tokens as Tailwind scale names, for a Tailwind port.
  react/primitives.jsx    The four components that carry a rule, in React.
  preview/index.html      Start here.
  preview/*.html          Component and screen previews, one @dsCard each.
```

## Look at it

```bash
python -m http.server 8080 --directory design
# then open http://localhost:8080/preview/
```

Every preview has a **Switch theme** button in its top strip, and the five dots
in the header are live.

## Five themes, one vocabulary

The theme choice has not been made. All five are real and complete; picking one
is a single attribute on `<html>`.

| | Ground | Accent | Reads as |
| --- | --- | --- | --- |
| `data-theme="mill"` | steel grey | blue-steel | ordinary internal product. The default. |
| `data-theme="foundry"` | kraft paper | rust | industrial, warm, on-brand for steel |
| `data-theme="ledger"` | audit paper | ink navy | an accounting system; evidence you file |
| `data-theme="survey"` | field green | surveyor teal | fieldwork, site records |
| `data-theme="signal"` | telemetry white | indigo | monitoring, a system that watches |

All five are light. This product is read in an office next to a spreadsheet, and
a dark reviewer tool that lives beside a white MySQL client is a tool people
switch away from. Shipping one theme is deleting four blocks from `tokens.css`
and four objects from `frontend/src/theme.js`; reskinning to Shyam Steel brand
colours later is an edit to those same two files, because nothing else names a
colour.

## The four rules

These are the parts a new contributor gets wrong.

**1. A null is an em dash, never a blank cell.** A field the stored record has no
value for was *skipped*, not disagreed with, and an empty cell reads as the
second. `construction_stage` is null on a photograph of a shopfront because
there is no construction in it — that is the questionnaire working, not data
missing. See `.vv-null` and `formatValue()`; it is the rule most likely to be
lost the next time someone writes a table.

**2. Similarity is reported, not judged.** The screen shows the score and, next
to it, whether it cleared the threshold — in those words. It never collapses the
two into a verdict like "duplicate". A score is also never shown without the bar
it was read against: 0.94 is a number, 0.94 against a 0.90 bar is a finding, and
which of those it is remains the reviewer's call. See `ScoreReadout`.

**3. A difference is marked, not coloured in.** A cell whose value differs from
the query's gets an inset accent rule (`.vv-diff`). Not red: red already means
`error` on an ingest row, and a red cell that only meant "different from the
query" would say the wrong thing on the screen where it matters most.

**4. Status colour is never decorative.** Green, amber and red mean `success`,
`partial` and `error` — an image indexed, an image indexed whose scene was not,
and nothing written at all — and above or below the threshold on a match.
Nothing else may use them. They are the only colours defined *outside* the theme
blocks in `tokens.css`, because their whole job is to mean the same thing on all
five grounds.

## And one habit

**Every option costs money, so every option says so.** This product spends about
$0.0028 an image, two thirds of it on vision output. Each `.vv-toggle` carries a
note under its label saying what ticking it costs or changes, and the cost
estimate is always the line directly above the button that would spend it.

That estimate is not the screen's own arithmetic: it comes from
`GET /main/db/links`, which prices a window using `app/core/budget.py` — the same
module the `max-cost` ceiling then enforces during the run. So the number shown
before the button and the number spent after it cannot drift apart.

The one control that is *not* just a checkbox is **Reset the index first**. It
empties both Pinecone namespaces and cannot be undone, so the app asks for the
word `DELETE` to be typed and the API refuses the request without a matching
`reset_confirm`. A checkbox ticked three fields ago is not consent.
