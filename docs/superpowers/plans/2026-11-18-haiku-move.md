# Move model calls from Gemini to Claude Haiku 5.5: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** every `generateContent` call goes to `claude-haiku-5-5` through one
adapter under `GeminiHTTPClient.post`, priced at Claude's rates. Then a ₹3,000
stage run checks October's unchecked IHB photos.

**Architecture:** `GeminiHTTPClient.post(method, payload)` already carries every
model call. When `self.model` starts with `claude-`, it hands the Gemini-shaped
payload to `app/core/claude_adapter.py`. The adapter calls the Messages API with
the `anthropic` SDK and returns a Gemini-shaped body, so none of the nine
clients, and no prompt, changes. Embeddings stay on Gemini.

**Tech stack:** Python 3.14, pydantic-settings, httpx, `anthropic==2.10.0`,
Pillow, pytest (`venv/Scripts/python.exe -m pytest`), PostgreSQL (record DB).

**Spec:** `docs/superpowers/specs/2026-11-18-haiku-move-design.md`

**Reference implementation:** the bench harness that produced the 77/96 result,
`haiku_bench.py`, in the 2026-11-18 session scratchpad. Its `to_json_schema`,
`image_block`, `claude_post` and fence regex are what Tasks 2–3 port.

## Global Constraints

- Model id is exactly `claude-haiku-5-5`. No date suffix.
- Every Claude request sends `thinking: {"type": "disabled"}` and
  `output_config.effort: "low"`. Never adaptive thinking, never `temperature`,
  `top_p` or `top_k`.
- Embeddings stay `gemini-embedding-2` on Gemini. `embedContent` is never routed
  to Claude.
- No prompt text changes, in any client.
- Prices: `price_claude_input_per_m = 0.10`, `price_claude_output_per_m = 0.50`.
- Config-manager key: `py-image-analysis.v1.anthropicApiKey`. Env names:
  `ANTHROPIC_API_KEY` or `ANTHROPIC_KEY`.
- A `claude-*` model in use with a blank key: `Settings` refuses to construct,
  with a message naming `py-image-analysis.v1.anthropicApiKey`.
- Dependency: `anthropic==2.10.0` in `py-image-analysis/requirements.txt`.
- Commits: one line, conventional, no AI attribution, at most 72 characters.
  Commit on `dev`, `git push uzi-image-analysis dev` after each. Never touch
  `main`.
- The suite never calls a real API. Run it as three parallel thirds. A test that
  fails in a full run should be re-run alone before you blame your change: the
  shared Postgres makes the suite flaky.

## Review Focus

1. **Rate limits.** A Claude 429 or 529 must surface as `GeminiAPIError` with
   that status, so the queue's `RateLimited` wait applies. (Task 2,
   `test_status_errors_map_to_gemini_api_error`.)
2. **Truncated replies.** A reply cut off at `max_tokens` must come back as
   `finishReason == "MAX_TOKENS"`, so the vision client's truncation path still
   fires. (Task 2, `test_stop_reasons_map`.)
3. **Refusals.** A refusal with no text must come back as
   `finishReason == "SAFETY"` with an empty text part, not an exception. (Task 2,
   `test_stop_reasons_map`.)
4. **Images.** A JPEG labelled PNG, a PNG with alpha, and a CMYK JPEG must all
   reach Claude as a valid image block. (Task 2,
   `test_image_block_trusts_bytes_not_label`.)
5. **Mixed spend.** One verdict job sums calls from several steps. If one step is
   set back to Gemini, the job's `cost_usd` must still price each call at its own
   model's rate. (Task 4, `test_mixed_usage_prices_each_model`.)

---

### Task 1: Settings, key and dependency

**Files:**
- Modify: `py-image-analysis/app/config.py`: the model defaults at lines 47
  and 489, the prices near line 847, a new validator next to
  `_vector_store_is_configured` (line 1724)
- Modify: `py-image-analysis/app/core/config_manager.py` (`CONFIG_KEYS`)
- Modify: `py-image-analysis/setup/db_scripts/global_config.sql` (new row after
  the Gemini key)
