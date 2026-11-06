# Fraud employee report: a case file the business can read — design

Date: 2026-11-06 · Asked for by: Soumya Sarkar · Builds on `2026-10-29-fraud-employee-report-design.md`

## Intent and why

The report that opens from History > Fraud employees is meant to be handed to the
business and the CEO, who have never seen the console. Today each confirmed fraud
shows two photographs and a one-word head office note ("Fraud"). It does not say why
the pair is a fraud, the photos can be sideways, and the matched side has no date or
person. A reader cannot judge it without an engineer beside them.

This change makes each fraud a **self-explaining case** and lets the person printing the
report choose which details to include, with a **Details** popup at the top right.

## Reader

The business and the CEO. Plain words only: no scores, rule names, "cosine", or console
terms. A case must stand alone on paper.

## Goals

- Each confirmed fraud shows both photographs upright and the same size, a plain-words
  headline, what ties the two together, why it was flagged, the CRM's own verdict on the
  photo, and head office's ruling.
- A **Details** button (top right of the report) opens a small popup of grouped ticks.
  What is ticked is what the card shows on screen **and** what the PDF prints.
- A summary strip at the top (counts and period) so the CEO can take in the employee at
  a glance.
- Every detail is read from a real table, either our Postgres or the CRM MySQL, and is
  shown only when it is on file.

## Non-goals

