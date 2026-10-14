# Verdict Rules Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the hard-coded verdict logic with a versioned rule engine over named facts, editable from the console, and prove on real photos that it catches tampering, re-upload elsewhere and invalid same-area uploads.

**Architecture:** Facts are computed in code from the candidate set, the questionnaire, the tamper row and the judge's answer. Rules are JSON conditions over those facts, evaluated generically; the worst outcome wins and every fired rule is recorded. The existing settle step and the existing strike and raise sentences stay as the effects of the built-in rules, driven by the rule set.

**Tech Stack:** Python 3 / FastAPI / PostgreSQL (`RecordDatabase`), React + Vite console, pytest, vitest.

**Spec:** `docs/superpowers/specs/2026-10-13-verdict-rules-design.md`

## Global Constraints

- Work on branch `feat/verdict-rules`; push to the `uzi-image-analysis` remote after each commit; never push `main`.
- Commit messages: one line, conventional style, at most 72 characters, no AI attribution.
- The judge's prompt (`verdict_model.PROMPT_HEADER`, `ASKED_FIELDS`) is not changed.
- Under the starting rule set, `tests/test_judgement.py` and `tests/test_near_copy.py` pass unchanged.
- Every new store is blocked in `tests/conftest.py::no_live_clients`, like the others.
- All commands run from `py-image-analysis/` with `venv/Scripts/python.exe`.
- Paid runs: only Task 7, capped at ₹140 (about $1.59), with the running total printed.
- GPS and location are out of scope and are not mentioned in any screen or note.

## Review Focus

- **A flagging rule with no conditions** would fire on every photo. Validation refuses it (Task 1).
- **A condition naming an unknown fact, or a value of the wrong kind,** is refused at publish, never at verdict time (Task 1, Task 6).
- **`judge_reused` edited to drop its similarity bar or its account condition:** the judge's call is then accepted without that guard, and nothing crashes (Task 4).
- **The rule store unreadable at verdict time:** the starting rule set is used and the verdict's gaps say so (Task 3, Task 4).
- **Every copy rule switched off while an identical file is among the candidates:** nothing settles, the judge is asked, and the verdict comes from the remaining rules (Task 4).

---

### Task 1: Rule model and evaluation

**Files:**
- Create: `app/core/verdict_rules.py`
- Test: `tests/test_verdict_rules.py`

**Interfaces:**
- Produces:
  - `FACTS: Dict[str, Dict]` — name → `{"kind": "flag"|"number"|"choice", "label": str, "choices": [...]}` for every fact in the spec's table.
  - `OPERATORS: Dict[str, Tuple[str, ...]]` — operator → the fact kinds it applies to. `is`, `is_not`: flag, choice. `at_least`, `at_most`, `below`, `above`: number. `one_of`: choice.
  - `OUTCOMES = ("fraud", "suspected", "judge", "note")`, `FAMILIES = ("reupload", "tampering", "same_area", "judge", "note")`.
  - `STARTING_RULE_SET: Dict` — `{"rules": [...], "settings": {"no_progress_days": 60, "no_progress_visits": 3}}` with the eleven rules of the spec, ids and bars exactly as written there.
  - `validate(rule_set: Dict) -> List[str]` — problems in plain sentences; empty means valid.
  - `evaluate(rule_set: Dict, facts: Dict[str, Any]) -> List[Dict]` — fired rules in rule order, each `{"id", "name", "family", "outcome", "kind", "reason", "settles"}`; `outcome` `judge` is resolved to the fact `judge_verdict`, and the rule does not fire unless that is `fraud` or `suspected`.
  - `worst(fired: List[Dict]) -> str` — `fraud`, `suspected` or `""`.
  - `rule(rule_set, rule_id) -> Optional[Dict]`, `bar(rule_set, rule_id, fact, default) -> Any` — the value of that rule's condition on `fact`, or `default` when the rule or condition is absent or the rule is off.
  - `has_condition(rule_set, rule_id, fact) -> bool`.