- Modify: `py-image-analysis/app/core/judgement.py:146` (`judge_enabled`)
- Modify: `py-image-analysis/requirements.txt`
- Modify: `py-image-analysis/tests/conftest.py` (next to line 31)
- Test: `py-image-analysis/tests/test_anthropic_settings.py` (new),
  `py-image-analysis/tests/test_config_manager.py`

**Interfaces:**
- Produces:
  - `Settings.anthropic_api_key: str`, default `""`, aliases `ANTHROPIC_API_KEY`
    and `ANTHROPIC_KEY`;
  - `Settings.price_claude_input_per_m: float = 0.10`;
  - `Settings.price_claude_output_per_m: float = 0.50`;
  - `Settings.claude_image_max_px: int = 1024`;
  - `Settings.claude_models_in_use() -> list[str]`, the resolved model of every
    step that sends `generateContent`: vision, intake, upright, judge,
    same-building, forecast, stage-prompt and take-off. It also includes tamper
    when `tamper_check_enabled` is on. Blank values resolve through the existing
    fall-backs.
  - `app.core.claude_adapter.is_claude(model: str) -> bool` is defined in
    Task 2. This task uses a local `str(model).startswith("claude-")` check, so
    it doesn't depend on Task 2.

- [ ] **Step 1: Write the failing tests.**
  - `test_claude_model_without_key_refuses_to_start`: build `Settings` with
    `gemini_vision_model="claude-haiku-5-5"` and `anthropic_api_key=""`. Expect
    `pytest.raises(ValueError, match="py-image-analysis.v1.anthropicApiKey")`.
  - `test_claude_model_with_key_starts`: the same, with `anthropic_api_key="k"`.
    Assert `"claude-haiku-5-5" in s.claude_models_in_use()`.
  - `test_gemini_models_need_no_anthropic_key`: every step model set to
    `gemini-2.5-flash` and the key blank. Constructs without error.
  - `test_anthropic_key_env_alias`: with `ANTHROPIC_KEY=abc` set via
    `monkeypatch.setenv`, `Settings().anthropic_api_key == "abc"`.
  - `test_defaults_are_haiku`: `Settings().gemini_vision_model ==
    "claude-haiku-5-5"` and `Settings().gemini_upright_model ==
    "claude-haiku-5-5"`.
  - In `test_config_manager.py`: assert
    `CONFIG_KEYS["ANTHROPIC_API_KEY"] == "anthropicApiKey"`.
  - `test_judge_enabled_reads_the_judge_models_key`: `judge_enabled` is False
    when the judge model is `claude-*` and `anthropic_api_key` is blank. Build
    the settings with `model_construct` so the validator doesn't fire.

- [ ] **Step 2: Run them to verify they fail.**
  Run: `venv/Scripts/python.exe -m pytest tests/test_anthropic_settings.py tests/test_config_manager.py -q`
  Expected: FAIL (no field `anthropic_api_key`, key missing from `CONFIG_KEYS`).

- [ ] **Step 3: Implement.**
  - Add the fields with `Field("", validation_alias=AliasChoices("ANTHROPIC_API_KEY", "ANTHROPIC_KEY", "anthropic_api_key"))`.
  - Change the defaults `gemini_vision_model` and `gemini_upright_model` to
    `"claude-haiku-5-5"`.
  - Add the `claude_models_in_use()` method, and a
    `@model_validator(mode="after")` called `_anthropic_key_for_claude_models`.
    The validator raises `ValueError(f"... set the config-manager key py-image-analysis.v1.anthropicApiKey (env ANTHROPIC_API_KEY) ...")`.
  - Add `"ANTHROPIC_API_KEY": "anthropicApiKey"` to `CONFIG_KEYS`.
  - Add the SQL row exactly as the spec gives it.
  - In `judge_enabled`, the key it requires is `anthropic_api_key` for a
    `claude-*` judge model, else `gemini_api_key`.
  - Add `anthropic==2.10.0` to `requirements.txt` and install it into `venv`.
  - In `conftest.py`, add
    `os.environ.setdefault("ANTHROPIC_API_KEY", "test-anthropic-key-not-real")`.

