# Photo checks list: `GET /api/v1/intake/mine`

Handover for the Retail CRM app (Flutter, `ssmlretailcrm`).
Backend: py-image-analysis, branch `dev`, commit `ecb7300`. Available on stage once the backend is deployed.
Postman: `docs/postman/retailcrm-app-visit-photo-check.postman_collection.json`, request **My photos (slim list, includes in-process)**.

## 1. What this is for

The Photo checks screen should show a field executive every site photo they submitted, with its status, **including photos that are still being checked**. The old call for this, `GET /api/v1/intake?post_user=…`, only knows a photo once its check has finished, and returns about 40 fields per row of which the screen uses a handful. `/mine` replaces it for this screen:

- one item per visit, newest first, last 7 days by default;
- a photo appears as soon as the visit is queued for checking (`state: checking`), not when the check ends;
- only the fields the screen needs.

Nothing else changes. `POST /intake/visit/{dh_id}`, `GET /intake/visit/{dh_id}` and the challenge calls work as before. The old list still works, so the shipped app version is not broken.

## 2. The call

```
GET {base_url}/api/v1/intake/mine?post_user=<empId>&limit=50
```

| Query param | Required | Meaning |
|---|---|---|
| `post_user` | yes | The employee id (`empId`), the same value the app already sends as `post_user`. Blank gives 400. |
| `since` | no | `YYYY-MM-DD HH:MM:SS`, server local time. Default: 7 days ago. Leave it out unless you need a different window. |
| `limit` | no | 1 to 200, default 50. |

No auth header, like the other intake calls. It is free and writes nothing, so call it as often as the screen needs.

### Response

```json
{
  "items": [
    {
      "dh_id": 4242,
      "state": "refused",
      "ahead": null,
      "submitted_at": "2026-11-02 10:15:30",
      "photo_url": "/api/v1/intake/3f9c…/photo",
      "reasons": [
        { "rule": "building_incomplete", "message": "The whole building is not in the frame. Step back and take it again so the building is complete from the ground to the top." }
      ],
      "intake_id": "3f9c…",
      "challenged": false
    },
    {
      "dh_id": 4250,
      "state": "checking",
      "ahead": 3,
      "submitted_at": "2026-11-02 10:41:02",
      "photo_url": "https://<crm-bucket>/visit/4250.jpg",
      "reasons": [],
      "intake_id": null,
      "challenged": null
    }
  ]
}
```

### Fields

| Field | Type | Notes |
|---|---|---|
| `dh_id` | int | The visit. Same id `history_version_v7_1.php` returned. |
| `state` | string | `checking`, `accepted`, `refused` or `failed`. See section 3. |
| `ahead` | int or null | Photos queued in front of this one. Only set while `checking`. |
| `submitted_at` | string or null | When the photo was queued (or checked). Server local time, `YYYY-MM-DD HH:MM:SS`. Display only. |
| `photo_url` | string or null | See section 4. |
| `reasons` | list | Only on `refused`; empty otherwise. Each has a stable `rule` and a `message` written for the field executive. Show `message`; if you need to branch, branch on `rule`, never on the wording. |
| `intake_id` | string or null | What a challenge is addressed to. **Null until the check exists**, so null while `checking`. |
| `challenged` | bool or null | Whether the field executive has already objected to this refusal. Null when there is no `intake_id`. |
| `reupload` | object | Retake status for this visit. See section 5b. |

## 3. What to show for each state

| `state` | Show | Challenge button |
|---|---|---|
| `checking` | "Being checked". If `ahead` > 0, "n photos ahead of yours". | No |
| `accepted` | Accepted. | No |
| `refused` | Each `reasons[].message`. | Yes, when `intake_id` is set and `challenged` is not `true` |
| `failed` | "Could not be checked." This never blocks the visit; the visit is already filed. | No |

A visit that was refiled with a new photo shows once, with the **new** photo's state.

The list is a snapshot. To follow a photo that is `checking`, refresh the list (pull to refresh, or about every 10 seconds while the screen is open and at least one item is `checking`; stop when none is). That polling interval is a suggestion, not a requirement of the backend.

## 4. Showing the photo

`photo_url` is one of two things:

1. **Starts with `/`**, for example `/api/v1/intake/<intake_id>/photo`. This is our copy: a small JPEG thumbnail (320 px on the long edge). Load `{base_url}` + `photo_url`. The response is `image/jpeg` with a long private cache header, so cache it.
2. **Starts with `http`**. This is the CRM link to the original photo. Load it as is.

Always handle a load failure with a placeholder. Our thumbnail route answers 404 for an old check whose copy was not kept; in that case the list normally already gives you the CRM link instead, but do not rely on it.

`photo_url` can be null in the rare case where neither exists.

## 5. Challenging a refusal (unchanged)

Not new, repeated here because the list drives it. Send it only for `state == "refused"`, when `challenged != true`.

```
POST {base_url}/api/v1/intake/{intake_id}/challenge
Content-Type: application/x-www-form-urlencoded
reason=<required, not blank>&challenger=<optional, free text>
```

