# Face check service — design

Date: 2026-11-17 · Author: Soumya Sarkar

## Intent

A face service for employees, built on Amazon Rekognition, that answers three
questions:

1. **Register.** Is this person new? Refuse a registration whose face already
   belongs to someone on file, and say who that is. One person, one account.
2. **Upload check.** Is the face in this registered user's photo actually
   theirs?
3. **Identify.** Whose face is this, and what are their employee details?

This is a first version. Soumya expects to add features later.

## Separation from the existing project (hard rule)

The service is completely separate from the visit-photo fraud pipeline in
`py-image-analysis/`:

- It has its own folder, `face-check-api/`, at the repo root.
- It has its own `requirements.txt`, its own config and its own tests.
- It imports nothing from `py-image-analysis/`.
- It reads and writes none of the pipeline's tables, queues, Redis, Gemini or
  CRM MySQL.
- Its only shared resource is the stage Postgres **server** (Soumya, 2026-11-17): database
  `uzi_image_analysis`, role `uzi_app`. Checked 2026-11-17: the role has CREATE on the
  database, and no `face_check*` schema exists yet. Connection settings are `FACE_DB_*` in
  the service's own `.env`, never read from `py-image-analysis/.env`. All of the
  service's tables live in their own schema, `face_check`.

## Goals

- `POST /users/register`: refuse a duplicate face (409, with the matching
  users), and refuse an unusable photo (422).
- `POST /users/{employee_code}/photos`: return a per-photo result of `match`,
  `other_user`, `unknown_face` or `no_face`.
- `POST /identify`: return the best-matching employee's details, or "not
  found".
- `GET /users`, `GET /users/{employee_code}` and `DELETE /users/{employee_code}`,
  so registrations can be checked and mistakes removed.
- The whole flow can be tested in Postman.
- Cost stays at about ₹0.09 per uploaded photo and about ₹0.26 per
  registration.

## Non-goals (for now)

- No liveness check, which would need a change in the mobile app.
- No UI.
- No login or auth on the endpoints: stage only, like the existing test
  routes. To be added before prod.
- No link to CRM employee tables. Employee details are whatever is supplied at
  registration.
- No storage of upload photos. Only the result row is kept.

## Anti-goals

- **Never let a near-duplicate through silently.** If the duplicate search
  fails (AWS error or timeout), registration fails with 503 and is not
  allowed.
- **Never leave the face collection and the database disagreeing.** If any
  step of a registration fails, delete whatever was already created in
  Rekognition and roll back the database.

## Face engine: Rekognition only

The service is built for Amazon Rekognition only, with no local face engine
(Soumya, 2026-11-17). Soumya adds AWS credentials once the build is complete.

Until then:

- All tests run against `FakeFaceIndex`, an in-memory stand-in behind the same
  `FaceIndex` interface.
- `scripts/live_smoke.py` is written now and run as the first live check once
  credentials exist.

## Constraints

- AWS Rekognition in **ap-south-1**. One collection per environment,
  `face-check-stage` and `face-check-prod`, set by config.
- Photos are sent to Rekognition as bytes. Rekognition's limits are 5 MB,
  JPEG or PNG. The service shrinks anything larger to a 1600 px longest side
  before sending.
- **This machine has no AWS credentials.** All tests use a fake Rekognition
  client behind an interface. A live check is a separate script that runs
  once credentials, or an IAM role with Rekognition permissions, exist.
- **Tests must never touch the live schema.** They run in schema
  `face_check_test`, which is created and dropped by the test setup.
- Python 3.14 and FastAPI, the same stack as the rest of the repo. No code is
  shared with it.

## Approaches considered

| Approach | Trade-off | Decision |
|---|---|---|
| **A. Rekognition users** (`CreateUser` + `AssociateFaces`, search with `SearchUsersByImage`) | Several face photos per person are grouped under one user ID. A search returns people, not individual photos. Adding a second enrolment photo later needs no new logic. | **Chosen** |
| B. Rekognition faces only (`SearchFacesByImage`, one `ExternalImageId` per face) | Slightly simpler API. A person with several photos comes back as several hits, and the code has to merge them into one person. | Rejected |
| C. Self-hosted face embeddings (InsightFace + pgvector) | No per-call fee, but a model to host, tune and maintain. Soumya asked for the AWS model. | Rejected |

## How it works

### Data: schema `face_check`

- `users`
  - `employee_code` (text, unique, also the Rekognition user ID)
  - `name`, `phone`, `email`, `department`, `designation`, `branch` (text;
    only `name` is required)
  - `face_id` (Rekognition face ID)
  - `photo` (bytea, the registration photo shrunk to a 512 px longest side,
    so a duplicate response can show the face)
  - `consent_at` (timestamptz)
  - `override_approved_by` (text, null unless a look-alike was let through)
  - `created_at`
- `face_checks`: one row per checked photo, from both upload checks and
  identify calls
  - `id`
  - `kind` (`upload` | `identify`)
  - `claimed_employee_code` (null for `identify`)
  - `result`
  - `matched_employee_code`
  - `similarity`
  - `detail` (jsonb, the raw Rekognition summary)
  - `created_at`

The schema is created by a numbered SQL migration in
`face-check-api/migrations/`, run at startup.

### Register: `POST /users/register` (multipart)

The request has `photo`, `employee_code`, `name`, the optional detail fields,
`consent=true` (required), and optional `override_approved_by`.

1. **Validate the request.** Return 422 if consent is missing or the photo is
   not an image. Return 409 if `employee_code` already exists.
2. **Check the photo quality** with `DetectFaces`. The photo needs exactly one
   face. Return 422 with a reason (`no_face`, `multiple_faces`, `blurry`,
   `too_dark`, `face_turned` or `face_too_small`) if any of these fail:
   - sharpness ≥ 40
   - brightness ≥ 30
   - |yaw| and |pitch| ≤ 30°
   - face box ≥ 10% of the image width