- [ ] **Step 4: Run the tests to verify they pass.**
  Run: the same command as Step 2. Expected: PASS.

- [ ] **Step 5: Commit and push.**
  `git commit -m "feat(config): anthropic key, haiku defaults, refuse start without key"`

### Task 2: The adapter (translation, call, errors)

**Files:**
- Create: `py-image-analysis/app/core/claude_adapter.py`
- Test: `py-image-analysis/tests/test_claude_adapter.py`

**Interfaces:**
- Consumes: the Task 1 settings (`anthropic_api_key`, `claude_image_max_px`,
  `gemini_max_retries`, `gemini_timeout_seconds`).
- Produces:
  - `is_claude(model: str) -> bool`
  - `to_json_schema(schema: dict) -> dict`
  - `union_count(schema: dict) -> int`, the number of `anyOf` nodes after
    translation
  - `image_block(part: dict, max_px: int) -> dict`
  - `build_request(model: str, payload: dict, settings) -> dict`, the keyword
    arguments for `messages.create`
  - `to_gemini_body(message) -> dict`
  - `async generate(model: str, payload: dict, settings, client=None) -> dict`
  - module constant `MAX_UNIONS = 16`
  - module function `get_client(settings) -> anthropic.AsyncAnthropic`, cached;
    its retries are `gemini_max_retries` and its timeout `gemini_timeout_seconds`

- [ ] **Step 1: Write the failing tests.** No network: `generate` gets a fake
  client whose `messages.create` returns a `SimpleNamespace` message, or raises.
  - `test_schema_nullable_becomes_anyof`:
    - in: `{"type": "OBJECT", "properties": {"a": {"type": "STRING", "enum": ["x"], "nullable": True}}, "required": ["a"], "propertyOrdering": ["a"]}`;
    - out: `{"type": "object", "properties": {"a": {"anyOf": [{"type": "string", "enum": ["x"]}, {"type": "null"}]}}, "required": ["a"], "additionalProperties": False}`.
  - `test_schema_drops_gemini_keywords`: `maxItems`, `maxLength`,
    `propertyOrdering` are absent anywhere in the output.
  - `test_request_has_no_thinking_no_temperature`: `build_request` on a payload
    with `generationConfig.temperature = 0` and `thinkingConfig`. The result has
    `thinking == {"type": "disabled"}`, `output_config["effort"] == "low"`, and
    no key `temperature`.
  - `test_max_tokens_scaled`: `maxOutputTokens = 1000` gives `max_tokens == 1500`.
    `maxOutputTokens = 50` gives `256`.
  - `test_over_16_unions_falls_back_to_plain_json`: a schema with 20 nullable
    properties. There is no `format` in `output_config`, and the last content
    block is the text "Answer with the JSON object only, no prose and no code
    fence."
  - `test_image_block_trusts_bytes_not_label` (Review Focus 4): a real JPEG
    labelled `image/png` gives `media_type == "image/jpeg"`. A 2000×1500 RGBA
    PNG gives a JPEG with long edge 1024. A CMYK JPEG gives a valid JPEG in RGB.
  - `test_stop_reasons_map` (Review Focus 2 and 3):
    - `end_turn` gives `"STOP"`;
    - `max_tokens` gives `"MAX_TOKENS"`;
    - `refusal` with no text block gives `"SAFETY"` and text `""`.
  - `test_body_shape_and_usage`: `to_gemini_body` gives
    `candidates[0].content.parts[0].text`. Its `usageMetadata` has
    `promptTokenCount` (input + cache read + cache creation),
    `candidatesTokenCount` (output), `thoughtsTokenCount == 0`, and
    `provider == "anthropic"`.
  - `test_fences_stripped_for_json`: text "```json\n{\"a\":1}\n```" with
    `responseMimeType == "application/json"` comes back as `{"a":1}`.
  - `test_status_errors_map_to_gemini_api_error` (Review Focus 1): the fake
    raises `anthropic.RateLimitError` (429) and an overloaded 529, and `generate`
    raises `GeminiAPIError` with `.status_code` 429 and 529. An
    `APIConnectionError` gives a `GeminiAPIError` with no status.
  - `test_system_instruction_becomes_system`.

