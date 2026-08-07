# Vision probe: what the live runs actually taught us

Findings from putting the `docs/image_fields.md` questionnaire through the real
ingest API, rather than through a script. Everything below is measured. Where a
number is inferred rather than observed, it says so.

Runs this draws on:

| run | n | what it was |
|---|---|---|
| pass 1, discovery | 979 | free-form descriptions, `gemini-2.5-flash` |
| pass 2, batch | 100 | the closed questionnaire via `scripts/extract_fields.py` |
| model comparison | 5 x 3 | 2.5-flash vs 3.5-flash-lite vs 3.5-flash |
| **live ingest** | **50** | **`POST /api/v1/main/ingest`, all three billable calls** |

---

## 1. Cost, measured on 50 images through the real pipeline

Three billable calls per image. Splitting them was the point of the exercise.

| call | tokens/image | $/1000 images |
|---|---|---|
| `generateContent` input | 2,404 | $0.72 |
| `generateContent` output | 600 | $1.50 |
| `embedContent` on the image | 258 | $0.04 |
| `embedContent` on the answer | 134 | $0.02 |
| **total** | | **$2.28** |

**The two embeddings are 1% of the bill.** 96% is the vision call, and
two-thirds of that is output tokens. Any cost work belongs on output tokens;
nothing else moves the number.

Input is *flat at 2,404 on every image* — the prompt is fixed and the image is
resized onto a fixed grid, so file size does not affect it.

Two caveats on the figure:

* `PRICE_EMBED_PER_M` in `app/config.py` is $0.15, the retired
  `gemini-embedding-001` rate. `gemini-embedding-2` image embeds are $0.45/M.
  Correcting it moves the total by $0.006 per 1,000 — real, but not material,
  because embeddings are 1% of the bill. Worth fixing for honesty, not for money.
* The reported total was **$2.06/1000**, not $2.28. The gap is the next section.

---

## 2. The expensive failure: truncation

5 of 50 probes came back `finishReason=MAX_TOKENS` with unparseable JSON. They
were the most expensive calls in the run and the pipeline reported them as
**free**.

### What actually happens

Not "a long answer". At temperature 0 the decoder is pure greedy — always the
single highest-probability next token. When it is *unsure* what the next glyph
is, the highest-probability continuation is often "repeat what I just wrote",
and nothing at temperature 0 can break the cycle. It emits one fragment until
the ceiling stops it.

The only raw signature ever captured:

```
"SISCON TMT\nSISCON TMT\nSISCON TMT..."     -> 7,990 output tokens
"\n\n\n\n\n..."                             -> 7,990 output tokens
```

So the output is **not a long answer, it is a short one repeated**. That matters:
a repetition loop does not overshoot the cap slightly, it runs to whatever
ceiling exists. Raising the cap never helps. The cap only sets the *price of a
failure*.

### Why those five images

All five are dense in **non-Latin script** — Odia, Bengali, Devanagari — much of
it small, dim, rotated or mirrored.

| image | content |
|---|---|
| [SELFI_4036](https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_4036-1785314883-9545.png) | PANTHER TMT hoarding, Odia, toll-free number |
| [SELFI_4308](https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_4308-1784974951-4807.png) | street selfie, row of Devanagari shop signs behind |
| [SELFI_3172](https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_3172-1782913235-2568.png) | rotated 90°, Bengali/Odia poster, QR code |
| [SELFI_4297](https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_4297-1784544114-7045.png) | dim shop interior, painted Odia wall text, Dalmia banner |
| [SELFI_2761](https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_2761-1785406966-8747.png) | dense counter, certificates, price lists, mirrored "SOLAR" |

The correlation across the 45 that succeeded is total:

```
text_language:  (null) 24   english 15   mixed 4   hindi 2
zero Odia. zero Bengali. zero Telugu.
longest successful signboard_text: 146 chars
```

**Not one image needing a substantial non-Latin transcription is in the success
set.** Two mechanisms compound: those scripts tokenise at roughly one token per
character against four for Latin, so the transcription is longer before it even
starts going wrong; and glyph-level OCR confidence is lower, so the per-step
uncertainty that triggers the loop is present on nearly every token.

**This is a regional blind spot, not a random 10%.** Odisha and West Bengal are
not a marginal slice of this dealer network. Left alone, the pipeline returns no
scene data for that region while reporting the failures as costing nothing.

### The structural hole

`maxLength` on a string is enforced during constrained decoding — the model
physically cannot run past it. An **array with no `maxItems` has no such stop**.

```
brands_visible      items maxLength 60,  array maxItems NONE   <- the hole
materials_present   enum items,          array maxItems NONE
```

A loop emitting `"SISCON TMT"` as item after item is schema-legal at every step.
So is `["bricks","bricks","bricks",…]` — duplicates are valid JSON and each item
is in the allowed set.

Two things line up that did not before:

* the one captured runaway was a **brand**, i.e. `brands_visible`, not a signboard;
* the earlier bounding experiment scored `maxLength` alone at **3/5**, not 5/5,
  because bounding the strings closes six doors and leaves four arrays open.

Post-hoc trimming in `coerce()` does not help: it only runs after a *complete*
answer parses, which is exactly what a runaway prevents.

> Not proven for these five specifically. The API discards the response body on a
> parse failure and `failures.jsonl` keeps only the error string, so the
> `brands_visible` attribution is inference from the captured signature plus the
> 3/5 measurement. Capturing raw text on failure would settle it and costs nothing.