3. **Look for a duplicate** with `SearchUsersByImage` at
   `REGISTER_MATCH_THRESHOLD` (default 90).
   - If any user matches and there is no `override_approved_by`, return 409
     `face_already_registered` with up to 3 matches. Each match gives
     `employee_code`, `name`, `department`, `similarity` and a
     `photo_url` (`GET /users/{code}/photo`).
   - If `override_approved_by` is present, register anyway and record who
     approved it.
4. **Enrol the face.** Run `IndexFaces` (MaxFaces 1, QualityFilter AUTO),
   then `CreateUser`, then `AssociateFaces`, then insert the `users` row.
   On any failure, undo the earlier steps in reverse order.
5. Return 201 with the user, without the photo bytes.

### Upload check: `POST /users/{employee_code}/photos` (multipart, 1–10 files)

Returns 404 if the user doesn't exist. Each photo gets one `SearchUsersByImage`
call at `UPLOAD_MATCH_THRESHOLD` (default 90). Rekognition searches the
largest face in the photo.

| Result | When |
|---|---|
| `match` | the top match is the uploader |
| `other_user` | the top match is someone else; their code, name and similarity are returned |
| `unknown_face` | a face was found but nobody matched |
| `no_face` | Rekognition found no face |

The response also gives `faces_in_photo`, the searched face plus any
unsearched faces, so that a group photo is visible. Every result is recorded
in `face_checks`.

### Identify: `POST /identify` (multipart, one photo)

One `SearchUsersByImage` call. The result is `identified` (with the full
employee details and the similarity), `unknown_face` or `no_face`. It is
recorded in `face_checks`.

### Supporting routes

| Route | What it does |
|---|---|
| `GET /users` | paged list of users |
| `GET /users/{code}` | one user's details |
| `GET /users/{code}/photo` | the stored 512 px JPEG |
| `DELETE /users/{code}` | delete the Rekognition user and its faces, then the row |
| `GET /health` | DB status and collection status |

On startup the service creates the collection if it doesn't exist.

### Configuration (env, prefix `FACE_`)

- `FACE_AWS_REGION` (default `ap-south-1`)
- `FACE_COLLECTION_ID`
- `FACE_DATABASE_URL`
- `FACE_DB_SCHEMA` (default `face_check`)
- `FACE_REGISTER_MATCH_THRESHOLD` (default 90)
- `FACE_UPLOAD_MATCH_THRESHOLD` (default 90)
- AWS credentials come from the standard boto3 chain: an env profile locally,
  the IAM role on ECS.

### Code layout

```
face-check-api/
  app/main.py            FastAPI app, routes
  app/config.py          settings
  app/face_index.py      FaceIndex protocol + result types
  app/rekognition.py     Rekognition engine
  app/fake_index.py      in-memory FaceIndex for tests
  app/db.py              psycopg pool, migrations, queries
  app/images.py          decode, resize, JPEG encode
  app/service.py         register / check / identify logic (no HTTP)
  migrations/0001_init.sql
  tests/
  scripts/live_smoke.py  one real register+check+identify against AWS
  requirements.txt
  README.md
docs/postman/face-check-api.postman_collection.json
```

## Calls made for Soumya, to correct while reading

1. **Override.** A look-alike is refused, but `override_approved_by` lets a
   registration through.
2. **Consent.** `consent=true` is required to register.
3. **Thresholds.** Both thresholds are 90% to start, tuned on real photos
   later.
4. **Quality limits.** The registration photo limits are the numbers in step 2
   of Register.
5. **Photos stored.** Only the registration photo is kept (512 px, in
   Postgres). Upload and identify photos are not stored.
6. **Employee details.** The detail fields are `name`, `phone`, `email`,
   `department`, `designation` and `branch`. Only `name` is required.
7. **Same Postgres server.** The service uses the stage Postgres server, in
   its own schema, rather than a new database server.
8. **No auth.** There is no auth in v1, and it must be added before prod.

## Decisions from the builder check (my calls; correct any)

- **Upload `match` after an override.** An upload is a `match` if the
  uploader is anywhere among the matches at or above the threshold, not only
  at the top. When the uploader and someone else both match, the result is
  still `match`, and the other names are listed in `also_matched`.
- **Identify has its own threshold.** `FACE_IDENTIFY_MATCH_THRESHOLD`
  defaults to 95, stricter than the upload threshold, because a wrong
  answer shows a stranger's details.
  - If two or more users score at or above it, the result is `ambiguous`,
    with the candidates ranked and no details picked.
- **Engine errors during an upload batch.** A failing photo gets the result
  `error` (with a message) and is recorded. The rest of the batch carries
  on. An error is never reported as `unknown_face`.
- **Registrations run one at a time.** The duplicate check and the enrol
  step hold a Postgres advisory lock, so two simultaneous registrations of
  one face cannot both pass.
  - Registration waits for the new user to become ACTIVE.
    It checks every 0.5 s for up to 10 s. On a timeout it rolls back and
    returns 503.
- **Employee code format.** It must match `^[A-Za-z0-9_.:-]{1,64}$`, the
  characters Rekognition allows in a user ID. It is stored and compared in
  upper case.
- **Delete erases history.** `DELETE /users/{code}` also deletes every
  `face_checks` row that names the code, as claimed or as matched. That
  fits a withdrawal of consent. `detail` never stores another user's
  personal details, only codes and scores.

## Left to the builder

- Exact error JSON shapes, beyond the fields named above.
- Paging parameters.
- Image decoding library: Pillow.
- How the fake index simulates similarity: a test sets it with a lookup table
  of face to person.