- [ ] **Step 1: Write the failing tests** in `tests/test_verdict_rules.py`:
  - `test_the_starting_rule_set_is_valid` — `validate(STARTING_RULE_SET) == []` and its ids equal the spec's eleven, in order.
  - `test_a_number_condition_never_holds_on_an_empty_number` — `different_building` does not fire when `own_best_similarity` is `None`.
  - `test_the_worst_outcome_wins_and_every_fired_rule_is_kept` — facts that fire `ai_picture_shape` and `same_file_other_account` give `worst == "fraud"` and both ids in `evaluate`.
  - `test_a_judge_rule_takes_the_judges_word_and_needs_one` — `judge_other` gives `suspected` when `judge_verdict == "suspected"`, and does not fire for `no_evidence`.
  - `test_a_switched_off_rule_does_not_fire`.
  - `test_a_note_never_flags` — `nothing_to_compare` fires with `photos_compared == 0` and `worst == ""`.
  - `test_reason_fills_in_fact_values` — a rule with reason `"{own_best_similarity} alike"` renders `"0.41 alike"`.
  - `test_validate_refuses` (parametrised): unknown fact; operator not allowed for the fact's kind; value of the wrong kind; unknown outcome or family; duplicate id; a `fraud` or `suspected` rule with an empty `when`; a missing built-in id; settings that are not positive whole numbers.
  - `test_bar_reads_a_rules_number_and_falls_back` — `bar(STARTING_RULE_SET, "judge_reused", "judge_similarity", 0.0) == 0.90`; `0.0` once the rule is off or the condition removed.
- [ ] **Step 2: Run** `venv/Scripts/python.exe -m pytest tests/test_verdict_rules.py -q` — expect collection error (module missing).
- [ ] **Step 3: Implement** `app/core/verdict_rules.py`. Pure module, no I/O. Numbers in a reason render with two decimals; flags as yes/no.
- [ ] **Step 4: Run** the same command — expect all pass.
- [ ] **Step 5: Commit** `feat(verdict): rule model and evaluation over named facts`.

### Task 2: Facts

**Files:**
- Create: `app/core/verdict_facts.py`
- Test: `tests/test_verdict_facts.py`

**Interfaces:**
- Consumes: `judgement.Brief` (`.upload`, `.candidates` of `candidates.Candidate`), `scene_verdict.derive_dealer_match(upload_fields, others, similarity_bar=, scene_bar=) -> DealerMatch`, `verdict_rules.FACTS`.
- Produces:
  - `collect(brief, answer: Optional[Dict] = None, *, ai_shape: bool = False, similarity_bar: Optional[float] = None, scene_bar: Optional[float] = None) -> Dict[str, Any]` — every name in `FACTS`, always present.
  - `source(brief, fact: str) -> Optional[int]` — the candidate index a copy or best-match fact came from, for naming the pair.

Rules for the values:
- Copy facts read `candidate.same_image`, `candidate.same_frame` (same shot counts only when not `same_image`) and `candidate.near_copy == "same_view"`. "Other account" is `same_dealer is False`; everything else is "same account".
- `own_*` come from `derive_dealer_match` over candidates with `same_dealer is True and not same_image`; `own_photos_compared` is its `photos`.
- `other_best_similarity` is the highest similarity among `same_dealer is False` candidates; `other_best_distance_km` is that candidate's `distance_m / 1000`.
- `building_work`: `yes`/`no` from `upload.fields["construction_present"]`, else `unknown`. `selfie` uses `judgement._has_face`. `screen_photo` is `upload.fields["rephotograph_suspected"] is True`.
- Judge facts: `judge_asked` is `answer is not None`; `judge_says_reused` is `pair == "same_photo" or fraud_kind == "reused_photograph"`; `judge_similarity` and `judge_same_account` come from the candidate named by `answer["candidate"]` (`yes` for `same_dealer is True`, `no` for `False`, else `unknown`); with no answer, `judge_verdict` is `none`.

- [ ] **Step 1: Write the failing tests** (build briefs with `judgement.Brief` and `candidates.Candidate` directly):
  - `test_every_fact_is_always_present` — `set(collect(empty_brief)) == set(FACTS)`.
  - `test_an_identical_file_on_another_account` and `..._on_an_unreadable_account_counts_as_the_same_account`.
  - `test_a_same_shot_is_not_also_counted_when_the_file_is_identical`.
  - `test_own_and_other_best_matches_are_kept_apart` — values and `source()` indices.
  - `test_judge_facts_follow_the_named_candidate`, `test_without_an_answer_the_judge_said_nothing`.
  - `test_building_work_is_unknown_when_the_question_was_never_answered`.
- [ ] **Step 2: Run** — expect failure. **Step 3: Implement.** **Step 4: Run** — expect pass.
- [ ] **Step 5: Commit** `feat(verdict): compute the named facts for one upload`.

### Task 3: Rule versions and the verdict log

**Files:**
- Create: `app/core/verdict_rule_store.py`, `app/core/verdict_record.py`
- Modify: `scripts/postgres_init.sql`, `app/core/cache.py` (`TABLE_PREFIXES`), `tests/conftest.py`
- Test: `tests/test_verdict_rule_store.py`, `tests/test_verdict_record.py`