- [ ] **Step 2: Run them to verify they fail.**
  Run: `venv/Scripts/python.exe -m pytest tests/test_claude_adapter.py -q`
  Expected: FAIL (`ModuleNotFoundError: app.core.claude_adapter`).

- [ ] **Step 3: Implement `claude_adapter.py`.**
  - Port the bench's `to_json_schema`, `image_block` and `claude_post` split into
    the functions above.
  - `image_block` opens the image with `ImageFile.LOAD_TRUNCATED_IMAGES = True`
    scoped locally, then sniffs `im.format`. It re-encodes RGB JPEG quality 90
    when the long edge is over `max_px` or the format isn't JPEG, PNG, WebP or
    GIF. Also when the mode isn't RGB or L, and when a PNG has alpha.
  - Fence regex: `^\s*```(?:json)?\s*|\s*```\s*$`.
  - Errors: catch `anthropic.APIStatusError` and raise `GeminiAPIError(...,
    status_code=exc.status_code)` with `from None`. The message must never
    include the key.

- [ ] **Step 4: Run the tests to verify they pass.**
  Run: the same command as Step 2. Expected: PASS.

- [ ] **Step 5: Commit and push.**
  `git commit -m "feat(claude): adapter from Gemini payloads to the Messages API"`

### Task 3: Route `claude-*` through the adapter, and meter it

**Files:**
- Modify: `py-image-analysis/app/core/gemini_client.py:114-166` (`post`)
- Modify: `py-image-analysis/app/core/spend_meter.py:34-48` (`price_call`)
- Test: `py-image-analysis/tests/test_gemini_client.py`,
  `py-image-analysis/tests/test_spend_meter.py`

**Interfaces:**
- Consumes: `claude_adapter.generate`, `claude_adapter.is_claude` (Task 2).
- Produces: the unchanged signature `GeminiHTTPClient.post(method, payload) ->
  dict`. For a `claude-*` model it returns the adapter's Gemini-shaped body.
  `spend_meter.price_call` prices `claude-*` models at Claude rates.

- [ ] **Step 1: Write the failing tests.**
  - `test_claude_model_goes_to_adapter`:
    - monkeypatch `claude_adapter.generate` to record its arguments and return a
      body;
    - a `GeminiHTTPClient("claude-haiku-5-5")`'s `post("generateContent", p)`
      returns that body and never touches `self.client.post` (httpx).
  - `test_claude_embed_is_refused`: `post("embedContent", p)` on a `claude-*`
    client raises `GeminiAPIError`. Embeddings never go to Claude.
  - `test_gemini_model_unchanged`: a `gemini-2.5-flash` client still calls httpx
    (the existing fake).
  - `test_price_call_claude`: `price_call(settings, "claude-haiku-5-5",
    "generateContent", {"promptTokenCount": 1_000_000, "candidatesTokenCount":
    1_000_000})["usd"] == pytest.approx(0.60)`.
  - `test_price_call_gemini_unchanged`: the same tokens on `gemini-2.5-flash`
    give `2.80`.

- [ ] **Step 2: Run them to verify they fail.**
  Run: `venv/Scripts/python.exe -m pytest tests/test_gemini_client.py tests/test_spend_meter.py -q`
  Expected: the new tests FAIL.

- [ ] **Step 3: Implement.**
  - At the top of `post`: if `is_claude(self.model)`:
    - a method other than `generateContent` raises `GeminiAPIError`;
    - otherwise `body = await claude_adapter.generate(self.model, payload,
      self.settings)`, then `spend_meter.record_call(...)`, then `return body`.
  - `price_call` picks the Claude rates for `is_claude(model)`.

- [ ] **Step 4: Run the tests to verify they pass.**
  Run: the same command as Step 2. Expected: PASS.

