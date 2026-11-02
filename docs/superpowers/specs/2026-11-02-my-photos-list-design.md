# My photos list for the Retail CRM app (short design)

Date: 2026-11-02. Approved in conversation by Soumya.

## Intent
The app's Photo checks screen should show a field executive every photo they
submitted, with its status, including photos still being checked. Today it calls
`GET /api/v1/intake?post_user=` which returns the full `IntakeCheck` per row and
only knows photos whose check has finished (`image_intake` is written at the end).

## Goals
- One slim item per visit for one `post_user`, newest first, last 7 days.
- Photos in process appear from the moment they are queued (no confirmation exists
  yet in `image_intake`; the intake job in `pipeline_jobs` carries `post_user`).
- A photo link served by our API.

## Non-goals / anti-goals
- No change to existing routes or their shapes (the shipped app keeps working).
- No new writes, no model calls, no cost.
- Do not leak model answers, queue internals, dealer details or challenge internals.

## Approach (chosen)
New `GET /api/v1/intake/mine?post_user=&since=&limit=`. Read the user's intake jobs
(waiting/running/failed) and their `image_intake` checks, merge per `dh_id`; an open
job wins over an older check. Status vocabulary is the one in
`app/core/visit_check.py`: `checking` (with `ahead`), `accepted`, `refused`, `failed`.
Rejected alternative: filter the existing list (cannot show in-process photos, and
stays heavy).

## Item fields
`dh_id`, `state`, `ahead` (checking only), `submitted_at`, `photo_url`,
`reasons[].message` (refused only), `intake_id` and `challenged` (so the app can
still offer a challenge).

## Calls made by me (not agreed in detail)
- `photo_url`: our `/api/v1/intake/{intake_id}/photo` when a check row with a kept
  photo exists; otherwise the CRM `source_url` from the job/row.
- Empty `post_user` returns 400.

## Left to the builder
Query shape, indexes on `pipeline_jobs.post_user` if needed, response model name,
tests, Postman collection entry.