**Interfaces:**
- Produces, mirroring `StagePromptStore`:
  - `VerdictRuleStore(db=None)`: `active() -> Optional[Dict]`, `versions(limit=50) -> List[Dict]`, `get(version) -> Optional[Dict]`, `publish(rule_set, author="", note="") -> Dict` (raises `ValueError` with the joined problems when `validate` fails; the new version becomes active), `activate(version) -> Optional[Dict]`.
  - `active_rule_set(settings=None) -> Tuple[Dict, Optional[int], str]` — the rule set, its version (`None` for the starting set) and a gap sentence that is empty unless the store could not be read. Never raises. Memoised for 30 seconds; `forget_rule_set()` clears it and `publish`/`activate` call it.
  - Table `verdict_rule_versions (version INTEGER PRIMARY KEY, published_at TIMESTAMP, author TEXT, note TEXT, body TEXT, active SMALLINT)`.
  - `VerdictRecordStore(db=None)`: `save(row: Dict) -> None`, `latest(image_id) -> Optional[Dict]`, `for_ids(image_ids) -> Dict[str, Dict]`, `recent(limit=200) -> List[Dict]`, `counts() -> Dict[str, int]`.
  - `to_row(judgement, brief, rule_version, facts, fired) -> Dict` and table `image_verdicts (verdict_id CHAR(64) PRIMARY KEY, image_id, source_url, dealer_id, post_user, visit_date, judged_at, rule_version INTEGER NULL, verdict, top_rule, rules TEXT, facts TEXT, decided_by, cost_usd)`; indexes on `(image_id, judged_at)` and `judged_at`.
  - `get_verdict_rule_store()`, `get_verdict_record_store()` and their `reset_*`.

- [ ] **Step 1: Write the failing tests** with a recording fake db (as `tests/test_tamper_record.py` does): publishing an invalid set raises and writes nothing; publish deactivates the old version and activates the new one; `active_rule_set` returns the starting set and an empty gap with no rows, and the starting set with a non-empty gap when the db raises; `to_row` carries the JSON of facts and fired rules and `top_rule` is the first flagged rule; `for_ids` keeps the newest per photo. One `record_tables` round trip per store.
- [ ] **Step 2: Run** — fail. **Step 3: Implement**, add the DDL to `postgres_init.sql`, `"image_verdicts": ("compare:",)` and `"verdict_rule_versions": ("compare:",)` to `TABLE_PREFIXES`, and block both getters in `conftest.py::no_live_clients`. **Step 4: Run** — pass.
- [ ] **Step 5: Commit** `feat(verdict): versioned rule sets and a log of every verdict`.

### Task 4: The engine in the verdict path

**Files:**
- Modify: `app/core/judgement.py` (`Judgement`, `by_identity`, `_bound_identity`, `_spare_same_dealer`, `_raise_without_construction`, `_raise_too_different`, `GeminiJudgeClient._build`, `judge_upload`), `app/core/ingest_worker.py` (drop the `tamper` ground), `app/core/verdict_model.py` (`FLAG_RULES`: remove `not_progressing`)
- Test: `tests/test_verdict_engine.py`; update `tests/test_tamper_wiring.py` (worker tests) and any test pinning the removed flag

**Interfaces:**
- Consumes: Tasks 1–3; `tamper_record.get_tamper_record_store().latest(image_id)` for `ai_shape` (`"ai_shape" in row["flags"]`).
- Produces:
  - `Judgement.rules: List[Dict]`, `Judgement.rule_version: Optional[int]`, `Judgement.facts: Dict[str, Any]`; `to_dict()` carries `rules` and `rule_version`.
  - `by_identity(brief, settings=None, *, rule_set=None)` — considers only duplicates whose copy rule is enabled; `rule_set=None` keeps today's behaviour.
  - `_bound_identity(answer, named, brief, *, bar=None)` and `_raise_too_different`/`_raise_without_construction` unchanged in effect; the bars and switches they use now come from the rule set via `verdict_rules.bar` and `rule(...)["enabled"]`.
  - `apply_rules(answer, brief, rule_set, *, ai_shape) -> Tuple[List[str], List[Dict], Dict]` — notes for `gaps`, fired rules, facts. Mutates `answer` exactly as the five functions did, then: strikes a judge call no rule accepted; raises for any other fired `fraud`/`suspected` rule (sets `fraud` to the worse word, `fraud_kind` to the rule's kind when none, `fraud_confidence` to at least 0.5, and puts the rule's reason first).
  - `judge_upload` — order of work as in the spec's "How a verdict is produced". When the judge cannot be asked and a photo-only rule fired, it returns an answered `Judgement` with `model="rules"`; when none fired it returns `unavailable(...)` as today, with `rules` holding any notes. It saves the verdict log row, never fatally.