- [ ] **Step 5: Commit and push.**
  `git commit -m "feat(claude): route claude models through the adapter"`

### Task 4: Price spend by the model that made it

**Files:**
- Modify: `py-image-analysis/app/core/costing.py`:
  - `Usage`: new fields, `total_tokens`, `__add__`, `cost_usd`, `to_dict`;
  - `from_scene`, `from_usage_metadata`;
  - new `usage_for`.
- Modify the constructors from real calls, so they go through `usage_for` or
  `from_usage_metadata`:
  - `app/core/intake_gate.py:187,220`
  - `app/core/same_building.py:102`
  - `app/core/stage_prompt_writer.py:211`
- Modify the estimates, so they price with the step's model:
  - `app/core/budget.py:47,122`
  - `app/core/judgement.py:1828`
  - `app/api/v1/endpoints/takeoff.py:65`
- Modify `app/models/schemas.py` (`UsageReport`: add the two fields), and the
  hand-written sums at `app/api/v1/endpoints/images.py:40` and
  `app/api/v1/main_api.py:196,220`.
- Test: `py-image-analysis/tests/test_costing.py`

**Interfaces:**
- Consumes: `is_claude` (Task 2), and the Task 1 price settings.
- Produces:
  - `Usage.claude_input_tokens: int = 0` and `Usage.claude_output_tokens: int = 0`.
    Output includes any thought tokens, which are always 0 here.
  - `costing.usage_for(model: str, prompt_tokens: int, output_tokens: int,
    thought_tokens: int = 0, estimated: bool = False) -> Usage`. It fills the
    Claude fields for `claude-*` and the vision fields otherwise.
  - `from_usage_metadata(usage)` fills the Claude fields when
    `usage.get("provider") == "anthropic"`.
  - `from_scene(scene)` fills them when `is_claude(scene.model)`.
  - `UsageReport.claude_input_tokens`, `UsageReport.claude_output_tokens`.

- [ ] **Step 1: Write the failing tests.**
  - `test_usage_for_claude`:
    `usage_for("claude-haiku-5-5", 1_000_000, 1_000_000).cost_usd(s) ==
    pytest.approx(0.60)`, and its `vision_input_tokens == 0`.
  - `test_usage_for_gemini`: the same tokens on `gemini-2.5-flash` give `2.80`.
  - `test_mixed_usage_prices_each_model` (Review Focus 5):
    `(usage_for("claude-haiku-5-5", 1e6, 0) + usage_for("gemini-2.5-flash", 1e6, 0)).cost_usd(s) == pytest.approx(0.40)`.
  - `test_from_usage_metadata_reads_provider`: with
    `{"promptTokenCount": 10, "candidatesTokenCount": 2, "provider": "anthropic"}`,
    `claude_input_tokens == 10` and `vision_input_tokens == 0`.
  - `test_from_scene_reads_model`: a scene with `model="claude-haiku-5-5"`
    lands in the Claude fields.
  - `test_to_dict_has_claude_fields`.

- [ ] **Step 2: Run them to verify they fail.**
  Run: `venv/Scripts/python.exe -m pytest tests/test_costing.py -q`
  Expected: the new tests FAIL.

- [ ] **Step 3: Implement.**
  - Add the fields and `usage_for`. Make the two readers model-aware.
  - Replace each listed constructor with `usage_for(<that call's model>, ...)`.
    The model is on the answer, client or settings each site already holds.
  - The estimates take the model of the step they estimate. For example,
    `worst_case_cost` uses the resolved judge model, so the per-upload ceiling
    stops over-reserving at Gemini prices.
  - Add the two fields to `UsageReport` and to both hand-written sums.

- [ ] **Step 4: Run the tests to verify they pass.**
  Run: the same command as Step 2, then the three thirds of the full suite.
  Expected: PASS. No existing cost assertion should change: they use Gemini
  models or explicit vision tokens.

- [ ] **Step 5: Commit and push.**
  `git commit -m "feat(costing): price each call at its own model's rates"`

