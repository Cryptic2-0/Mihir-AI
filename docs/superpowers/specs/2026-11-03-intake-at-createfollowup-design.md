# Intake at `createFollowUp`: design

Status: for approval. Nothing is built.

## Intent

The field officer should get the photo-check verdict in the same step that saves the visit photo. Today the photo is saved by `createFollowUp_v4`, then intake starts later: through the feeder (off until someone presses Start, polls every 5 s, then waits its turn in the queue), or through `POST /api/v1/intake/visit/{dh_id}`, which nothing in the app calls. The app polls `GET /api/v1/intake/visit/{dh_id}` for up to a minute. We move the trigger to the one place that knows the photo is really saved: the node service, inside `createFollowUp_v4`.

## Flow

1. The app calls `createFollowUp_v4`. The request is unchanged.
2. The node service uploads to S3 and updates `dealerhistory.selfieimage_s3` (existing code).
3. If the S3 put returned a URL, the table update succeeded, `visit_exceeds` is `0` and `dh_id > 0`, the node service starts `POST /api/v1/intake/visit/{dh_id}` with `{"photo_saved": true}`. It does not wait yet, so intake runs while the node service finishes the rest of the follow-up work.
4. When the follow-up work is done, the node service waits for our answer for whatever is left of its budget (proposed 15 s from step 3; typical intake is about 7 s).
5. The node service adds `photo_check` to the `createFollowUp_v4` response, on every return after the photo was saved, including the S0 and S2 error returns, because the photo is saved before those checks. The value is our answer unchanged (`VisitPhotoCheck`: `dh_id`, `state`, `ahead`, `message`, `reasons`, `check.intake_id`, `check.challenged`). When the call was never started, `photo_check` is absent; when it failed or ran out of budget, it is `null`. The app treats both as "no answer".
6. The app reads `photo_check`. If `state` is `accepted` or `refused`, it shows the result page at once with no polling. If `checking` or `null`, it does what it does today: opens the result page and polls `GET /intake/visit/{dh_id}` every 5 s for up to 60 s. The challenge flow is unchanged (`check.intake_id`).

## Our side (py-image-analysis)

No new route. `POST /intake/visit/{dh_id}` already reads the visit, queues it as the feeder would, runs it out of turn under the intake switch and daily cap, waits up to `visit_check_wait_s` (25 s) and answers with `VisitPhotoCheck`. Planned work:

- Reword its docstring and the `VisitPhotoSaved` schema: the caller is the node service, not the app.
- Verify with tests, not by reading: a POST followed by the feeder's look-back queues one job and spends once; a POST whose caller hangs up still leaves the job queued; a re-filed visit (same `dh_id`, new photo) is checked again.
- Update the Postman collection wording if the route description changes.

## Goals, non-goals, anti-goals

Goals: the verdict arrives with the save in the common case; no 409 window; no registry or watcher to maintain.

Non-goals: changing how the verdict is computed; changing the feeder or `GET /intake/visit/{dh_id}`; photos that arrive through `history_version_v7_1` (it never stores one); an S3 existence API (a non-empty `selfieimage_s3` is written only after the S3 put returns, and the node service now knows both facts first-hand).

Anti-goals: `createFollowUp_v4` must never fail, or be noticeably slower, because our API is down or slow; no photo is checked or paid for twice.

## Constraints and conditions

- **Never block the save.** Short timeout, no retry, swallow and log every error. The feeder's look-back and the app's `GET` poll are the retry.
- **Skip when `visit_exceeds` is `1`.** That `dh_id` is an approval id, not a `dealerhistory` visit.
- **Call only after the table update succeeded.** Today that update is wrapped in `.catch(() => {})`; the node service must capture its result.
- **Non-IHB accounts and visits before the data floor** make us answer 422 and nothing is checked. The node service treats any non-2xx as "no answer" (`photo_check: null`).
- **A refused or capped intake queue** answers `checking`. The app falls back to `GET`.
- **Additive and reversible.** The old app ignores the extra field (to be confirmed); the node service gets a flag to switch the call off. Order: node first, then the app.

## Approaches considered

- Held call inside our `POST` (wait for the photo to appear): rejected. The photo is already on the row when a caller can know the `dh_id`, so there is nothing to wait for; the real wait is intake starting.
- Registry of `dh_id`s with a watcher: rejected. It builds a second feeder, and the node service can send the `dh_id` at the exact moment the photo is saved.
- Kick intake from the app's `GET` poll: rejected. It makes a free read-only route spend money.
- **Chosen: the node service calls our existing `POST` from inside `createFollowUp_v4`, and the verdict rides back in its response.** The user chose to carry the verdict in the response and change the app to read it.

## Who changes what

- py-image-analysis (this repo): the docstring, tests and Postman wording above.
- node-retail-app, and the PHP `shyamsteelapi` if it still serves the route (read-only for us): `docs/node-handover-intake-at-createfollowup.md`.
- Retail CRM app (Soumi's repo, read-only for us): `docs/app-handover-verdict-in-createfollowup.md`.

## Open items

- Which service answers `createFollowUp_v4.php` in each environment. The app calls `https://retail.shyamsteel.in/shyamsteelapi/v1/createFollowUp_v4.php`; `node-retail-app` is a port meant to be mounted at that path, and I could not see which one is live. The change goes in whichever serves it.
- Whether that service can reach our API, and the base URL per environment. Owner: whoever runs it.
- Authentication: none, by design. Our intake calls take no auth header (`docs/app-handover-my-photos.md` says so), so network access is the only guard on a route that spends Gemini money. Decide whether to add a shared key.
- The wait budget: the app has no timeout of its own on `createFollowUp_v4` (nothing in `ApiManager.doApiRequest`), and its `ProgressDialog` stays up for the whole wait. The 15 s is my call.

## Left to the builder

The exact field name and `null` handling, the timeout value, the log wording, and the test layout.