- No change to how the fraud check works or how rulings are made.
- No CRM writes. No new PDF library (the PDF stays the browser's "Save as PDF").
- The Refusals-upheld section and the CSV export are not redesigned.
- No per-IHB report. No server-side handling of the ticks.

## Anti-goals (a failure even if it technically works)

- The report claims more than the data supports. Specifically: never say "the same
  photograph" unless the two files are byte-identical; never say a photo was "taken"
  N km apart (see Distance).
- A CRM outage or slow read breaks the report or the History list.
- Load on the CRM production MySQL beyond a handful of primary-key reads per report.
- Console jargon or model scores on the printed page.

## Constraints

- Work in this repo only; the CRM is read-only here (`SELECT`s by primary key).
- **Never look a visit up by photo link**: `dealerhistory.selfieimage_s3` is unindexed (a
  ~4 s scan of 3.3M rows). Reads go by `dh_id`, `emp_id`, `dealer_id`, `project_id`.
- Tests run against the test schema only; never the live one.
- Branch `dev`. Commit messages: one short conventional line, no AI attribution.
- Design follows the console (Tailwind tokens, `Modal`, `Section`, `Badge`, the Verdict
  screen's photo card with its upright turn).

## Approaches considered

1. **A detail route per employee; ticks in the browser. (Chosen by Soumya, 2026-11-06.)**
   The list stays light. Opening a report calls the new
   `GET /api/v1/history/fraud-employees/{emp_id}` (planned in the 2026-10-29 design,
   never built), which reads the CRM once for that employee and returns every detail with
   its source or empty. The popup filters in the browser.
2. Put everything on the existing list response. Smallest change, but every History load
   would read the CRM employee, IHB, project and review tables for every employee, and
   a CRM stall would slow the list.
3. Send the ticked details to the server. Least data, but each tick is a request and the
   PDF must remember the ticks.

## What the card shows

Always: headline; both photographs (upright, same size, click to enlarge); each photo's
filed date and IHB name; head office's ruling line is a tick (default on).

**Headline wording, from the facts** (this is why the wording matters): different IHB on
the two sides → "A photo of the same place was filed for two different IHBs"; same IHB →
"A photo of the same place was filed again for the same IHB"; only when the two files are
byte-identical → "The same photograph was filed twice". The matched side says
"same employee" when the employees match.

### Details popup: groups, sources, defaults

Each row shows its source (ours / CRM) and how many of this employee's frauds have it
(`have/of`, from the route's `coverage`). A row with nothing on file is greyed and
cannot be ticked. **Reset to default** and **Tick all** at the foot. The count of ticked
rows sits on the button. The popup does not print.

| Group | Detail | Source (table.column) | Default |
| --- | --- | --- | --- |
| The pair | How closely the photos match, % | `image_comparisons.similarity` | on |
| | Days apart | `image_comparisons.days_apart` | on |
| | Distance between the two IHBs | `image_comparisons.distance_m` | on |
| | File check: identical file / edited copy / new photograph of the same place | `image_urls.content_sha256` both sides; `image_prints.phash` distance (≤ 10 bits = edited copy) | off |
| Why flagged | The reason, in plain words | `image_comparisons` judge text (`summary`, `pair_reason`, `fraud_reasons`) | on |
| | What differs between the photos | `image_comparisons.scene_differences` | off |
| | What the photo shows | `image_scenes.summary` (filed photo) | off |
| Employee | Code, and whether still active | CRM `employee_tbl.emp_code`, `active` | on |
| | Manager, state, joining date | CRM `employee_tbl.immediate_sr` (name by `emp_id`), `emp_state_id`, `dateOfJoining` | off |
| | Photos checked, flagged, visits filed | `image_verdicts` (by `post_user`), `visit_points` | off |
| IHBs and sites | Area and pin code | CRM `dealer_master.area`, `pin_no` | on |
| | Steel required and lifted | CRM `recomend_project_tbl.steel_reqrd`, `actual_lifting` via `rec_project_account_tbl` | off |
| The visit | CRM's own photo review: status, who, when, remark | CRM `dealerhistory.selfie_status`, `approve_by` (name), `action_date`, `action_remarks` | on |
| | CRM visit id and time filed | CRM `dealerhistory.dh_id`, `entry_timestamp` | on |
| | What the employee typed | CRM `dealerhistory.remarks` (parsed by `parse_remarks`) | off |
| Head office | Ruling, who and when | `image_reviews.decision`, `reviewer`, `decided_at` | on |
| | Head office's note | `image_reviews.note` | off (greyed when only the default "Fraud") |
| | The employee's own objection | `image_intake_challenges.reason` | off (greyed when none) |
| Report | Summary strip | derived | on |

Ticks are remembered per browser (`localStorage`, wrapped in try/catch; the report works
without it).

**Time filed:** `dealerhistory.entry_timestamp` was rewritten on the stage CRM on
2026-10-13 for rows going back to 2023 (see `visit_db._floor`). Show a time only when
that timestamp's date equals the visit's own `date`; otherwise show the visit date alone.
The CRM visit id stays.

**CRM review wording:** `selfie_status` 2 → "Rejected in the CRM", 1 → "Approved in the
CRM", 0 → "Not yet reviewed in the CRM". Show 1 honestly even though head office ruled
fraud; do not hide a disagreement.

**Summary strip:** confirmed frauds; how many were for a different IHB than the match
came from; period of visits filed; dates head office ruled.

### Distance

`dealerhistory.latitude/longitude` are the account's stored point, not a GPS fix of the
photo. The label is "between the two IHBs", never "where the photo was taken". GPS fraud
is out of scope here (handled in the app).

## API

`GET /api/v1/history/fraud-employees/{emp_id}`, read-only, 502 on a record-database
failure like the other History routes. Returns the employee (CRM block), `summary`,
`frauds` (each with both photos' links and upright turns, the pair facts, reason texts,
the matched side's date/employee/IHB, the CRM visit block, the ruling) and `refusals`
(as today), plus `coverage` (`{key: {have, of}}`) and `sources` (`{crm: ok|unavailable}`).

- **Which rulings count, and who the employee is, do not change.** The route reuses the
  list's selection and tying (`app/core/fraud_employees.py`, `history._fraud_report`:
  upheld, a named reviewer, not on the exclusion list, not a decoy, filer by `dh_id`),
  then keeps one employee, so the list and the report can never disagree on a count.
- The upright turn comes from `image_scenes` by `left_image_id`/`right_image_id`, the way
  `compare._orientations` does it (`upright_turn`, else the guess from
  `image_orientation`). The pair lookup must therefore keep both image ids.
- CRM reads, each one batched by primary key: `dealerhistory` by `dh_id`;
  `employee_tbl` by `emp_id` (the employee, their manager, the CRM reviewers);
  `dealer_master` by `dealer_id`; `rec_project_account_tbl` then `recomend_project_tbl`
  by id. Names through the existing directory where it has them.
- A CRM failure returns the report without the CRM groups and `sources.crm =
  "unavailable"`; the popup greys them. It never fails the route.
- `GET /history/fraud-employees` (the list) is **unchanged**, `items` included: the CSV
  export writes one row per ruling from them (`lib/fraudCsv.js`). The list gains no CRM
  reads; the richer detail lives only on the new route. (An earlier draft of this design
  dropped `items` from the list; that would have broken the CSV, so it is not done.)
  The Postman collection gains the new route.

## Front end

`FraudEmployees.jsx`: opening a row fetches the detail route; the modal shows a loading
and an error state. The `Report` component renders the card from the ticks. **Details**
button sits in the modal header beside Download PDF. Photos use the Verdict screen's
`Shot` card (upright turn, enlarge). The print portal renders the same `Report` with the
same ticks; the popup and the buttons are not in print. Cards do not split across pages.

## Evidence this is on file (read-only checks, 2026-11-06, employee 3453, 35 confirmed frauds)

Our Postgres: all 35 have the comparison row, similarity, distance, days apart, right
visit date/employee/IHB, the model's reason texts, rules fired, filed-photo scene reading
and perceptual prints; `scene_differences` 27/35. Files identical: **0/35** (hashes stored
on all 35). Perceptual-hash distance ≥ 15 bits on 32, 11–14 on 2, ≤ 10 on 1, so these are
mostly **new photographs of the same place**, not copies. Similarity 0.84–0.98, median
0.93. All 35 matches are the employee's own earlier photos; 24 were for a different IHB,
11 for the same. 92 photos checked, 71 flagged, 233 visits in the index.

CRM (column lists and counts on those 35 visits and their 11 IHBs): `selfie_status`
= 2 (Rejected) on 35/35, each with `approve_by`, `action_date` and `action_remarks`;
`entry_timestamp`, `remarks`, `rating` filled 35/35; `visit_call` = Visit 35/35;
`purpose_of_visit` and `visit_with` blank. Employee: active, state, manager and joining
date set; branch blank. IHBs: area and pin 11/11, city 0/11; SO/ASM/RSO tags 0/11; each
has a linked project with `steel_reqrd` filled 11/11 and `actual_lifting` 0 on all.
No challenge reasons and no head office note beyond the default on these 35.

## Left to the builder

Exact layout and spacing (follow the console); how the plain-words reason is chosen
among `summary` / `pair_reason` / `fraud_reasons` (read a sample, pick the clearest, never
print a rule name); which table names a state from `emp_state_id` (omit the state if none
is found); the matched side's CRM visit id, if the matched photo's visit is reachable by
`dh_id` without a link scan (otherwise leave it out); caching of the CRM reads; the exact
JSON field names; tests (test schema; vitest render test next to the existing
`FraudEmployees.test.jsx`).

## My calls (not Soumya's decisions)

- **Shape A (a case file per fraud) is my reading of "this is approved"** after Soumya was
  shown the card and popup. Shape B (a one-page table first) is not built; it can be added
  later from the same route.
- The defaults in the table above, and ticks remembered per browser.
- The list route is left as it is (corrected 2026-11-06: it must keep `items` for the CSV).
- The "same place" wording rule above, from the 0/35 identical-file finding.

## Open for Soumya, outside this change

- Everything above was read from the **stage** CRM and stage Postgres, the ones the console
  uses. A report for the CEO is only as true as that data; the CRM review (`selfie_status`
  2 on 35/35) and the dates should be spot-checked against the production CRM first.
- All 35 upheld rulings were made by one reviewer (`soumya`) on 29–30 Oct, and none has a
  note beyond the default. The existing exclusion list does not exclude that name. Before
  the CEO sees a report, head office should confirm those rulings or the reviewer should
  be added to `FRAUD_REPORT_EXCLUDED_REVIEWERS`.