- [ ] **Step 1: Write the failing tests** in `tests/test_verdict_engine.py` (fake judge client as in `tests/test_judgement.py`):
  - `test_the_starting_rules_settle_an_identical_file_without_the_judge` — `rules[0]["id"] == "same_file_other_account"`, `fraud == "fraud"`, judge not called.
  - `test_an_edited_copy_of_an_own_photo_is_suspected_and_says_which_rule`.
  - `test_a_judge_call_under_the_bar_is_struck_and_no_rule_fires` — similarity 0.85 gives `no_evidence`; raising the rule's bar to 0.99 strikes a 0.95 call; lowering it to 0.80 accepts the 0.85 one.
  - `test_the_ai_shape_rule_raises_a_clean_verdict` — `fraud == "suspected"`, the rule's reason leads.
  - `test_photo_only_rules_run_when_there_is_nothing_to_compare` — no candidates, `ai_shape` true: answered, `model == "rules"`, `ai_picture_shape` fired with `nothing_to_compare`.
  - `test_nothing_fired_and_no_judge_is_still_unavailable`.
  - `test_with_every_copy_rule_off_the_judge_is_asked`.
  - `test_judge_reused_without_its_bar_accepts_the_judges_call`.
  - `test_an_unreadable_rule_store_falls_back_and_says_so`.
  - `test_the_verdict_is_logged_with_its_facts_and_rules` and `test_a_failed_log_write_does_not_fail_the_verdict`.
- [ ] **Step 2: Run** — fail. **Step 3: Implement.** **Step 4: Run** `tests/test_verdict_engine.py tests/test_judgement.py tests/test_near_copy.py tests/test_tamper_wiring.py -q` — all pass.
- [ ] **Step 5: Run the whole suite**; only the three known failures remain.
- [ ] **Step 6: Commit** `feat(verdict): decide the verdict with the rule engine`.

### Task 5: The queue route draws the circle