### Task 5: Screens that re-price stored token totals

**Files:**
- Modify: `py-image-analysis/app/services/embedding_service.py`:
  `scene_usage_totals` returns the token sums split by
  `vision_model LIKE 'claude-%'`.
- Modify: `py-image-analysis/app/api/v1/main_api.py:2881-2910` (Corpus screen
  cost lines).
- Modify: `py-image-analysis/app/core/cost_report.py:108-135` (`_stage_rows`)
  and the rate table at line 281.
- Test: `py-image-analysis/tests/test_cost_report.py` (new or existing),
  `py-image-analysis/tests/test_corpus_screen.py` (whichever file already
  covers `/corpus` stats; search `scene_usage_totals` in `tests/`).

**Interfaces:**
- Consumes: `Usage.claude_*` (Task 4).
- Produces: `scene_usage_totals()`, which gains `claude_input_tokens` and
  `claude_output_tokens` keys. The Gemini keys now count only non-Claude rows.

- [ ] **Step 1: Write the failing tests.**
  - `test_stage_rows_price_claude_apart`: a `Usage` with
    `claude_input_tokens=1e6` and `vision_input_tokens=1e6` gives rows
    including "Claude input" at `$0.10` and "Vision input" at `$0.30`.
  - The corpus-screen test: given fake totals with Claude tokens, the response's
    cost mix contains a "Claude input" and a "Claude output" line, and `spend`
    equals the sum of the lines.

- [ ] **Step 2: Run them to verify they fail.**

- [ ] **Step 3: Implement.** Add the two Claude lines next to the vision lines
  in both places. The SQL sums `vision_input_tokens` etc. with
  `FILTER (WHERE vision_model LIKE 'claude-%')`, and the complement for the
  Gemini keys.

- [ ] **Step 4: Run the tests to verify they pass.**

- [ ] **Step 5: Commit and push.**
  `git commit -m "feat(costing): show claude spend apart on corpus and report"`

### Task 6: Upright answers through a schema

**Files:**
- Modify: `py-image-analysis/app/core/upright.py:144-153` (payload)
- Test: `py-image-analysis/tests/test_upright.py`

**Interfaces:**
- Produces: the upright payload carries `generationConfig.responseSchema =
  {"type": "OBJECT", "properties": {"upright": {"type": "STRING", "enum": ["A",
  "B", "C", "D"]}}, "required": ["upright"]}`. `_letter` is unchanged.

- [ ] **Step 1: Write the failing test** `test_payload_has_upright_schema`. Capture
  the payload with a fake `post`, and assert the schema above is in it.

- [ ] **Step 2: Run it to verify it fails.**
  Run: `venv/Scripts/python.exe -m pytest tests/test_upright.py -q`

- [ ] **Step 3: Implement.** Add `responseSchema` to `generationConfig`. Leave
  `temperature` and `thinkingConfig`: the adapter drops them for Claude, and
  Gemini still uses them.

- [ ] **Step 4: Run the tests to verify they pass.** Expected: PASS.

- [ ] **Step 5: Commit and push.**
  `git commit -m "feat(upright): ask for the letter through a schema"`

### Task 7: The October run tooling

**Files:**
- Create: `py-image-analysis/scripts/run_unchecked.py`
- Test: `py-image-analysis/tests/test_run_unchecked.py`

**Interfaces:**
- Consumes:
  - `visit_db.new_since(position, batch)`;
  - `db.dealers_of_kind(ids, kind)`, and `db.office_visits(rows)` when
    `settings.pipeline_skip_office_visits` is on;
  - `job_store.add(...)`, in the feeder's `queue_visit` shape, with
    `meta["run"] = run_id` and `meta["source"] = "run"`;
  - `job_store.pending_for`.
