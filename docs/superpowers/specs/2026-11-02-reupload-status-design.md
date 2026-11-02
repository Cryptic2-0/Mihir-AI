# Reupload status and previous-upload details (short design)

Date: 2026-11-02. Limits decided by Soumya: 3 reuploads within 1 hour. Approach A (derive from existing records) chosen.

## Intent
After a photo is refused the field executive retakes it. The app needs the API to say
that this is a reupload, how many are left, how long is left, and what the previous
attempt looked like so the screen can be pre-filled.

## Constraints
- The Node retail-app upload routes (`history_version_v7_1`, `createFollowUp_v4`) are
  NOT changed and are not ours. A reupload is the app refiling the same visit (same
  `dh_id`, new photo link). We only read what that leaves behind.
- We cannot stop a refile. The API reports `allowed`; the app hides the retake button.
- No new tables, no new writes, no model calls.

## Goals / non-goals
- Goals: reupload block on every `/intake/mine` item; a previous-attempt call for the
  reupload screen; limits in settings.
- Non-goals: blocking the CRM filing; storing the app's other form fields (stock,
  competitor, etc.) - the app re-reads its own data for those.

## Approach (chosen: A, derive from existing records)
A visit's attempts are its distinct photo links across intake jobs (excluding jobs a
challenge released) and intake checks. `used` = attempts - 1 (the first photo is not a
reupload). The clock starts at the visit's FIRST refusal (earliest refused check's
`checked_at`), so a retake cannot extend the window. Rejected: a new attempts table
(a second write path we cannot keep in sync with a CRM refile we do not control) and
app-side counting (no server answer).

## Behaviour
`reupload` block on each `/intake/mine` item:
`is_reupload` (this photo is not the visit's first), `used`, `max`, `remaining`,
`deadline` (first refusal + window, null if never refused), `allowed`
(= state is `refused` AND `remaining` > 0 AND now < `deadline`).
`GET /api/v1/intake/visit/{dh_id}/previous`: the previous attempt as the app needs to
pre-fill: dealer id and name, visit date, location, latitude/longitude, remarks, the
previous photo link, refusal reasons, attempt number, and the same `reupload` block.
404 when the CRM has no visit; 200 with `previous: null` fields when there was no
earlier attempt.

## Calls made by me (not agreed in detail)
- Challenging neither uses an attempt nor stops the clock; `challenged` is unchanged.
- Settings `REUPLOAD_MAX_ATTEMPTS=3`, `REUPLOAD_WINDOW_MINUTES=60`.
- Two links that differ only by query string count as different photos (exact match,
  as `visit_check` already compares links).
- A refusal older than the window with attempts left reports `allowed: false`.

## Left to the builder
Query shape, response model names, tests, handover doc and Postman entries.
