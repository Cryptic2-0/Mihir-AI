# Move the pipeline's model calls from Gemini to Claude Haiku 5.5

Date: 2026-11-18 · Branch: `dev` · Owner: Soumya Sarkar

## Why

Gemini 2.5 Flash, which every questionnaire, check and judgement call uses, is
retired on 2026-12-01. Claude Haiku 5.5 was benched against it on stage data on
2026-11-18 (read-only, $3.21):

- Fraud verdict against head-office rulings (96 uploads, Haiku writing the
  questionnaires, the building check and the judgement): Haiku 77/96 correct,
  Gemini 70/96. Real fraud caught 15 vs 14 of 18; honest uploads wrongly flagged
  16 vs 22 of 78.
- Cost per photo through intake and verdict: about ₹0.73 on Haiku, against
  ₹2.08 measured on stage for Gemini (about 64% less across stage's mix).

## Goals

- Every `generateContent` call goes to `claude-haiku-5-5`: the intake check, the
  59-field questionnaire (uploads and candidate reads), upright, the
  same-building check and the judge. The forecast, stage-prompt writer and
  take-off follow the vision model as they do today.
- Each step's model stays a setting, so one step can go back to Gemini by
  changing a value, not code.
- Spend is recorded at Claude's prices.

## Non-goals and anti-goals

- **Embeddings stay on Gemini** (`gemini-embedding-2`). Claude has no embedding
  model, and all ~113k stored vectors are Gemini vectors.
- **Thinking stays off** on every Claude call (Soumya, 2026-11-18). No
  `adaptive` thinking anywhere.
- **No prompt edits.** The judge prompt is load-bearing (memory: any "this is not
  fraud" rule drops duplicate detection). The prompts go to Claude unchanged.
- The AI-image tamper check stays parked and untouched.
- No change to the rules, the queues, the feeder, or the console.

## Approaches considered

1. **One adapter under the shared transport (chosen).** All nine model clients
   already call `GeminiHTTPClient.post(method, payload)`. `post` sends any model
   named `claude-*` to the Messages API through a translator, and returns a body
   in Gemini's shape. No client changes, no prompt changes. The bench already ran
   the whole pipeline this way.
2. **A native Claude client per step.** Cleaner types, but nine rewrites of
   working code to reach the same requests. It also has more places to drift
   from what was benched.
3. **Raw HTTP to the Messages API.** Rejected: the official `anthropic` SDK
   handles retries, typed errors and headers.

## The adapter (`app/core/claude_adapter.py`)

Port it from the bench harness (`haiku_bench.py`, the session scratchpad of
2026-11-18). The bench's translator is the reference: parts are sent in the order
the payload gives them, the "JSON only" line is appended as the last text block,
and code fences are stripped with `^\s*```(?:json)?\s*|\s*```\s*$`. What the bench
showed must be true, as rules:

- **Request.** `systemInstruction` becomes `system`. `contents[].parts` become
  `messages`: text stays text, and `inlineData` becomes a base64 image block.
- **Image type comes from the bytes**, never the label. Stage files JPEGs
  labelled `image/png`; Gemini ignores the mismatch, and Claude returns a 400.
- **Shrink images** to a 1024 px long edge (new setting, `CLAUDE_IMAGE_MAX_PX`)
  and re-encode as JPEG when larger, or when the format isn't JPEG, PNG, WebP or
  GIF. Claude bills images by size, so this keeps image tokens at about 1,000.
- **Schema.** `responseSchema` becomes `output_config.format` (`json_schema`):
  - types lower-cased, objects get `additionalProperties: false`;
  - `nullable` becomes `anyOf [x, null]`;
  - Gemini-only keywords (`propertyOrdering`, `maxItems`, `maxLength`, ...) are
    dropped.
- **Over Claude's limit of 16 nullable fields** (the questionnaire has 20), no
  format is sent. Instead "Answer with the JSON object only" is appended, and
  code fences are stripped from the reply. The bench saw 0 invalid answers in 120.
- **Thinking and sampling.** `thinking: {type: "disabled"}` and
  `output_config.effort: "low"` always. `temperature` is never sent: Haiku 5.5
  returns a 400 on it. A retry ladder therefore re-asks the same question, which
  is harmless.
- **Output cap.** `max_tokens` is `maxOutputTokens × 1.5` with a floor of 256,
  because Claude's tokenizer counts more tokens for the same text.
- **Reply.** It comes back in Gemini's shape:
  - `candidates[0].content.parts[0].text`;
  - `finishReason`: end_turn → `STOP`, max_tokens → `MAX_TOKENS`,
    refusal → `SAFETY`;
  - `usageMetadata` (`promptTokenCount`, `candidatesTokenCount`,
    `thoughtsTokenCount: 0`).
- **Errors** become `GeminiAPIError` with the HTTP status, so the existing 429
  and retry handling keeps working. The SDK's own retries are capped to match
  `GEMINI_MAX_RETRIES`.

## Other changes

- **Upright** gets a one-field `responseSchema`: `upright`, one of A/B/C/D. With
  JSON mode and no schema, Haiku answers in prose. The schema is harmless on
  Gemini.
- **Settings.**
  - `anthropic_api_key`, read from `ANTHROPIC_API_KEY` or `ANTHROPIC_KEY` (the
    local `.env` already has the latter). Optional, unlike the Gemini key.
  - Config-manager key `anthropicApiKey`, added in both `config_manager.py` and
    `setup/db_scripts/global_config.sql`.
  - `GEMINI_VISION_MODEL` and `GEMINI_UPRIGHT_MODEL` defaults change to
    `claude-haiku-5-5`. The others follow the vision model, as now. The names
    keep their `GEMINI_` prefix: renaming touches far more than it gains.
- **Prices.** New settings `price_claude_input_per_m` = 0.10 and
  `price_claude_output_per_m` = 0.50 (prompts up to 100k tokens). `spend_meter`
  and `costing` price a call by the model that made it:
  - `claude-*` → Claude prices;
  - otherwise the Gemini vision prices, as today;
  - embeddings stay on `price_embed_per_m`.

  `Usage` doesn't know its model, and one job sums several calls. So `Usage`
  gains separate Claude token counters, filled when a body came through the
  adapter (it marks `usageMetadata` with `"provider": "anthropic"`). New spend
  (`pipeline_jobs.cost_usd`, the spend meter, the per-upload ceiling) is then
  right. Screens that re-price stored token totals (the Corpus screen,
  `cost_report.py`) read the model already stored on each row: `vision_model`,
  `intake_model` and `judge_model`. The screens' layout doesn't change.
  *(Builder's call, accepted.)*
- **Stored Gemini questionnaires stay.** In production the judge will read a
  Haiku-written upload questionnaire beside Gemini-written stored ones. The bench
  measured both:
  - stored Gemini questionnaires with a Haiku judge: 80/96;
  - all Haiku: 77/96.

  So nothing is re-read or invalidated.
- **A missing key stops the server from starting** (Soumya, 2026-11-18). If
  any step's model is `claude-*` and `anthropic_api_key` is blank, `Settings`
  refuses to construct, with a message naming the config-manager key
  `py-image-analysis.v1.anthropicApiKey`. This is the same contract as the Gemini
  key: no fallback to Gemini. `judge_enabled` checks the key of the provider the
  judge's model needs.
- **The key's row** in `setup/db_scripts/global_config.sql`, blank like the
  Gemini key's:
  `('py-image-analysis.v1.anthropicApiKey', @group_id, '', '', 'Anthropic API key (Claude Haiku: every questionnaire, check and judgement)', 1, NOW(), NOW())`.
- **Dependency.** `anthropic` pinned to 2.10.0 in `requirements.txt` (the version
  the bench ran).

## Tests

The suite never calls a real API (`tests/conftest.py` fakes). New unit tests on
the adapter use a fake SDK client and cover:

- schema translation, including nullable to `anyOf` and the over-16 fallback;
- image type from the bytes, and the shrink;
- the response shape, the stop-reason mapping, and errors to `GeminiAPIError`;
- spend priced per model.

Also: upright parses the new schema's answer. Run the suite in three parallel
thirds, as usual.

## Rollout and the ₹3,000 run

1. Built and tested on `dev`, pushed.
2. Soumya sets `py-image-analysis.v1.anthropicApiKey` in stage's config-manager
   **before** deploying. Without it the new build refuses to start. Then Soumya
   deploys to stage.
3. Smoke on stage with 20 photos. Every step answers, and `pipeline_jobs` costs
   are near the projection (intake ≈ $0.0016, verdict ≈ $0.0067).
4. **The run** (Soumya, 2026-11-18: "unchecked" includes the vector-only
   backfill):
   - **Which photos:** every IHB visit photo filed from 2026-10-01 onwards that
     has no intake or verdict result. That is a photo whose `image_pipeline`
     state is `corpus` or missing, and which has no `image_intake` row.
     - Photos already through intake or verdict are skipped, including the
       2026-10-26 and 10-27 runs.
     - A new script mode is needed: `refill_last_uploads.py` skips everything
       `url_record` knows, which is the whole backfill.
   - **Order:** oldest first, one intake job per visit, in the feeder's shape,
     tagged `meta.run=oct-2026-haiku`.
   - **Batches:** about 200 photos at a time, topped up as the queue drains, so
     no more is waiting than the money can pay for.
5. **The ₹3,000 fence.**
   - **The watcher:** a script outside the API. Every minute it sums the
     `cost_usd` of every job tagged with the run (intake, and the verdict and
     stage jobs that carry the tag on).
   - **At ₹2,950:** it stops topping up and withdraws only the run's waiting
     **intake** jobs. A photo already past intake finishes its verdict, so none
     is left half-checked. The overshoot is at most one batch of verdicts
     (≈ ₹0.59 each), and in practice a few tens of rupees.
   - **What it counts:** only the run's spend; the feeder's spend is not counted.
     The feeder switch is not touched, and the per-step daily caps stay as a
     second fence. *(Builder's call, accepted.)*
6. **Prod before 2026-12-01** (Soumya, 2026-11-18). After the stage run:
   - Soumya sets the same key in prod's config-manager;
   - a release is cut to `main`/`v1.0.0` the usual way;
   - Soumya deploys.

   Gemini 2.5 Flash shuts down on 1 Dec, so prod has to move by then.
7. **The search screens stay as they are** (Soumya, 2026-11-18). Console search,
   the CRMIT look-alikes and /compare keep showing refused or flagged photos. The
   ruled-out filter stays on the fraud check's candidate list only.

## Known weaknesses carried into the move

- **Construction stage in the questionnaire.** On 24 hand-graded photos, Haiku
  named the stage correctly 9 times to Gemini's 15. It calls a slab still on its
  props "structural frame", and leaves the storey count blank where Gemini wrote 0.
  Per-floor stage readings will be weaker until the prompt is tuned.
- **"No building work" false flags:** 6 against 1 in 78 honest uploads, from
  Haiku's stricter reading of "construction present".
- **Upright:** 90% against 94% (thinking off).
- **Intake refuses more close-ups.** Accepted: staff can challenge or re-upload.

## Left to the builder

The adapter's internal layout, test fixture names, and how the watcher reads its
tagged spend. That's either `pipeline_jobs.meta`, or the subjects it queued.
