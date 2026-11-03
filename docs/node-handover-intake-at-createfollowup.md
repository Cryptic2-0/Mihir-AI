# Start the photo check from `createFollowUp_v4`

Handover for the owners of the service behind `https://retail.shyamsteel.in/shyamsteelapi/v1/`: `node-retail-app`, and the `shyamsteelapi` PHP if it still answers `createFollowUp_v4.php` in any environment. Make the same change in whichever one serves the route.
Backend: py-image-analysis, branch `dev`. The route this calls already exists, so nothing needs deploying on our side first.
Design: `docs/superpowers/specs/2026-11-03-intake-at-createfollowup-design.md`.

## 1. What this is for

The Retail CRM app saves an IHB owner's site photo through `createFollowUp_v4`. Today we find out about the photo later, through a feeder that polls the CRM, and the app polls us for the verdict for up to a minute. This service is the one place that knows the photo was really saved, so it should tell us at that moment and hand the verdict back in the same response.

Nothing else changes: the request, the S3 key, the table update and every existing response field stay as they are.

## 2. The call

```http
POST {IMAGE_ANALYSIS_URL}/api/v1/intake/visit/{dh_id}
Content-Type: application/json

{"photo_saved": true}
```

No auth header, like every intake call. It reads the visit from the CRM, queues the photo, runs the check at once and answers in about 7 s (25 s at most). Answer on 200:

```json
{
  "dh_id": 4242,
  "state": "refused",
  "ahead": null,
  "message": "",
  "reasons": [{ "rule": "building_incomplete", "message": "The whole building is not in the frame. …" }],
  "check": { "intake_id": "3f9c…", "challenged": false, "…": "…" }
}
```

`state` is `not_seen`, `checking` (with `ahead`), `accepted`, `refused` or `failed`. Pass this object through unchanged as `photo_check`; the app reads it, you do not interpret it.

Any other status is "no answer": 400, 404 (no such visit), 409 (no photo on the row), 422 (not an IHB account, or older than the data floor), 502 or 503. Treat all of them, and any network error or timeout, as `null`. 422 is normal for every non-IHB follow-up.

## 3. The change in `createFollowUp_v4`

One new helper and three small edits, in `src/endpoints/v1/createFollowUp_v4.ts` (PHP: `v1/createFollowUp_v4.php`, the selfie block).

**3.1 A helper that never rejects** (new file, e.g. `src/lib/photo-check.ts`; the repo already does outbound calls this way with `fetch` and `AbortSignal.timeout`, for example `src/lib/sms.ts`):

```ts
export type PhotoCheck = Record<string, unknown>;

/** Starts the check now. The promise never rejects: our answer, or null. */
export function startPhotoCheck(dhId: string | number): Promise<PhotoCheck | null> {
  const { enabled, baseUrl, waitMs } = config.imageAnalysis;
  if (!enabled || !baseUrl) return Promise.resolve(null);
  return fetch(`${baseUrl}/api/v1/intake/visit/${encodeURIComponent(String(dhId))}`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ photo_saved: true }),
    signal: AbortSignal.timeout(waitMs),
  })
    .then(async (res) => (res.ok ? ((await res.json()) as PhotoCheck) : null))
    .catch((err) => {
      console.warn(`[photo-check] dh_id ${dhId}: ${err?.message ?? err}`);
      return null;
    });
}
```

Config (names are proposals, put them with `aws` in `src/config/index.ts`): `IMAGE_ANALYSIS_ENABLED` (default off), `IMAGE_ANALYSIS_URL` (per environment), `IMAGE_ANALYSIS_WAIT_MS` (default 15000). The timer starts when the call starts, so the total extra wait is at most `waitMs` minus the follow-up work that runs meanwhile.

**3.2 Start it when, and only when, the photo is really saved.** In the `visit_exceeds === '0'` branch (lines 250-261 today), start the call after the table update succeeded, when all of these hold:

- `uploadSelfie` returned a URL (today `''` means the S3 put failed and the row gets no link);
- `toNum(dh_id) > 0`;
- the `update dealerhistory … where dh_id=…` did not throw. It is wrapped in `.catch(() => {})` today, so capture the outcome: `const saved = await db.exec(…).then(() => true, () => false)`.

Do **not** start it in the `visit_exceeds === '1'` branch: that `dh_id` is a `dealerhistory_approval` id, and we would read the wrong table. Do not start it when the visit was found by dealer, employee and date (`dh_id` missing): there is no key to send; our feeder's look-back covers it.

Do not `await` it here. Keep it in a variable and let the rest of the follow-up run while we work.

**3.3 Attach the answer on the way out.** The handler has several `return`s after the photo is saved: the S0 error (line 275), `invalid account` (282), the S2 error (302) and the S1 success (405). The photo is saved before any of them, so all of them should carry the answer. Rather than edit each, make the exported handler a thin wrapper:

```ts
const handler: Handler = async (ctx) => {
  const slot: { check: Promise<PhotoCheck | null> | null } = { check: null };
  const out = await run(ctx, slot);            // the existing body, renamed; it sets slot.check in 3.2
  if (slot.check && out && typeof out === 'object') {
    (out as Record<string, unknown>).photo_check = await slot.check;
  }
  return out;
};
```

Paths that send no body (`res.end(); return undefined`) are left alone. When the call was never started, `photo_check` is absent. When it failed or timed out, it is `null`. The app treats both the same.

## 4. Rules the change must keep

- **The save never fails or stalls because of us.** No retry, no throw, errors logged and swallowed, timeout enforced. The feeder's look-back and the app's `GET /intake/visit/{dh_id}` are the retry.
- **No photo bytes or URLs in the log line.**
- **One flag turns it all off**, and with it off the response must be byte-identical to today.
- **Egress:** the task that runs this service must be able to reach `IMAGE_ANALYSIS_URL` (stage and live are different hosts). We have not confirmed this, and only you can.

## 5. How to check it (the repo has no test runner, so these are by hand on stage)

| # | Do | Expect |
|---|---|---|
| 1 | Flag off, file an IHB visit with a photo | Response identical to today's |
| 2 | Flag on, same | `photo_check.state` is `accepted` or `refused` in about 7 s; `GET /intake/visit/{dh_id}` on our side gives the same answer |
| 3 | `IMAGE_ANALYSIS_URL` pointing at a dead port | Response normal within the wait budget, `photo_check: null`, one warning logged |
| 4 | `visit_exceeds=1` | No call reaches us; no `photo_check` |
| 5 | Make the S3 put fail | No call, no `photo_check`, response as today |
| 6 | Follow-up with an invalid field (S0) after a good photo | The error response still carries `photo_check` |
| 7 | Non-IHB account | Response normal, `photo_check: null` (we answered 422) |
| 8 | File the same visit again the same day with a new photo | Same `dh_id`, checked again |

## 6. Open

- Which service answers `createFollowUp_v4.php` in each environment: node, PHP, or both.
- Whether 15 s is the right wait. The app has no timeout of its own on this call, and its spinner stays up for the whole wait.
