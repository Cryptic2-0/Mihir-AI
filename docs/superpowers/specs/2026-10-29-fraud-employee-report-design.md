# Fraud employee report — design

Date: 2026-10-29 · Asked for by: Soumya Sarkar

## Intent

Head office needs to see which field employees have been caught filing fraudulent
visit photos, and to hand each one's record to whoever acts on it. The History page
(console `image-analysis/history`) gets a **Fraud employees** report: a list of
employees, each opening a printable per-employee report.

The record is **head office's word only**. The model's flag never puts anyone on
this report; a person ruling on the photograph does.

## What counts

Rulings live in `image_reviews` (`app/core/review_record.py`), one row per
(photograph, filing). `decision` is NULL while waiting, 1 when head office let it
through, 0 when head office upheld the refusal/flag. `reason` is a "; "-joined list
of grounds: `fraud` (the fraud check flagged it) and/or `challenge` (refused at
intake, the employee objected).

| Ruling | Ground contains | Goes in |
|---|---|---|
| decision = 0 | `fraud` | **Confirmed frauds** |
| decision = 0 | `challenge` only | **Refusals upheld** (how often they had to re-upload — not fraud) |
| decision = 1 | anything | Nowhere. After the fix below, a challenge only reaches head office once the fraud check has run, so letting it through is a ruling on both flags. |
| decision NULL | — | Nowhere (not ruled yet). |

A row with both grounds and decision 0 counts once, as a fraud.

Two kinds of decision-0 row are **not** head office's word and are left out
(builder's calls, 2026-10-29):

- **Decoys.** The Decoy screen files real CRM visits under a real IHB and a real
  employee, built to be caught. Recognised by the photograph link pointing at this
  service's own decoy photo routes (`/api/v1/decoy/crm/{id}/photo`,
  `/api/v1/decoy/uploads/...`), which survives Remove.
- **Withdrawn objections.** `_close_challenge_review` (intake.py) closes a challenge
  the employee withdrew with decision 0, a blank reviewer and
  `REVIEW_WITHDRAWN_NOTE`, which says it is not a decision about the photograph.
  Rows with a blank reviewer are excluded.

**Which rulings count (builder's call, Soumya did not name a start date).** Every
upheld ruling counts except those by reviewers on a configurable exclusion list,
`FRAUD_REPORT_EXCLUDED_REVIEWERS`, default `smoke-test`. On stage on 2026-10-29 that
leaves the two rulings by `soumya` of 28 Oct. A start date can be added later as a
second setting if test rulings turn up under other names.

## The fix that comes with it: a challenge reaches head office only after the fraud check

Soumya's rule: a challenged photograph first goes through visit verification (the
fraud check), and reaches head office once, carrying both flags — that it was
challenged, and what the fraud check found.

Today the challenge's review row is opened the moment the employee objects
(`intake.py` `_open_challenge_review`, ~line 911), before the fraud check runs. The
check later widens the same row with its `fraud` ground (`step_verdict.py`
~165–180). If somebody rules in between, `step_verdict.py` ~144–156 lets the
ruling stand and a fraud flag is never seen by head office. That must not happen.

**The change (builder's call on the mechanism):** the row is still written at the
objection — the objection stays on record and a withdrawal still finds it — but it
is marked as **waiting for the fraud check** and:

- is left out of the head office queue (the Verdict screen's "Awaiting approval",
  the counts, the worklist) while it waits;
- cannot be ruled on: `decide()` refuses it (409, "the fraud check has not run on
  this photo yet");
- is released to the queue by the verdict step when it opens/widens the row — with
  `fraud` added when the check flagged it, `challenge` alone when it came back clean;
- is also released if the photo's verdict job fails for good, with a note that the
  fraud check could not run, so an objection is never stranded.

Rows already on the queue today are left as they are. The approve-first branch in
`step_verdict.py` stays as a guard but can no longer be reached by a challenge.

## Who the employee is

The person who filed the visit: `post_user` of the CRM visit, read from
`dealerhistory` by `dh_id` (every stored ruling has one — 3 of 3 on stage on
2026-10-29). One batched primary-key read per request (`WHERE dh_id IN (...)`),
never a lookup by link (that column is unindexed). Fallbacks, in order, when the
visit row is gone: `image_intake.post_user` by `intake_id`, then the upload side's
`post_user` on the comparison. A ruling with no employee found is left off the list
and counted in a one-line note ("2 rulings could not be tied to an employee").
Names come from the existing name resolver (`UserName`).

## The list (History page)

- A **Fraud employees** view on History, beside the existing person/IHB search.
- One row per employee with at least one counted ruling: employee (name, id),
  confirmed frauds, refusals upheld, date of the last ruling. Sorted by confirmed
  frauds, then refusals upheld, then last ruling, all descending.
- **Hide refusal-only** button: takes out employees with zero confirmed frauds.
  Shown by default (off), state kept in the URL like the other report filters.
- **Export CSV**: downloads the list exactly as shown (respecting Hide refusal-only),
  columns: employee id, employee name, confirmed frauds, refusals upheld, last
  ruling date. Built in the browser; no new dependency.
- Data floor: rulings on visits from 1 April 2026 onward (the service's floor).

## The report (popup)

Opens on clicking a row, in the console's existing `Modal`.

1. Header: employee name and id, the period covered, "printed <date> by <signed-in
   user>", and **Download PDF**.
2. **Confirmed frauds (N)** — one card per fraud: both photographs (the employee's
   upload and the photo it matched, when there is a pair), the IHB behind each,
   visit dates, what was found (the flag label and its detail sentence), and head
   office's note with reviewer and date. A fraud with no pair shows the upload alone.
3. **Refusals upheld (N)** — a table: visit date, IHB, why intake refused it (the
   intake check's worded reasons), head office's note.

**Download PDF** calls `window.print()` with a print stylesheet that shows only the
report (no console chrome, no overlay backdrop, cards not split across pages). The
person picks "Save as PDF" in the browser's dialog. Photos print as shown, the same
way up.

## API

Two read-only routes under the History router (`app/api/v1/endpoints/history.py`):

- `GET /api/v1/history/fraud-employees` → `{employees: [{emp_id, frauds,
  refusals_upheld, last_ruling_at}], untied: int}`.
- `GET /api/v1/history/fraud-employees/{emp_id}` → `{emp_id, frauds: [...],
  refusals: [...]}`, each item carrying the photograph link(s), IHB id(s), visit
  date(s), flag label/detail or intake reasons, note, reviewer, decided_at.

Both read the record DB and the CRM; neither writes. 502 on a database failure, as
the other History routes do. Tests run against the test schema only.

## Approaches considered

- **A. Print to PDF from the browser (chosen).** No new library; the PDF is the
  popup's own layout. Costs one click in the print dialog.
- B. jsPDF + html2canvas in the browser: one-click file, ~300 KB more JS, PDF text is
  a picture (not selectable, blurs on zoom).
- C. Server-side PDF (ReportLab/WeasyPrint): clean text, but a new API dependency,
  the server fetches every photo from S3, and the layout is written twice.

Soumya picked A for the PDF; the CSV export is built in the browser either way.

## Non-goals

- No change to how rulings are made or to the fraud check, beyond the challenge-timing fix above.
- No writes to the CRM; no notification to the employee or their manager.
- No per-IHB fraud report (employees only).

## Calls left to the builder

Exact layout and spacing (follow the console's design language: slate, rounded-2xl
bordered cards); the CSV file name (`fraud-employees-<date>.csv` suggested); page
size of the list (a few hundred rows at most today — unpaged is fine).
