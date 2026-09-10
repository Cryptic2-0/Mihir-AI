# The quality gate

A free local look at the picture, taken before the paid one.

## The problem it fixes

The questionnaire already answers `image_quality`, `exposure` and
`image_usable` — see [image_fields.md](image_fields.md). But those come back
*from* `generateContent`, which is the call that costs the money. They describe
the spend; they do not prevent it.

So a photograph of a pocket costs the same as a photograph of a shop:

```
vision input   2,502 tokens @ $0.30/M  =  $0.000751
vision output    694 tokens @ $2.50/M  =  $0.001735   (67% of the bill)
image embed      258 tokens @ $0.45/M  =  $0.000116
                                          ---------
                                          $0.002602
```

…and then answers `image_quality: very_blurry, image_usable: false` for it.

`app/core/image_quality.py` runs first. It decodes the bytes, scales them to a
512-pixel grey copy, and reads two numbers off it:

* **blur** — the variance of the 4-neighbour Laplacian. Sharp photographs have
  edges, edges are where the second derivative is large, and a blurred one has a
  Laplacian that is nearly flat.
* **exposure** — mean level, plus the fraction of pixels crushed to black
  (≤ 16) or blown to white (≥ 240).

No network, no model, nothing billable. If either number says there is nothing
on the picture to read, the vision call is not made.

Two rules it follows deliberately:

* **It only ever refuses.** A pass means "nothing here says don't spend the
  money", never "this image is good". Judging the picture is still the model's
  job.
* **Bytes it cannot decode are passed, not refused.** Pillow reads fewer formats
  than Gemini does, and the upload check only parses the header — so a truncated
  or exotic file reaches the gate and fails to decode there. Dropping a good
  image to save $0.0026 is the expensive mistake, so the gate abstains
  (`status: "undecodable"`) and the call goes ahead.

Only the *vision* call is withheld. The image is still embedded, still indexed
and still searchable: the embedding is $0.000116, and a blurred selfie is exactly
the kind of thing worth finding a near-copy of.

## Where the thresholds come from

Fitted against 187 images this pipeline had **already paid** to have judged —
`image_scenes` joined to `image_urls` on `content_sha256`, then to the files in
`test data/`. The model's own verdict is the label; the local blur number is the
prediction.

| the model said | n | min blur | p25 | median | p75 | max |
|---|---:|---:|---:|---:|---:|---:|
| `sharp` | 85 | 28.3 | 387.6 | 741.1 | 1223.8 | 7692.9 |
| `slightly_soft` | 21 | 89.4 | 196.6 | 383.9 | 886.8 | 5360.7 |
| `blurry` | 51 | 22.7 | 68.5 | 131.2 | 292.9 | 1236.3 |
| `very_blurry` | 28 | 0.0 | 0.4 | 16.2 | 82.4 | 424.6 |

The four classes separate at the bottom end, which is the only end that matters
to a gate. What each candidate floor would have done:

| floor | refused | of which the model called unusable | usable, refused anyway |
|---:|---:|---:|---:|
| 5 | 11 | 11 | 0 |
| 10 | 12 | 11 | 1 |
| 15 | 14 | 11 | 3 |
| **20** | **15** | **11** | **4** |
| 25 | 17 | 11 | 6 |
| 30 | 24 | 11 | 13 |
| 50 | 28 | 12 | 16 |

**20 is the default**, and the reason is the class breakdown rather than the
count: at 20 every one of the 15 images refused is one the model itself called
`very_blurry` — no `sharp`, no `slightly_soft`, no `blurry` at all. At 25 it
starts taking `blurry`; at 30 it starts taking `sharp`.

The four "usable, refused anyway" at that floor are not really a contradiction:
`image_usable` is documented as false *only* when there is genuinely nothing to
judge, so an image can be `very_blurry` and still technically usable. All four
are in the `very_blurry` class, and a `very_blurry` selfie is not evidence of a
visit. Set `QUALITY_GATE_MIN_BLUR=10` to refuse only what the model also marked
unusable.