---

## 3. What was changed

### Every field bounded in the schema

Worst-case output is now arithmetic rather than hope. Latin math (4 chars/token)
gives 1,122 tokens; the honest figure assumes the whole transcription comes back
non-Latin at ~1 token/char:

```
before:  structure 512 tok + free text 2,439 tok = 2,952 tok   <- over a 2k cap
after:   structure 462 tok + free text 1,080 tok = 1,542 tok   <- 23% under
```

Bounds re-cut against observed usage across 145 real answers, each set just above
the observed p95 rather than at a round number:

| field | was | now | observed median / max |
|---|---|---|---|
| `brands_visible` | 15 items x 60 | **6 x 40** | 1 / 4 brands |
| `description` | 700 | **450** | 283 / 498 |
| `signboard_text` | 400 | **200** | 52 / 365 |
| `shop_name_text` | 120 | **60** | 18 / 39 |
| `watermark_text` | 120 | **60** | 28 / 30 |
| `timestamp_overlay_text` | 60 | **40** | 17 / 18 |
| all arrays | no `maxItems` | **`maxItems: 6`** | |

`focus_subject` was **dropped**: free text (so a loop surface), never used in the
embedded scene text, and duplicating `primary_subject` + `description`. 56 fields
became 55.

No field was dropped for "causing" the overrun — no single field causes it, the
loop does. One was dropped for redundancy; the rest were trimmed.

### Cap 10,000 → 2,000

Correctness is unaffected (see above); the price of a failure falls from **$0.025
to $0.005**. Worst case 1,542 leaves 23% headroom.

### Ladder 0.0 → 0.5, and no further

An answer that truncates is retried once at 0.5. Hotter recovers marginally more
(1.0 scored 5/5 against 0.5's 4/5) but the answers stop being reproducible, and
reproducibility is what makes rows comparable across a re-run. The temperature
that produced each row is written to `scenes.csv` as `answer_temperature`.

### Truncated answers are salvaged, not lost

If 0.5 still truncates, `salvage_json` recovers the complete fields from the
partial JSON by cutting back to the last top-level pair. Fields are written in
`propertyOrdering`, so an answer that died inside a transcription still has every
subject, material, people and lighting field correctly filled.

**Read `scene_truncated` before counting anything.** A nullable field that was
never written reads null, which is honest. A field that *forbids* null cannot —
`people_count` falls back to 0, indistinguishable from a genuine empty
photograph. That is precisely the presence bias the schema exists to remove, so a
partial row's unwritten fields must never be counted as observations.

### Failed probes are now billed

`costing.from_usage_metadata` + `GeminiAPIError.usage`. A discarded answer is
charged by Google whether or not we could parse it. Reporting it as free is how a
run costs more than double what its own total says.

---

## 4. Other findings from these runs

**Advertising was being read as inventory.** On a picture of a man at a desk
under JK Cement wall posters — no bags anywhere — two of three models set
`cement_bags_visible: true` and put `cement_bags` in `materials_present`. For a
dealer-visit corpus where nearly every wall carries a brand poster, this is
systematic. The prompt now states that a poster, banner, hoarding or printed
carton is signage, not stock. After the fix, 2 of 45 images claimed cement bags
against 15 for bricks.

**The privacy rule needed enforcing in code, not just in the prompt.** The prompt
forbids transcribing phone and GST numbers. On the *first* image of the live run
the model transcribed two phone numbers anyway. `scrub()` replaces them with
`[phone]` / `[gst]` while the `phone_number_visible` flag still records the fact.
4 of 45 rows needed it. An instruction is not an enforcement mechanism when the
output lands in a CSV, a vector store and a flat file.

**No model is worth upgrading to.** Across 5 images x 3 models: categorical
agreement 84.8%, and `gemini-3.5-flash` at 4.5x the price was the *most* frequent
outlier (9 of the 2-1 splits, against 7 and 5). Their failure modes differ rather
than rank: 2.5-flash and 3.5-flash-lite over-read advertising as stock, 3.5-flash
under-reads OCR (missed a full-frame hoarding and two toll-free numbers),
3.5-flash-lite fabricated a brand that was not present. `gemini-2.5-flash`
remains the choice.

**Temperature 0 is exactly reproducible.** Re-running 2.5-flash over 5 images
already answered gave 145/145 identical categorical values. Every cross-model
difference observed is real disagreement, not sampling noise.

**Corpus defects worth knowing.** 9 of 45 images stored `rotated_90ccw`, one
`upside_down` in an earlier sample; `mirrored_text_present` fired on 2 of 45. The
orientation problem is in the source data, not the reader.

---

## 5. Open

* **`maxItems` is unverified against the live API.** Gemini's Schema type
  documents `minItems`/`maxItems`; not confirmed that `gemini-2.5-flash` honours
  it rather than answering 400. One image settles it.
* **The 5 truncated images hold image vectors but no scene answers.** They need a
  re-probe under the new settings.
* **Raw text is not captured on a parse failure**, which is why the field
  attribution above is inference. Worth storing.
* **`PRICE_EMBED_PER_M` is 3x low** — $0.15 against $0.45. Immaterial to the
  total, wrong in the record.
* `docs/image_fields.md` still carries the pre-measurement projection of
  300-500 output tokens and $1.20-$1.60/1000. Measured: 600 median, $2.28/1000.