- Produces: the CLI
  `python scripts/run_unchecked.py --since 2026-10-01 --run oct-2026-haiku --budget-inr 3000 --batch 200 [--dry-run]`.
  - Pure helpers:
    - `is_unchecked(link: str, intake_links: set, pipeline_state: dict[str, str|None]) -> bool`
    - `fence_action(spent_inr: float, budget_inr: float, waiting: int, batch: int) -> str`,
      which returns one of `"top_up"`, `"wait"` or `"stop"`
  - `run_spend_inr(db, run_id) -> float`: the sum of `cost_usd` over
    `pipeline_jobs` whose `meta` has `run = run_id`, × `INR_PER_USD` (88.0).

- [ ] **Step 1: Write the failing tests.**
  - `test_unchecked_rules`:
    - a link with an `image_intake` row → False;
    - a link whose image is in state `corpus` → True;
    - a link with no image at all → True;
    - a link whose image is in state `staged`, `held`, `in_review`, `closed`,
      `cleared` or `rejected_local` → False.
  - `test_fence`:
    - `fence_action(100, 3000, 0, 200) == "top_up"`;
    - `fence_action(100, 3000, 150, 200) == "wait"`;
    - `fence_action(2950, 3000, 10, 200) == "stop"`. The threshold is
      `budget - 50`.

- [ ] **Step 2: Run them to verify they fail.**
  Run: `venv/Scripts/python.exe -m pytest tests/test_run_unchecked.py -q`

- [ ] **Step 3: Implement.**
  - The script walks `new_since` from the first `dh_id` on or after `--since`,
    oldest first. It keeps IHB, non-office visits with a link that pass
    `is_unchecked` and have no pending intake job.
  - It loops every 60 s:
    - `"top_up"` adds up to `--batch` intake jobs;
    - `"wait"` sleeps;
    - `"stop"` deletes only this run's `waiting` **intake** jobs (SQL on
      `pipeline_jobs` with `step = 'intake' AND state = 'waiting'` and
      `meta->>'run' = run_id`), prints the final spend, and exits.
  - Also exit when no unchecked visits remain and nothing of the run is waiting.
  - `--dry-run` only counts.
  - The script never touches the feeder switch, the queue switches or the daily
    caps.

- [ ] **Step 4: Run the tests to verify they pass.** Expected: PASS.

- [ ] **Step 5: Commit and push.**
  `git commit -m "feat(scripts): capped run over unchecked visits since a date"`

### Task 8: Verify, hand over, run

- [ ] **Step 1: Full suite.** Run it in three parallel thirds. Expected: all pass,
  or only the known Postgres flakes, each confirmed to pass when re-run alone.
  Record the numbers.

- [ ] **Step 2: Local live check.** This sends one real photo to Haiku, about
  $0.002, with stage `.env` values.
  - Run the intake, probe, upright, same-building and judge clients once each on
    a stored stage photo, through `GeminiHTTPClient`.
  - Confirm each parses, and that the meter priced each at Claude rates.

- [ ] **Step 3: Hand over to Soumya.**
  - Soumya sets `py-image-analysis.v1.anthropicApiKey` in stage's
    config-manager, then deploys `dev` to stage.
  - Stop here until Soumya says it's deployed.

- [ ] **Step 4: Stage smoke.**
  - `run_unchecked.py --since 2026-10-01 --run oct-2026-haiku-smoke --budget-inr 50 --batch 20`.
  - Every one of the 20 must reach a final state. Corpus photos must gain an
    `image_intake` row and a questionnaire, without a second embed.
  - Mean `cost_usd` should be near $0.0016 at intake and $0.0067 at verdict.
  - Report this to Soumya before the main run.

- [ ] **Step 5: The run.** `run_unchecked.py --since 2026-10-01 --run oct-2026-haiku --budget-inr 3000 --batch 200`, in the background.
  - Report progress on request.
  - At the end, report: photos checked, ₹ spent, outcomes (cleared, flagged,
    refused), and anything that failed.

- [ ] **Step 6: Prod before 2026-12-01, only when Soumya asks.**
  - Soumya sets the same key in prod's config-manager first.
  - The release is cut the usual way: dev minus `agent/`, `design/` and `docs/`,
    keeping `docs/postman`, committed on `main` as "Release vX", then `v1.0.0`
    fast-forwarded.
  - Soumya deploys.