Two of the 13 unusable images clear the floor comfortably (blur 399.6 and 41.5)
and are still paid for. That is the gate's ceiling: it measures whether there is
detail, not whether the detail means anything.

The exposure rules were fitted the same way and are near-total overlaps with the
blur floor — together they add one image in 3,000 that the blur floor had not
already taken. They are kept because grain in a black frame can carry enough
high-frequency noise to clear a blur floor on nothing at all:

| the model said | n | min brightness | median |
|---|---:|---:|---:|
| `normal` | 156 | 62.8 | 124.5 |
| `underexposed` | 25 | 4.5 | 33.1 |

`QUALITY_GATE_MIN_BRIGHTNESS=12` sits below every `normal` image in the fit by a
factor of five.

## What it costs and what it saves

Measured over the whole 59,202-image corpus with
`scripts/quality_gate_report.py`:

> **The corpus these numbers were measured on no longer exists.** `test data/`
> was deleted on 2026-09-09. The figures below stand as the record of that run,
> but they cannot be reproduced as they were: the report walks the image
> directory and draws a `random.sample` under a fixed seed, so a rebuilt corpus
> with even one image missing re-seeds the sample and shifts the numbers. Treat
> them as a historical measurement, not a re-runnable one.

<!-- CORPUS RESULTS -->

## Re-fitting it

```bash
# what the current settings would refuse, and what that is worth
python scripts/quality_gate_report.py "test data"

# faster, on a repeatable random sample
python scripts/quality_gate_report.py "test data" --sample 3000 --seed 7

# what every candidate blur floor would refuse
python scripts/quality_gate_report.py "test data" --sweep
```

The sweep says how *much* a floor would refuse. It cannot say whether refusing
was right — that needs images the vision model has already judged, which is the
join at the top of this file. Every ingest writes `quality_status`,
`quality_blur`, `quality_brightness`, `quality_dark_fraction` and
`quality_bright_fraction` onto the image vector, passes included, so the fit can
be redone against the corpus itself rather than against this snapshot of it.

## What a skip looks like

`scene.status` is `"skipped"`, distinct from the three that already existed:

| status | meaning |
|---|---|
| `success` | the probe ran and answered |
| `skipped` | the probe was enabled and deliberately not run — this gate |
| `disabled` | `SCENE_ANALYSIS_ENABLED=false`, or `with_scene=false` on the request |
| `error` | the probe ran and failed |

The distinction is load-bearing: `error` means answers are missing that should
be there and something should go and fetch them. `skipped` means they were never
worth buying.

```json
{
  "image_id": "img-4e089e54f5ec5808c8e6ada7461df518",
  "status": "success",
  "dimensions": 1536,
  "scene": {
    "status": "skipped",
    "message": "blur score 3.7, under the 20 floor (no edge detail to read)",
    "recorded": false
  },
  "usage": {
    "vision_input_tokens": 0,
    "vision_output_tokens": 0,
    "image_embed_tokens": 258,
    "total_tokens": 258,
    "cost_usd": 0.00011610
  }
}
```

No row is written to `image_scenes` — there are no answers to write. The
decision itself is on the image vector, in `quality_status` and
`quality_reason`.

`/match` is gated by the same check, and it matters more there: that probe runs
on every check, so an unreadable upload would otherwise be paid for once per
check rather than once per image. A skipped upload returns no scene report, and
the hits are ranked on the image vector alone — which is what already happens
when the probe is switched off.

## Settings

| setting | default | what it does |
|---|---:|---|
| `QUALITY_GATE_ENABLED` | `true` | off restores the previous behaviour exactly |
| `QUALITY_GATE_MIN_BLUR` | `20.0` | Laplacian variance floor; see the fit above |
| `QUALITY_GATE_MAX_DARK_FRACTION` | `0.85` | share of pixels at or below level 16 |
| `QUALITY_GATE_MIN_BRIGHTNESS` | `12.0` | mean level floor |
| `QUALITY_GATE_MAX_BRIGHT_FRACTION` | `0.90` | share of pixels at or above level 240 |
| `QUALITY_GATE_MIN_EDGE` | `96` | shorter edge in pixels; below this it is a thumbnail |
