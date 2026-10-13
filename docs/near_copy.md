# The near-copy check: an edited copy, told by its pixels

Measured 2026-09-25 on real CRM visit photographs (`construction.csv`). Code:
`app/core/near_copy.py`, `app/core/print_record.py`, `candidates._check_frames`
and `judgement.by_identity`.

## The hole it closes

A photograph's identity was `image_id`, a hash of its bytes. If someone
recoloured, brightened, straightened, cropped, stickered, screenshotted or
turned a photo before filing it again, it arrived as a new photograph.

| What was tried | Edited copies called "the same photograph" |
|---|---|
| Byte hash (`image_id`) | 0 (every edit changes the bytes) |
| Judge, text only (today's layer three), 24 copies | **0 / 24** |
| Judge with both photographs, 20 copies filed on another account | 13 / 20 said so; 19 / 20 called it reused |
| Same, after the existing guards | 9 / 20 flagged |

Two guards discarded most of the correct answers:
- `_bound_identity` strikes any reuse claim under 0.90 cosine, and recolouring
  drops the cosine to 0.81–0.89.
- `_spare_same_dealer` strikes any same-dealer reuse that is not byte-identical.

Gemini is also the wrong thing to decide with. Shown both pictures of two real
back-to-back shots of one site, filed by two field users minutes apart, it
called both pairs "the same photograph, fraud". Alignment shows the camera
moved between the shots: near objects shift against far ones and the clouds
changed. So the decision is made from the pixels, locally.

## How it works

1. **A print per photograph, at ingest.** A 63-bit DCT perceptual hash of the
   brightness plus a greyscale thumbnail (≤640 px, median 34 KB), stored in
   `image_prints`. It takes about 4 ms and makes no call.
2. **Finding.** A hash search over every print, trying the upload in all 8 turns
   and flips. This is the fifth candidate source, `near_copy`, and it catches a
   recoloured or turned copy on any account. It only proposes: a hit that
   doesn't line up is dropped.
3. **Deciding.** Every shortlisted candidate is lined up against the upload in
   about 86 ms each:
   - ORB keypoints, then one RANSAC fit of a **similarity** (turn, zoom and
     shift, tried as filed and mirrored);
   - **whole-picture agreement**: the edge-map correlation over the overlap once
     aligned, with the sharper image brought to the softer one's scale;
   - the homography's perspective part, when there are ≥100 points.
4. **Verdict.** `same_frame` is decided in `by_identity` exactly like a
   byte-identical file. That means no model call, `by_pixels: true`, and
   confidence 0.95. Fraud is `fraud` across accounts and `suspected` on one
   account. It is **not** spared for being the same dealer's photo. A
   `same_view` result doesn't change the verdict. It adds a note when the model
   claims one photograph.

Why the whole picture and not just keypoints: the first design (points and a
homography only) called two different photographs of one Shyam Steel banner
the same photograph, at 70 points. A flat printed thing lines up between any two
photos of it.

## The bars (`NEAR_COPY_*`), and the numbers behind them

| Setting | Value | Evidence |
|---|---|---|
| `MIN_POINTS` | 20 | unrelated pairs peaked at 10 similarity inliers (3,000 pairs) |
| `MIN_AGREEMENT` | 0.70 | copies: 1st percentile 0.72, median 0.95; back-to-back shots 0.556 / 0.644; banner pair 0.17 |
| `MAX_PERSPECTIVE` | 0.15 | copies ≤ 0.11; one back-to-back pair 0.22 |
| `VIEW_AGREEMENT` | 0.40 | below this, a fit is noise |
| `HASH_BITS` | 10 | unrelated pairs never came within 12 bits (62,317 pairs, 8-way) |

Validation with the shipped module, on 60 photographs × 10 edits: **594 / 600
copies are `same_frame`**. Across 164 same-dealer pairs and 4,000 unrelated
pairs, there were **0 false `same_frame`**. The tuning and validation samples
came from the same 354 cached photographs, so this is not a held-out test.
Re-measure on the live corpus once the backfill has run.

## Measured again on the live corpus, 13 October 2026

`scripts/near_copy_live_pairs.py`, on visits filed since 1 April 2026.

**Honest pairs.** Three visits each from 120 accounts, so 358 pairs of two
photographs of one site by one account:

| Result | Pairs |
|---|---|
| `same_frame` | 0 |
| `same_view` | 2 |
| nothing lines up | 356 |

- Points: median 3, 99th percentile 49, most 174.
- Both `same_view` pairs were looked at. Each is two different photographs of
  one site on different days, lined up on the buildings behind it (174 points,
  agreement 0.545, perspective 0.341; and 135 points, 0.581, 0.089).

**AI edits.** Five real visit photographs edited by `gemini-2.5-flash-image`,
each against the photograph it was made from:

| Edit | Result | Points | Agreement | Perspective |
|---|---|---|---|---|
| Footings added | `same_frame` | 469 | 0.785 | 0.008 |
| Storey added | `same_frame` | 414 | 0.796 | 0.012 |
| Person removed | `same_frame` | 549 | 0.757 | 0.030 |
| Scaffolding removed, wall plastered | `same_view` | 392 | 0.507 | 0.016 |
| Background replaced | nothing | 9 | — | — |

- An AI edit keeps the exposure, so it lines up on far more points than any
  honest pair did and with no perspective. The agreement falls as more of the
  picture is repainted, which is why the fourth is only `same_view`.
- Five edits is a small sample. `docs/tamper_check.md` has the other ways of
  catching them.

## What it does not catch

- **A photographic negative (inverted colours).** ORB descriptors compare
  brightness, and inversion flips every comparison. No one files a negative as a
  site photo.
- **A hue swap strong enough to reorder brightness** on very saturated colours.
  A 180° swap fails on synthetic saturated blocks; hue 60 on real photos was
  caught 57/60.
- **A perspective or keystone correction edit.** It bends the picture, so it
  reads as a moved camera (`same_view`). This errs toward a miss, not a false flag.
- **A copy nobody shortlists.** The hash finds recoloured or turned copies
  anywhere, but not straightened, cropped or screenshotted ones. Those are only
  found if the same-dealer, date, place or top-embedding source already picked
  the original. The dealer's own photographs, the likeliest source, always are.

## Operating it

- `opencv-python-headless` is required. Without it the check switches itself off
  and says so in the verdict's `gaps`.
- The prints table is created on first use. `scripts/postgres_init.sql` has the DDL.
- **Photos ingested before this have no print.** Each verdict prints up to
  `NEAR_COPY_FETCH_MAX` (8) missing candidates, the account's own first, and
  keeps them. `scripts/backfill_prints.py` does the whole corpus in one pass.
  That costs no Gemini money, only a download per photograph.
- `NEAR_COPY_ENABLED=false` turns it all off.