- `reason` is required and must not be blank (400 otherwise). Do not let the user send it empty.
- The verdict is never changed: the objection is stored beside it. For a photo checked by link (the normal case for visit photos) it also sends the photo on for head-office review.
- After a successful challenge, show the item as challenged (`challenged: true` on the next list refresh).
- `DELETE /api/v1/intake/{intake_id}/challenge` withdraws it. 404 on that call means "nothing to withdraw" and can be treated as done.

## 5b. Reuploads: how many, how long, and what to pre-fill

A refused photo can be taken again on the same visit. The app files it the way it already does (the Node routes are not changed); this API only **reports** the rules, it cannot stop a refile. So the app must hide the retake button when `allowed` is false.

Policy: **3 reuploads, within 1 hour of the visit's first refusal.** The hour does not restart on a retake, and a challenge neither uses an attempt nor stops the clock. Both numbers are server settings and may change; always read them from the response, never hard-code them. A reupload is counted per photograph, not per link: filing the same photo twice (for example an app retry after a failed follow-up) is not a second reupload.

Every `/mine` item carries:

```json
"reupload": {
  "is_reupload": true,
  "used": 1,
  "max": 3,
  "remaining": 2,
  "deadline": "2026-11-02 11:15:30",
  "allowed": true
}
```

| Field | Meaning |
|---|---|
| `is_reupload` | The current photo is not the visit's first. Use it to label an item "Reupload". |
| `used`, `max`, `remaining` | Reuploads made, allowed, left. |
| `deadline` | First refusal plus 1 hour, server local time. Null if the visit was never refused. Show a countdown from it, comparing against the server's time (`submitted_at` values), not the phone's clock. |
| `allowed` | True only when the photo is `refused`, `remaining` > 0 and it is before `deadline`. Show the retake button only when true. |

When the executive taps retake, open the reupload screen and pre-fill it from:

```
GET {base_url}/api/v1/intake/visit/{dh_id}/previous
```

```json
{
  "dh_id": 4242, "attempt": 1,
  "dealer_id": "D-1", "dealer_name": "Test Dealer",
  "visit_date": "2026-11-02", "location": "Plot 4, Salt Lake",
  "latitude": 22.58, "longitude": 88.41,
  "remarks": "No Of Running Sites(N): 3",
  "photo_url": "https://<crm-bucket>/old.jpg",
  "reasons": [ { "rule": "blurred", "message": "..." } ],
  "reupload": { "is_reupload": false, "used": 0, "max": 3, "remaining": 3, "deadline": "...", "allowed": true }
}
```

- This is what **we** hold from the CRM visit row and our records. The rest of the visit form (stock, competitor and so on) lives in the app and the Node backend, so the app pre-fills those from its own data.
- `photo_url` and `reasons` are the last refused photo and why; both are empty before any refusal. Show the reasons on the reupload screen so the executive knows what to fix.
- `attempt` is how many photos have been filed on the visit so far. `/previous` also counts a photo the CRM already holds but our checker has not picked up yet, so right after a refile it can be one step ahead of `/mine`; in that moment `allowed` is false.
- 404: the CRM has no visit with a photo at that `dh_id`. 503: no record database.
- Free, and writes nothing.

## 6. Errors

| Code | When | What to do |
|---|---|---|
| 200 | Always, including an empty list (`"items": []`) | Render; an empty list means nothing submitted in the window. |
| 400 | `post_user` blank | A bug in the app; do not call without it. |
| 502 | The record or CRM database could not be reached | Show "Could not load, try again". Body: `{"detail": "..."}`. |
| 503 | The server keeps no records (`RECORD_DB_HOST` unset) | Same as 502. |
| 422 | A parameter is the wrong type, for example `limit=abc` | A bug in the app. |

A refused photo is **not** an error: it is a normal item with `state: refused`.

## 7. Known limits (so they are not reported as bugs)

- The reupload limits are advisory: a refile that ignores `allowed` still reaches the CRM. Treat `allowed` as the app's rule to enforce.
- Matching on `post_user` is exact and case-sensitive. Send the same `empId` string every time.
- The window is by server local time. An item can sit at the edge of the 7 days.
- A refusal challenged today but originally refused more than 7 days ago can reappear near the top of the list.
- If a photo fails and is re-queued, the item may show `failed` and lose its Challenge button until the new check finishes.
- Two employees filing the same account on the same day is not yet verified end to end; report it if a list ever shows a photo that is not the user's.

## 8. How to test

1. Import the Postman collection, set `base_url` (stage by default) and `post_user` (an `empId` that has filed an IHB OWNER visit recently).
2. Send **My photos (slim list, includes in-process)**. Its tests check the field set, the allowed states and that `reasons` is empty unless refused.
3. To see `checking`: file a visit, call **The photo is saved: check it now** with its `dh_id`, then call My photos straight away.
4. To see a refusal: use a visit whose photo is a selfie or a shop. Then **Challenge the refusal**; the next My photos call shows `challenged: true`.
5. The app's own tests should cover: each of the four states, `intake_id: null` while checking, a relative and an absolute `photo_url`, a failed photo load, an empty list, and no Challenge button once `challenged` is true.