**Files:**
- Modify: `app/core/ingest_worker.py` (`check_fraud`)
- Test: `tests/test_verdict_engine.py` (or the worker's existing test file)

**Interfaces:**
- Consumes: `dealer_area.plan_area(dealer_id, radius_m, limit, latitude=, longitude=, reference_url=, sort_by="distance", allow_embed=False)`, as `auto_watch._process` calls it.
- Produces: `check_fraud` passes `report=` to `gather` when the upload has a position and a dealer; `AreaSearchError` leaves `report=None` and adds nothing to the bill.

- [ ] **Step 1: Failing test** — with `plan_area` patched to return a report naming one neighbour, `gather` receives that report; with it raising `AreaSearchError`, `gather` receives `None`.
- [ ] **Step 2–4:** fail, implement, pass. **Step 5: Commit** `feat(verdict): compare against the 300 m circle on the queue route`.

### Task 6: Routes

**Files:**
- Modify: `app/api/v1/endpoints/rules.py`, `app/models/schemas.py`, `app/api/v1/endpoints/compare.py` (attach fired rules to each row)
- Test: `tests/test_verdict_rules_api.py`

**Interfaces:**
- Produces, under `/api/v1/rules/verdict`:
  - `GET` → `{rule_set, version, versions: [...], facts: FACTS, operators: OPERATORS, outcomes, families, saving}`
  - `POST` body `{rules, settings, note, author}` → the same shape; `400` with `detail.problems` when invalid
  - `POST /{version}/activate` → the same shape; `404` for an unknown version
  - `POST /try` body `{rules, settings, limit=500}` → `{checked, changed, before: {fraud, suspected, clear}, after: {...}, examples: [{image_id, was, now, rules}]}`
  - `GET /log?limit=` → `{items: [...], counts}`
- `GET /compare` rows gain `rules: List[{id, name, family, outcome}]` for the upload, read with one `for_ids`.

- [ ] **Step 1: Failing tests** with the two stores faked: GET returns the starting set when nothing is published; an invalid POST is a 400 listing the problems; a valid POST then GET shows version 1 live; activate switches; `/try` over three stored fact rows reports the one whose verdict changes when a bar moves.
- [ ] **Step 2–4:** fail, implement, pass. **Step 5: Commit** `feat(verdict): routes to read, publish and try rule sets`.

### Task 7: The fraud bench (paid, capped at ₹140)

**Files:**
- Create: `scripts/fraud_bench.py`
- Test: `tests/test_fraud_bench.py` (the pure parts: case building and scoring)

**Interfaces:**
- Consumes: `EmbeddingService.ingest_image`, `decoy_db` (`file`, `photo_url`), `ingest_worker.check_fraud`, the verdict log, `scripts/tamper_eval_set.py` edit helpers where they fit.
- Produces: `seed <accounts> <visits>`, `run`, `report`; a JSON results file under `TAMPER_EVAL_DIR`; a hard spend cap argument that stops before the next call.

Cases and the rule each must fire:

| Case | Built from | Expect |
|---|---|---|
| own photo, identical file | a stored visit, filed again on its account | `own_photo_repeated` |
| own photo, recoloured / cropped / mirrored / patched | the same, edited | `edited_copy_own_photo` |
| identical file on another account | a stored visit of A filed on B | `same_file_other_account` |
| recoloured / cropped copy on another account | the same, edited | `edited_copy_other_account` |
| different building | a photo of account C, never stored, filed on A | `different_building` |
| AI tool's shape | a never-stored photo padded to 864x1184 | `ai_picture_shape` |
| honest control | the kept-back fourth visit of an account | no flagging rule |

- [ ] **Step 1: Failing tests** for `build_cases(accounts) -> List[Case]` (counts per kind, never reusing a control as a base) and `score(case, verdict_row) -> bool`.
- [ ] **Step 2–4:** fail, implement, pass.
- [ ] **Step 5: Run** `seed 100 3`, then `run`, then `report`; record the spend. Stop at the cap.
- [ ] **Step 6: Write** the results into `docs/verdict_rules.md` (created here) and commit `feat(verdict): fraud bench and its first results`.

### Task 8: Console

**Files:**
- Modify: `react-image-analysis/src/modules/fraud/api.js`, `pages/RulesPage.jsx`, `pages/VerdictPage.jsx`
- Create: `react-image-analysis/src/modules/fraud/pages/VerdictRulesPanel.jsx`, `lib/verdictRules.js`, `lib/verdictRules.test.js`

**Interfaces:**
- Consumes: Task 6's routes.
- Produces: `getVerdictRules`, `publishVerdictRules`, `activateVerdictRules`, `tryVerdictRules` in `api.js`; pure helpers in `lib/verdictRules.js`: `describeCondition(condition, facts)`, `blankRule()`, `problemsOf(ruleSet, facts, operators)`.

- [ ] **Step 1: Failing vitest** for the three helpers. **Step 2–4:** fail, implement, pass.
- [ ] **Step 5: Build the panel:** rules grouped by family; switch, outcome, editable numbers; "Add rule"; "Try" with the before/after counts; "Publish" with a note; version list with "Make live". Add the tab to `RulesPage.jsx`. Show fired-rule chips on `VerdictPage.jsx` rows and remove the "Not progressing" filter.
- [ ] **Step 6:** `npx vitest run` and `npx vite build` clean; one screenshot of the panel. Commit `feat(console): edit, try and publish verdict rules`.

### Task 9: Priority label

**Files:**
- Create: `app/core/site_priority.py`
- Modify: `app/api/v1/endpoints/stage_detection.py`, `app/models/schemas.py`, `pages/StageDetectionPage.jsx`
- Test: `tests/test_site_priority.py`

**Interfaces:**
- Consumes: `site_progress.timeline(observations) -> List[TimelinePoint]`, the rule set's `settings`.
- Produces: `priority_of(points, *, days: int, visits: int) -> Dict` — `{"label": "not_on_priority_list" | "", "visits_without_progress": int, "days_without_progress": int}`; the stage detection response carries it per site.

- [ ] **Step 1: Failing tests** — three visits over 70 days at one stage give the label; three over 20 days do not; two over 90 days do not; a later stage resets the count; a regression counts as no progress.
- [ ] **Step 2–4:** fail, implement, pass. **Step 5:** show the label on the Stage detection screen. Commit `feat(stage): label sites with no progress as not on the priority list`.

### Task 10: Hand-over

- [ ] Update `docs/verdict_rules.md` with how to edit, try and publish rules.
- [ ] Update the pipeline diagram's details for the verdict steps and republish it.
- [ ] Restart the local API on this branch; run the whole suite and the console build.
- [ ] Commit and push.
