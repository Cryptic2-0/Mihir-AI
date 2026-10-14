# The tamper check

A step after the front door that looks for **AI-edited photographs**. It runs on
every new visit photograph the door accepts (`app/core/tamper_check.py`), stores
what it found in `image_tamper_checks`, and a finding sends the photograph to the
head office review queue with the ground `tamper`.

A photograph of a screen, a screenshot and an edited stamp are not this step's
job. The gate 1 questionnaire already reads `rephotograph_suspected`, and the
compare stage acts on it.

## What catches an AI edit

Four ways were tried on the same cases on 13 October 2026: five real visit
photographs edited by `gemini-2.5-flash-image` (a storey added, scaffolding
removed, a person removed, a background replaced, footings added) and one image
generated from text. Each was shrunk and re-saved as a small JPEG, the way the
app sends a photograph.

| Method | Where it runs | AI edits caught | False flags | Cost a photograph |
|---|---|---|---|---|
| The picture's shape | this step, on | 4 of 5 edits, 0 of 1 generated | 0 of 469 real photographs | free |
| Lining it up with its original | compare stage, the near-copy check | 4 of 5 edits | 0 of 358 honest same-account pairs | free |
| Asking a Flash model | this step, off | 0 of 6, on three models | 0 of 200 real photographs | $0.000475 |
| Asking a Pro model | not wired in | 0 of 5 edits, 1 of 1 generated | 0 of 8 real photographs | $0.0044 |
| Google's SynthID detector | not callable | not tested | not tested | not published |

- **Every one of the five edits is caught by one of the first two.** The four
  the shape check caught and the four that lined up are not the same four.
- **The image generated from text is caught by neither.** It is square, which a
  phone also writes, and it has no original to line up with. It is the one case
  the Pro model caught.
- **Six cases is a small sample.** These numbers say the two free methods work
  on this tool; they are not rates.

### The picture's shape

An image tool does not write the size it was given. It writes one of a short
list of its own sizes, and those are not a camera's: Gemini's "3:4" is 864x1184,
which is 0.730 where a phone's 3:4 is 0.750. The app shrinks a photograph and
keeps its shape, so the ratio is still there when the file arrives.

- **Real photographs:** 469 were measured. 95.3% were 4:3, 16:9 or a tall
  full-screen mode to within half a per cent, 2.6% were square, and none had a
  shape on the list.
- **AI edits:** four of the five came back 864x1184. The fifth came back 21:9.
- **Two shapes are left off the list** because a phone writes them too: square,
  and 21:9, which sits 0.35% from a 20.5:9 phone.
- **Only Gemini's sizes were seen here.** OpenAI's and the SDXL family's are the
  sizes those tools document; none was generated for this test.

What defeats it: cropping the edited picture, or taking a screenshot of it. Two
of the simulated screen photographs below also landed on a listed shape by
accident, because the simulation added a strip to one side. So a hand-cropped
honest photograph could do the same, though none of the 469 real ones did.

### Lining it up with its original

The near-copy check (`app/core/near_copy.py`, `docs/near_copy.md`) asks whether
two photographs are one exposure. It was run on each edit against the photograph
it was made from:

| Edit | Result | Matching points | Edge agreement |
|---|---|---|---|
| Footings added | same frame | 469 | 0.785 |
| Storey added | same frame | 414 | 0.796 |
| Person removed | same frame | 549 | 0.757 |
| Scaffolding removed, wall plastered | same view | 392 | 0.507 |
| Background replaced | no match | 9 | — |

Against 40 unrelated real photographs each, none of the five matched anything.
And of 358 honest pairs, each two visits by one account, none was called the
same frame; the most any reached was 174 points. Two honest photographs taken
on different days do not line up on hundreds of points with no change of
viewpoint, so "same frame, but the building has changed" is the signature of an
edit.

A `same frame` result is decided like a byte-identical file: `suspected` on one
account, `fraud` across two, with no model call. `same view` changes nothing and
only adds a note, so the fourth edit above is the shape check's to catch.

It only works when the original is already in the corpus. That is the case that
matters most: an earlier visit photograph edited to show progress.

### Asking a vision model

The model question asks four things, each answered `no`, `possible` or `clear`:
`recaptured`, `screenshot`, `stamp_edited` and `ai_made`. It was measured on 200
real photographs, 50 simulated cases and the 6 AI cases (prompt version 1).

| Kind | Cases | Raised `clear` (`gemini-3.1-flash-lite`) |
|---|---|---|
| Real photograph | 200 | 2 |
| Screenshot (simulated) | 12 | 12 |
| Photographed screen (simulated) | 22 | 17 |
| Stamp, date repainted by hand (simulated) | 8 | 0 |
| Stamp, untouched (simulated control) | 8 | 0 |
| AI-edited or AI-generated | 6 | 0 |

