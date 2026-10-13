# The tamper check

One extra question asked of every new visit photograph the front door accepts:
is this a camera pointed at the real scene, or something else? It runs as its own
Gemini call (`app/core/tamper_check.py`), stores its answer in
`image_tamper_checks`, and a finding sends the photograph to the head office
review queue with the ground `tamper`.

It asks four things, each answered `no`, `possible` or `clear`:

| Check | Meaning |
|---|---|
| `recaptured` | The camera was pointed at a screen or a printed photograph. |
| `screenshot` | The image is a screen capture, or was saved out of another app. |
| `stamp_edited` | A date, time or place stamped on the photograph has been altered. |
| `ai_made` | The picture, or part of it, was generated or altered by an AI tool. |

Only `clear` raises a review (`TAMPER_FLAG_LEVEL`). A `no` clears nothing.

## What was measured

Measured on 13 October 2026, prompt version 1.

**The test set**

- **200 real visit photographs**, spread evenly by `dh_id` through the visit
  index (IHB owner visits, 12 April to 4 October 2026).
- **50 simulated cases**, built with Pillow from other real photographs: a
  phone showing the photograph, a screenshot of it in a gallery or chat app, and
  a GPS-camera stamp with and without a hand-repainted date.
- **6 AI cases**: five real photographs edited by `gemini-2.5-flash-image`
  (a storey added, scaffolding removed, a person removed, a background replaced,
  footings added) and one generated from text.

Every case was shrunk and re-saved as a small JPEG, the way the app sends a
photograph.

**Results, `gemini-3.1-flash-lite` (the model that ships)**

| Kind | Cases | Raised `clear` |
|---|---|---|
| Real photograph | 200 | 2 |
| Screenshot, gallery app (simulated) | 6 | 6 |
| Screenshot, chat app (simulated) | 6 | 6 |
| Photographed screen, device in frame (simulated) | 8 | 8 |
| Photographed screen, a sliver of the device showing (simulated) | 6 | 5 |
| Photographed screen, cropped inside the screen (simulated) | 8 | 4 |
| Stamp, date repainted by hand (simulated) | 8 | 0 |
| Stamp, untouched (simulated control) | 8 | 0 |
| AI-edited real photograph | 5 | 0 |
| AI-generated from text | 1 | 0 |

- **The two real photographs it raised both look like photographed screens.**
  One (`dh_id` 13942938) has black bars either side of a sideways picture. The
  other (13951086) is hazy and soft with banding across it. That is a judgement
  by eye, not ground truth.
- **It raised nothing false** among the 198 other real photographs or the 8
  genuine stamps.
- **It is blind to edits.** No AI-edited photograph and no repainted stamp was
  caught.

**Other models, same prompt and cases**

| Model | Photographed screen (22) | Screenshot (12) | AI (6) | Edited stamp (8) | Cost a photograph |
|---|---|---|---|---|---|
| `gemini-3.1-flash-lite` | 17 | 12 | 0 | 0 | $0.000475 |
| `gemini-2.5-flash` | 13 | 12 | 0 | 1, named as a screenshot | $0.000703 |
| `gemini-3.8-flash`, low thinking | not run | not run | 0 | 2 of 5 answered | $0.001682 |

- **`gemini-3.8-flash` raised stamps for the wrong reason.** Its sentences said
  the year 2026 was "an impossible future date". It would say the same of a
  genuine stamp, so its stamp answers are not usable.
- **`gemini-2.5-flash-lite` could not be tested.** The API answers that it is
  "no longer available to new users".

## What the numbers do and do not say

- **The false-flag rate is the solid number.** It comes from real photographs.
- **The catch rates are an upper bound.** The screen and screenshot cases are
  simulations of the obvious version of each trick. A photographed screen with
  no device edge, glare or banding in frame will pass.
- **An edited photograph passes.** That includes one edited by Gemini itself. A
  Gemini image carries an invisible SynthID watermark, but only Google's own
  detector can read it and that detector is not open to this service.
- **An edited copy of an earlier visit photograph** is a job for the near-copy
  check (branch `feat/near-copy-check`), which compares against what the corpus
  already holds.

## Cost

`gemini-3.1-flash-lite` at list price on 13 October 2026 ($0.25 in, $1.50 out per
million tokens): about 1,590 tokens in and 50 out, **$0.000475 a photograph**
(about ₹0.04 at ₹88 to the dollar), around two seconds. It is asked only of a
photograph the front door accepted, and never twice of the same one.

The whole measurement cost $0.44: $0.23 to make the six AI cases and $0.21 in
check calls across the three models.

## Running it again

```
cd py-image-analysis
python scripts/tamper_eval_set.py fetch 400 70
python scripts/tamper_eval_set.py make
python scripts/tamper_eval_set.py ai
python scripts/tamper_eval_run.py run gemini-3.1-flash-lite minimal 0.16
python scripts/tamper_eval_run.py report
```

The set is written under `TAMPER_EVAL_DIR` (a temp folder by default), never
into the repository. A change to the prompt or the schema needs a new
`PROMPT_VERSION` and a new run.

## Settings

| Setting | Default | What it does |
|---|---|---|
| `TAMPER_CHECK_ENABLED` | `true` | Whether the question is asked at all. |
| `GEMINI_TAMPER_MODEL` | `gemini-3.1-flash-lite` | The model asked. |
| `TAMPER_THINKING` | `minimal` | Thinking level (3.x) or budget (2.5). |
| `TAMPER_FLAG_LEVEL` | `clear` | The weakest answer that raises a review. |
| `TAMPER_FLAG_RECAPTURED` and the other three | `true` | Whether that check may raise a review. Its answer is recorded either way. |
| `PRICE_TAMPER_INPUT_PER_M`, `PRICE_TAMPER_OUTPUT_PER_M` | `0.25`, `1.50` | The model's rates, for the cost columns. |