- **It sees a photograph of something and is blind to a photograph that was
  changed.** The two real photographs it raised both look like photographed
  screens by eye (`dh_id` 13942938 and 13951086).
- **No Flash model saw an AI edit.** `gemini-2.5-flash` and `gemini-3.8-flash`
  also scored 0 of 6.
- **A Pro model saw the generated image and none of the edits.**
  `gemini-3.1-pro-preview`, low thinking, on the 6 AI cases and 8 real
  photographs: 0 of 5 edits, 1 of 1 generated ("the bamboo scaffolding poles
  merge into each other"), 0 of 8 real. $0.0044 a photograph, nine times the
  Flash-Lite price. `gemini-2.5-pro` could not be tested: the API answers that
  it is "no longer available to new users".
- **`gemini-3.8-flash` raised stamps for the wrong reason.** It called the year
  2026 "an impossible future date", which it would say of a genuine stamp too.
- **`gemini-2.5-flash-lite` could not be tested.** The API answers that it is
  "no longer available to new users".

Because `ai_made` is the only answer this step acts on and it caught nothing,
the model is not asked by default (`TAMPER_ASK_MODEL`).

### Google's SynthID detector

Every image Gemini makes or edits carries an invisible SynthID watermark built
to survive resizing and JPEG, and OpenAI has committed to embedding it too. It
would be the direct answer for these six cases. It cannot be used yet:

- **The watermark can only be read by Google.** A Gemini model asked through the
  API does not read it.
- **The detection API is not open.** Google announced an AI Content Detection
  API on 19 May 2026, "launching with a group of trusted partners", with no
  price and no sign-up route published
  ([Google](https://blog.google/innovation-and-ai/products/identifying-ai-generated-media-online/)).
- **The public checks are for people, not programs:** the Gemini app and the
  SynthID Detector portal.

The step to take is to ask Google Cloud for access.

## What this step does not catch

- An AI edit that was cropped or screenshotted, when its original is not in the
  corpus.
- An image generated from text in a square or camera shape.
- An edit made with a tool whose sizes are not on the list.

Taking the photograph only through the in-app camera closes all three, because
no outside file can then be filed at all.

## Cost

- **As shipped: nothing.** The shape check reads the width and height.
- **With the model asked:** `gemini-3.1-flash-lite` at list price on 13 October
  2026 ($0.25 in, $1.50 out per million tokens), about 1,590 tokens in and 50
  out, $0.000475 a photograph (about ₹0.04 at ₹88 to the dollar).

The measurement cost $0.50: $0.23 to make the six AI cases and $0.27 in model
calls, $0.06 of that on the Pro model. The shape and line-up tests cost nothing.

## Running it again

```
cd py-image-analysis
python scripts/tamper_eval_set.py fetch 400 70
python scripts/tamper_eval_set.py make
python scripts/tamper_eval_set.py ai
python scripts/tamper_eval_run.py shapes
python scripts/tamper_eval_run.py run gemini-3.1-flash-lite minimal 0.16
python scripts/tamper_eval_run.py report
```

The set is written under `TAMPER_EVAL_DIR` (a temp folder by default), never
into the repository. A change to the prompt or the schema needs a new
`PROMPT_VERSION` and a new run. The line-up test is
`python scripts/near_copy_live_pairs.py edits`, on the same files.

## Settings

| Setting | Default | What it does |
|---|---|---|
| `TAMPER_CHECK_ENABLED` | `true` | Whether the step runs at all. |
| `TAMPER_FLAG_AI_SHAPE` | `true` | Whether an image tool's shape raises a review. |
| `TAMPER_ASK_MODEL` | `false` | Whether the model is asked the four questions. |
| `TAMPER_FLAG_AI_MADE` | `true` | Whether the model's `ai_made` answer raises a review. |
| `TAMPER_FLAG_RECAPTURED`, `_SCREENSHOT`, `_STAMP_EDITED` | `false` | Whether those answers raise a review. They are recorded either way. |
| `TAMPER_FLAG_LEVEL` | `clear` | The weakest model answer that raises a review. |
| `GEMINI_TAMPER_MODEL` | `gemini-3.1-flash-lite` | The model asked. |
| `TAMPER_THINKING` | `minimal` | Thinking level (3.x) or budget (2.5). |
| `PRICE_TAMPER_INPUT_PER_M`, `PRICE_TAMPER_OUTPUT_PER_M` | `0.25`, `1.50` | The model's rates, for the cost columns. |
