# Fraud Report Case Details Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Each confirmed fraud in an employee's report becomes a self-explaining case, and a Details popup at the top right chooses which details the screen and the PDF carry.

**Architecture:** A new read-only route `GET /api/v1/history/fraud-employees/{emp_id}` reuses the list's ruling selection, then reads our Postgres and the CRM (primary-key reads only) for that one employee and returns every detail with its coverage. A pure module (`fraud_report_detail.py`) shapes the answer, so it is tested without a database. The React report fetches it when a row opens, filters in the browser by the ticks, and prints the same render.

**Tech Stack:** FastAPI + Postgres record DB + CRM MySQL (`py-image-analysis`, pytest); React 19 + Vite + Tailwind + vitest (`react-image-analysis`).

**Spec:** `docs/superpowers/specs/2026-11-06-fraud-report-details-design.md` (read it first; this plan decides names and tests, the spec decides behaviour).

## Global Constraints

- Plain words only on the printed page: no scores, rule names, "cosine", or console terms.
- Say "the same photograph" only when the two files are byte-identical (equal `content_sha256`); otherwise "A photo of the same place".
- Distance is labelled "between the two IHBs", never "where the photo was taken".
- CRM is read-only and read by primary key (`dh_id`, `emp_id`, `dealer_id`, `project_id`); never look a visit up by photo link (`selfieimage_s3` is unindexed).
- `entry_timestamp` is shown as a time only when its date equals the visit's own `date`; otherwise the visit date alone.
- CRM `selfie_status` words: 2 "Rejected in the CRM", 1 "Approved in the CRM", 0 "Not yet reviewed in the CRM". Show 1 even though head office ruled fraud.
- A CRM failure never fails the route: it returns `sources.crm = "unavailable"` and the Postgres-sourced details. A record-database error propagates (the app's handler answers 502).
- The list route `GET /history/fraud-employees` is unchanged, `items` included (the CSV needs them).
- Which rulings count, and who the employee is, are unchanged: the detail route reuses `_fraud_report()`.
- Tests never touch the live tables (conftest schema `uzi_test`); the record-DB tests skip when `TEST_RECORD_DB_HOST` is unset.
- Work on branch `dev`; push after each commit with `git push uzi-image-analysis dev`. One-line conventional commit subjects, max 72 chars, no AI attribution (user's CLAUDE.md overrides any harness trailer).
- Paths below starting `app/` or `tests/` are under `py-image-analysis/`; paths starting `src/` are under `react-image-analysis/`.
- Read-only probes against the stage databases (Task 1 step 4, Task 5 step 4) are fine; nothing in this plan writes to the CRM or the record DB.
- Run Python tests from `py-image-analysis/` with `./venv/Scripts/python.exe -m pytest <path> -v`, one file at a time (the full suite is flaky on the shared Postgres).

## Review Focus

1. **A fraud whose stored pair is gone** (comparison row deleted): the case still renders with the filed photo and the ruling; the matched side and every pair detail are empty, not an error. Pinned in Task 2.
2. **CRM down or slow**: `sources.crm == "unavailable"`, all Postgres details still present, CRM rows greyed in the popup. Pinned in Task 6, Task 8 and Task 9.
3. **CRM says Approved while head office ruled fraud**: shown as "Approved in the CRM", never hidden. Pinned in Task 1.
4. **Saved ticks are stale or storage is blocked**: unknown keys ignored, a throwing `localStorage` yields the defaults. Pinned in Task 7.
5. **A sideways photo in the printed copy**: the print copy must be laid out (measured) so the upright turn applies; a hidden `display:none` copy prints it sideways. Task 9 changes the print CSS and Task 10 verifies by print preview.

---

### Task 1: Pure helpers for a case

**Files:**
- Create: `app/core/fraud_report_detail.py`
- Test: `tests/test_fraud_report_detail.py`

**Interfaces:**
- Produces (all pure, no I/O, no imports beyond stdlib and `app.core.near_copy.hamming`):
  - `FILE_IDENTICAL = "identical_file"`, `FILE_EDITED = "edited_copy"`, `FILE_NEW = "new_photograph"`, `EDITED_COPY_BITS = 10`
  - `file_check(left_sha: str, right_sha: str, left_phash: Optional[int], right_phash: Optional[int]) -> Optional[str]`
  - `headline(same_ihb: Optional[bool], file_kind: Optional[str]) -> str`
  - `crm_review(status: Any, by: Optional[str], on: Optional[str], remark: Optional[str]) -> Optional[Dict[str, Any]]` returning `{"status": int, "words": str, "by", "on", "remark"}`
  - `time_filed(entry_timestamp: Any, visit_date: Any) -> Optional[str]` (`"HH:MM"`)
  - `remarks_text(raw: Any, limit: int = 300) -> Optional[str]`
  - `plain_reason(row: Dict[str, Any]) -> Optional[str]`
  - `note_is_default(note: Any) -> bool`

- [ ] **Step 1: Write the failing tests** in `tests/test_fraud_report_detail.py`:

```python
def test_file_check_identical_edited_new_and_unknown():
    assert file_check("a", "a", 1, 2**40) == "identical_file"          # equal hashes win over prints
    assert file_check("a", "b", 0b1111, 0) == "edited_copy"           # 4 bits apart
    assert file_check("a", "b", 0, (1 << 20) - 1) == "new_photograph"  # 20 bits apart
    assert file_check("a", "b", None, None) is None                    # different files, no prints: cannot say
    assert file_check("", "", None, None) is None

def test_headline_never_says_same_photograph_unless_identical():
    assert headline(False, "identical_file") == "The same photograph was filed twice"
    assert headline(False, "new_photograph") == "A photo of the same place was filed for two different IHBs"
    assert headline(True, "edited_copy") == "A photo of the same place was filed again for the same IHB"
    assert headline(None, None) == "A photo of the same place was filed twice"

def test_crm_review_words_and_an_approval_is_not_hidden():
    assert crm_review(2, "Rahul Das", "2026-04-18", "Not a site photo")["words"] == "Rejected in the CRM"
    assert crm_review(1, None, None, None)["words"] == "Approved in the CRM"
    assert crm_review(0, None, None, None)["words"] == "Not yet reviewed in the CRM"
    assert crm_review(None, None, None, None) is None

def test_time_filed_only_when_the_timestamp_is_the_visit_day():
    assert time_filed("2026-04-15 11:42:09", "2026-04-15") == "11:42"
    assert time_filed("2026-10-13 15:03:00", "2026-04-15") is None   # stage rewrote the timestamp
    assert time_filed(None, "2026-04-15") is None

def test_remarks_text_strips_the_forms_html():
    assert remarks_text("<b>Discussion:&nbsp;</b>Others Discussion(follow up)<br>") == "Discussion: Others Discussion(follow up)"
    assert remarks_text("  ") is None

def test_note_is_default():
    assert note_is_default("Fraud") and note_is_default(" fraud ") and note_is_default(None)
    assert not note_is_default("same photo as visit 12")
```

- [ ] **Step 2: Run to verify they fail** — `./venv/Scripts/python.exe -m pytest tests/test_fraud_report_detail.py -v` → FAIL (`ModuleNotFoundError: app.core.fraud_report_detail`).

- [ ] **Step 3: Implement the helpers** in `app/core/fraud_report_detail.py` with the signatures above. `file_check` uses `near_copy.hamming(left, right) <= EDITED_COPY_BITS`; `headline` follows the spec wording exactly (identical first, then `same_ihb` False / True / None); `time_filed` compares `str(...)[:10]` of both and returns `str(entry)[11:16]`.

- [ ] **Step 4: Decide `plain_reason`'s source order.** Read a sample, read-only: with a throwaway script modelled on `scripts/schema_snapshot.py::_connect("record")` (read-only connection), `SELECT summary, pair_reason, fraud_reasons FROM image_comparisons` for three of employee 3453's pairs (join `image_reviews` on `comparison_id`, `decision = 0`, `reason ILIKE '%fraud%'`, `left_post_user = '3453'`). Print each field truncated to 200 characters. Implement `plain_reason` as the first non-blank of the clearest-reading field order, trimmed to 400 chars, and pin that order in a test:

```python
def test_plain_reason_takes_the_clearest_field_first():
    row = {"pair_reason": "", "summary": "The scaffolding matches.", "fraud_reasons": "same_site"}
    assert plain_reason(row) == "The scaffolding matches."   # replace with the order the sample shows
    assert plain_reason({}) is None
```
Never return a rule name or a code-like token (a value with no spaces and an underscore, such as `same_site`, is skipped).

- [ ] **Step 5: Run to verify they pass**, then **Commit**:

```bash
git add app/core/fraud_report_detail.py tests/test_fraud_report_detail.py
git commit -m "feat(fraud): plain-words helpers for a report case"
git push uzi-image-analysis dev
```

---

### Task 2: `build_detail`, the case, the summary and the coverage

**Files:**
- Modify: `app/core/fraud_report_detail.py`
- Test: `tests/test_fraud_report_detail.py`

**Interfaces:**
- Consumes: Task 1's helpers; `person` is one entry of `build_report(...)["employees"]` (Task 3 adds `comparison_id` and `intake_id` to its items).
- Produces: `build_detail(person: Dict[str, Any], *, comparisons: Dict[str, Dict[str, Any]], files: Dict[str, str], prints: Dict[str, int], scenes: Dict[str, Dict[str, Any]], turns: Dict[str, Optional[int]], visits: Dict[int, Dict[str, Any]], places: Dict[str, Dict[str, Any]], steel: Dict[str, Dict[str, Any]], names: Dict[str, str], challenges: Dict[str, str], employee: Optional[Dict[str, Any]], activity: Optional[Dict[str, Any]], crm_ok: bool) -> Dict[str, Any]`. Keys by id: `comparisons` by `comparison_id` (stored rows); `files` image_id to `content_sha256`; `prints` image_id to phash; `scenes` and `turns` by image_id (`turns` value is degrees clockwise or None); `visits` by `dh_id` (output of `VisitDatabase.visit_reviews`); `places`/`steel` by `dealer_id`; `names` by employee id string (post users, CRM reviewers, the manager); `challenges` by `intake_id` to the objection sentence.
- Output shape (the JSON contract the front end reads):

```
{ "emp_id", "name",
  "employee": {"code","active","state","manager","joined"} | None,
  "activity": {"photos_checked","photos_flagged","visits_filed"} | None,
  "summary": {"frauds","different_ihb","same_ihb","first_filed","last_filed","first_ruled","last_ruled"},
  "frauds": [ {"dh_id","comparison_id","headline",
      "filed":   {"url","turn","date","ihb_id","ihb_name","area","pin_no","visit_time"},
      "matched": {"url","turn","date","ihb_id","ihb_name","area","pin_no","employee_id","employee_name"},
      "same_employee","same_ihb","similarity_pct","days_apart","distance_m","file_check",
      "reason","differs","shows","steel","crm_review","remarks",
      "ruling": {"reviewer","decided_at","note","note_is_default"}, "objection"} ],
  "refusals": [ ...the person's refusal items, unchanged ],
  "coverage": {tick_key: {"have": int, "of": int}},
  "sources": {"crm": "ok" | "unavailable"} }
```
`similarity_pct` is `round(similarity * 100)`; `differs` is `scene_differences`; `shows` is the filed photo's scene `summary`; `steel` is the filed IHB's `{"required_kg", "lifted"}` from `steel` passed through; `crm_review`'s `by` is `names[approve_by]` when known; `objection` is `challenges[item.intake_id]`. A pair detail whose source is absent is `None`. Tick keys for `coverage` (the popup's rows, also used by Task 7): `strength` similarity_pct, `days` days_apart, `distance` distance_m, `copy` file_check, `reason`, `differs`, `shows`, `emp` employee (1 of 1), `empmore` any of state/manager/joined, `activity`, `ihb` area or pin_no, `steel`, `crm` crm_review, `visit` dh_id, `remarks`, `ruling` (always), `note` not note_is_default, `objection`, `summary` (always); `of` is the number of frauds, except the employee-level keys, which are 1 of 1 or 0 of 1.

- [ ] **Step 1: Write the failing tests** (build a small `person` and the lookup dicts inline):
  - `test_a_case_carries_pair_crm_and_ruling_facts`: one fraud with a comparison (similarity 0.97, days_apart 12, distance_m 14000, `left_dealer_id` "1", `right_dealer_id` "2", `right_visit_date`), different files and far-apart prints, a visit with `selfie_status` 2; assert `headline`, `similarity_pct == 97`, `same_ihb is False`, `file_check == "new_photograph"`, `crm_review["words"] == "Rejected in the CRM"`, `matched["employee_name"]` from `names`.
  - `test_a_missing_pair_still_renders_the_filed_photo` (Review Focus 1): `comparisons={}`; assert `filed["url"]` is the item's `photo_url`, `matched["url"] is None`, `similarity_pct is None`, `headline == "A photo of the same place was filed twice"`, no exception.
  - `test_coverage_counts_what_is_on_file`: two frauds, one with `scene_differences`; assert `coverage["differs"] == {"have": 1, "of": 2}` and `coverage["note"]["have"] == 0` when every note is "Fraud".
  - `test_summary_counts_different_and_same_ihb_and_the_dates`: assert `different_ihb`, `same_ihb`, `first_filed`, `last_ruled`.
  - `test_an_employee_with_only_refusals`: `frauds == []`, `summary["frauds"] == 0`, `refusals` kept.
  - `test_crm_unavailable_is_reported`: `crm_ok=False` gives `sources == {"crm": "unavailable"}` and `crm_review is None` on every case.

- [ ] **Step 2: Run to verify they fail**, then **Step 3: Implement `build_detail`** to the contract above (order of `frauds`: newest ruling first, as in `person["items"]`).

- [ ] **Step 4: Run to verify they pass**, then **Commit**: `feat(fraud): shape one employee's report cases`; push.

---

### Task 3: Items carry their pair and intake keys

**Files:**
- Modify: `app/core/fraud_employees.py` (the `item` dict in `build_report`), `app/models/schemas.py:5162` (`FraudItem`)
- Test: `tests/test_fraud_employees.py`

**Interfaces:**
- Produces: every item from `build_report` gains `"comparison_id": Optional[str]` and `"intake_id": Optional[str]` (`_text(ruling.get(...)) or None`); `FraudItem` gains the same two optional fields. Additive: the list response and the CSV are otherwise unchanged.

- [ ] **Step 1: Write the failing test**: extend `test_the_filer_falls_back_to_the_pair_then_the_intake_check` with `assert fraud["comparison_id"] == "c1"` and `assert by_id["5555"]["items"][0]["intake_id"] == "i2"`.
- [ ] **Step 2: Run** `pytest tests/test_fraud_employees.py::test_the_filer_falls_back_to_the_pair_then_the_intake_check -v` → FAIL (`KeyError`).
- [ ] **Step 3: Implement** the two keys in `build_report` and the two fields in `FraudItem`.
- [ ] **Step 4: Run** the whole file (`tests/test_fraud_employees.py`) → PASS (record-DB tests skip without a test DB).
- [ ] **Step 5: Commit** `feat(fraud): report items carry their pair and intake keys`; push.

---

### Task 4: Postgres reads for the detail

**Files:**
- Modify: `app/core/comparison_record.py` (add `ComparisonRecordStore.get_many`), `app/core/history.py` (add `activity_for`)
- Test: `tests/test_fraud_employees.py` (uses the `record_tables` fixture)

**Interfaces:**
- Produces:
  - `ComparisonRecordStore.get_many(self, keys: Iterable[str]) -> Dict[str, Dict[str, Any]]`: one `WHERE comparison_id IN (...)` query, each row through `normalise`, keyed by `comparison_id`; blank keys skipped; `{}` for no keys.
  - `activity_for(db, emp_id: str) -> Dict[str, Optional[int]]` in `app/core/history.py`: `{"photos_checked": count(image_verdicts WHERE post_user = emp_id), "photos_flagged": same with verdict IN ('fraud','suspected'), "visits_filed": count(visit_points WHERE post_user = emp_id)}`; each value `None` when its query raises (never fails the report).

- [ ] **Step 1: Write the failing tests** with `record_tables`: `get_many` returns two stored comparisons by id and ignores an unknown id; `activity_for` counts after `record_tables.execute("INSERT INTO image_verdicts (verdict_id, image_id, post_user, verdict) VALUES (...)")` (two rows, one `fraud`) and `INSERT INTO visit_points (dh_id, latitude, longitude, post_user) VALUES (1, 0, 0, '3453')`: expect `{"photos_checked": 2, "photos_flagged": 1, "visits_filed": 1}`.
- [ ] **Step 2: Run** → FAIL (`AttributeError`); **Step 3: Implement** both; **Step 4: Run** → PASS (or SKIP with no test DB; say so in the report).
- [ ] **Step 5: Commit** `feat(fraud): batch comparison read and employee activity counts`; push.

---

### Task 5: CRM reads for the detail

**Files:**
- Modify: `app/core/visit_db.py` (`VisitDatabase`, next to `filers_of`, ~line 2834)
- Test: `tests/test_visit_db.py` (append; reuse `db_with_rows`)

**Interfaces:**
- Produces, all on `VisitDatabase`, each one batched primary-key `IN (...)` read through `self._select`, skipping non-numeric ids, absent row = absent key:
  - `visit_reviews(self, dh_ids: Iterable[Any]) -> Dict[int, Dict[str, Any]]`: from `self.table` columns `dh_id`, `self.date_column`, `self.order_column`, `selfie_status`, `approve_by`, `action_date`, `action_remarks`, `remarks`; value `{"visit_date": str|None, "entry_timestamp": str|None, "selfie_status": int|None, "approve_by": str|None, "action_date": str|None, "action_remarks": str|None, "remarks": str|None}`.
  - `employee_profile(self, emp_id: Any) -> Optional[Dict[str, Any]]`: from `self.employee_table` where `emp_id`; `{"emp_id","name","code","active": bool|None,"state_id": int|None,"manager_id": str|None,"joined": str|None}` from `emp_name`, `emp_code`, `active`, `emp_state_id`, `immediate_sr`, `dateOfJoining`; `None` when no row.
  - `dealer_places(self, dealer_ids: Iterable[Any]) -> Dict[str, Dict[str, Optional[str]]]`: from `self.master_table` by `self.master_dealer_column`; `{"area","pin_no"}`.
  - `dealer_steel(self, dealer_ids: Iterable[Any]) -> Dict[str, Dict[str, Any]]`: `rec_project_account_tbl` (`self.project_account_table`) joined to `self.project_table` on `project_id`, by `account_id`; `{"projects": int, "required_kg": float|None, "lifted": float|None}` where `required_kg` sums the numeric `steel_reqrd` values (as `crm_steel_kg` already treats them) and `lifted` sums `actual_lifting`.

- [ ] **Step 1: Write the failing tests** with `db_with_rows`: for each method, assert the SQL names `IN (` with the right number of `%s`, never contains `selfieimage_s3`, and the returned dict maps a fake row to the documented keys; plus `visit_reviews(["x", 5])` binds only `(5,)`.
- [ ] **Step 2: Run** `pytest tests/test_visit_db.py -v -k "visit_reviews or employee_profile or dealer_places or dealer_steel"` → FAIL.
- [ ] **Step 3: Implement** the four methods.
- [ ] **Step 4: Probe two unknowns, read-only against the stage CRM** (a throwaway script; print counts and a few numbers, no names):
  - the unit of `actual_lifting`: `SELECT steel_reqrd, actual_lifting, approve_qty FROM recomend_project_tbl WHERE actual_lifting > 0 LIMIT 8` and compare its scale to `steel_reqrd` (kg). If it is tonnes, multiply by 1000 so `lifted` is kg; if the unit cannot be established, return `lifted = None` and tell Soumya.
  - a state name: `SHOW TABLES LIKE '%state%'`; if one table maps `emp_state_id` to a name, add a `state` name to `employee_profile` via that table; otherwise leave `state_id` and the UI omits the state. Record both outcomes in the final report.
- [ ] **Step 5: Run** the new tests → PASS. **Commit** `feat(crm): visit review, employee, place and steel reads for the report`; push.

---

### Task 6: The detail route

**Files:**
- Modify: `app/api/v1/endpoints/history.py` (add `_fraud_detail(emp_id)` and the route next to `/fraud-employees`), `app/models/schemas.py` (add `FraudCase`, `FraudEmployeeDetail` response models matching Task 2's contract; `FraudEmployeeDetail` is the route's `response_model`)
- Test: `tests/test_fraud_employees.py` (extend the `wired` fixture)

**Interfaces:**
- Consumes: `_fraud_report()`, `build_detail` (Task 2), `ComparisonRecordStore.get_many` and `activity_for` (Task 4), `VisitDatabase.visit_reviews/employee_profile/dealer_places/dealer_steel` (Task 5), `compare._orientations(rows)` for the upright turns (rows are the stored comparisons; it returns `{image_id: {"orientation","turn"}}`), `get_url_record_store().for_images`, `get_print_record_store().get_many`, `get_scene_record_store().get_many`, `get_intake_challenge_store().for_ids`, `get_crm_directory().user_names`.
- Produces: `GET /api/v1/history/fraud-employees/{emp_id}` → `FraudEmployeeDetail`; 404 `"No upheld ruling for employee {emp_id}."` when `_fraud_report()` has no such employee.

- [ ] **Step 1: Write the failing tests** (add fake `visit_reviews/employee_profile/dealer_places/dealer_steel` to the file's `_Visits`, and monkeypatch the new getters like the existing ones):
  - `test_the_detail_route_returns_a_case_with_its_pair_and_crm_review`: a fraud ruling with a stored comparison; assert `frauds[0]["headline"]`, `["crm_review"]["words"]`, `["matched"]["employee_name"]`, `coverage["strength"]["of"] == 1`, `sources == {"crm": "ok"}`.
  - `test_the_detail_route_survives_a_crm_failure` (Review Focus 2): the fake CRM raises on `visit_reviews`; assert 200, `sources == {"crm": "unavailable"}`, `frauds[0]["similarity_pct"]` still present, `frauds[0]["crm_review"] is None`.
  - `test_an_unknown_employee_is_a_404`.
  - `test_the_list_route_is_unchanged`: the existing list test still passes and each list item keeps `note`/`finding`.
- [ ] **Step 2: Run** → FAIL (404 route missing). **Step 3: Implement** `_fraud_detail`: get the person from `_fraud_report()`; collect comparison ids, image ids, dh ids, dealer ids, post-user ids; read Postgres (errors propagate); read the CRM inside one `try/except Exception` that sets `crm_ok = False` and empty CRM dicts; resolve names (`names` includes post users, matched employees, `approve_by` ids, the manager id); call `build_detail`; wrap in `_in_threadpool` like the list route.
- [ ] **Step 4: Run** `tests/test_fraud_employees.py` → PASS. **Commit** `feat(fraud): per-employee report detail route`; push.

---

### Task 7: Front end tick state (pure) and the API call

**Files:**
- Create: `src/modules/fraud/lib/reportDetails.js`, `src/modules/fraud/lib/reportDetails.test.js`
- Modify: `src/modules/fraud/api.js` (add `getFraudEmployee` beside `getFraudEmployees`, ~line 1358)

**Interfaces:**
- Produces:
  - `STORAGE_KEY = "fraud-report-details-v1"`
  - `DETAIL_GROUPS`: an array of `{title, rows: [{key, label, source: "ours" | "CRM", on: boolean}]}` holding exactly the spec's table, in order, with its defaults; keys are Task 2's tick keys.
  - `defaultTicks(): Record<string, boolean>`
  - `loadTicks(storage?): Record<string, boolean>`: defaults overlaid with stored values for known keys only; any throw or bad JSON gives the defaults.
  - `saveTicks(ticks, storage?): void`: swallows errors.
  - `rowState(key: string, coverage: Record<string, {have: number, of: number}>, crmOk: boolean): {have: number, of: number, empty: boolean, reason: string}` with `empty` true when `have === 0` or (the row's `source` in `DETAIL_GROUPS` is "CRM" and `!crmOk`).
  - `getFraudEmployee(base, empId, signal)` → `send(v1(base, \`/history/fraud-employees/${encodeURIComponent(empId)}\`), { method: "GET", signal })`.

- [ ] **Step 1: Write the failing tests** in `reportDetails.test.js`: `defaultTicks()` has `strength` true and `steel` false; `loadTicks` ignores an unknown stored key and a stored non-boolean (Review Focus 4); `loadTicks` with a storage whose `getItem` throws returns the defaults; `saveTicks` with a throwing `setItem` does not throw; `rowState("crm", {crm: {have: 35, of: 35}}, false).empty === true`; `rowState("differs", {differs: {have: 0, of: 35}}, true).empty === true`.
- [ ] **Step 2: Run** `npx vitest run src/modules/fraud/lib/reportDetails.test.js` (from `react-image-analysis/`) → FAIL. **Step 3: Implement** the module and `getFraudEmployee`. **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(fraud-ui): report detail ticks and the detail call`; push.

---

### Task 8: The Details popup component

**Files:**
- Create: `src/modules/fraud/components/DetailsMenu.jsx`, `src/modules/fraud/components/DetailsMenu.test.jsx`

**Interfaces:**
- Consumes: `DETAIL_GROUPS`, `rowState` (Task 7).
- Produces: `DetailsMenu({ ticks, coverage, crmOk, onChange, onReset, onAll })` (default export): a button "Details" with the count of ticked rows; its popup is rendered through `createPortal` into `document.body`, `position: fixed`, right-aligned under the button (from `getBoundingClientRect()`, the way `Tip` in `ui.jsx` positions itself), `z-index` above `Modal`; closes on Escape, outside click, scroll and resize. Rows are checkboxes with the source tag and `have/of`; `rowState(...).empty` rows are disabled, greyed, with a `title` giving `reason`. Foot links "Reset to default" and "Tick all". `onChange(key, checked)`.

- [ ] **Step 1: Write the failing tests** (`DetailsMenu.test.jsx`, `// @vitest-environment jsdom`): the button shows the count of ticked rows; clicking it shows the groups; ticking a row calls `onChange("differs", true)`; a row whose coverage `have` is 0 is disabled; with `crmOk={false}` every CRM-sourced row is disabled; "Reset to default" calls `onReset`; Escape closes the popup.
- [ ] **Step 2: Run** `npx vitest run src/modules/fraud/components/DetailsMenu.test.jsx` (from `react-image-analysis/`) → FAIL. **Step 3: Implement** the component. **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(fraud-ui): the report's Details popup`; push.

---

### Task 9: The case card and the report wiring

**Files:**
- Create: `src/modules/fraud/components/FraudCase.jsx`
- Modify: `src/modules/fraud/components/FraudEmployees.jsx`, `src/modules/fraud/components/FraudEmployees.test.jsx`

**Interfaces:**
- Consumes: `DetailsMenu` (Task 8), `loadTicks`/`saveTicks`/`getFraudEmployee` (Task 7), the route's JSON (Task 2's contract).
- Produces:
  - `FraudCase({ item, ticks, baseUrl })`: one fraud from the detail's `frauds[]`. Always: `headline`, both photographs (`ImageFrame` from `ui.jsx`, `ratio="4/3"`, `rotation={filed.turn ?? 0}` / `matched.turn`, click opens `PhotoLightbox` with the same rotation), each side's date and IHB name, and "same employee" on the matched side's caption when `same_employee`. Ticked rows add the pair strip (`strength` "NN% of the photos match", `days` via `days()`, `distance` "between the two IHBs" via `metres()`, `copy` words: identical "The same file", edited "An edited copy", new "A fresh photograph of the same place"), the lines for `reason`/`differs`/`shows`/`steel`/`remarks`, the CRM review block, the IHB `area`/`pin_no`, `visit` (CRM visit id, and `visit_time` when present), the `ruling` line, `note` only when not `note_is_default`, `objection`. Uses the Verdict-screen look (white rounded bordered card, slate text; the approved mockup `report-details-popup.html`'s structure).
  - `FraudEmployees` changes: opening a row calls `getFraudEmployee(baseUrl, openId, signal)`; state `detail`, loading and error; `ticks` from `loadTicks()`, saved by `saveTicks` on every change; the modal's `aside` holds `DetailsMenu` then Download PDF; `Report` renders the employee block (`emp`, `empmore`, `activity` ticks), the summary strip (`summary` tick), then `FraudCase` per fraud and the refusals table unchanged; while loading shows "Loading the report…"; on error a `Notice tone="bad"`.
  - Print CSS (`PRINT_CSS` in `FraudEmployees.jsx`): the base `.fraud-report-print` stops being `display: none` and becomes laid out off-screen (`position: fixed; left: -10000px; top: 0; width: 760px;`) so `ImageFrame` measures it; inside `@media print` it is `position: static; width: auto; display: block`. The popup, buttons and the modal chrome are not part of the print copy.

- [ ] **Step 1: Write the failing tests** in `FraudEmployees.test.jsx` (mock `getFraudEmployee` like `getFraudEmployees`; add a `DETAIL` fixture shaped like Task 2's output; `DetailsMenu`'s own behaviour is Task 8's):
  - `opens an employee's report with each fraud as a case`: click the row; `await findByText` the headline; assert the reason sentence, "Rejected in the CRM", and that the Download PDF button still calls `print`.
  - `the Details popup changes what the case shows`: `differs` is off by default so its sentence is absent; open "Details", tick "What differs between the photos"; the sentence appears; untick "How closely the photos match (%)"; "97% of the photos match" disappears; reload the component and the ticks are remembered.
  - `rows with nothing on file cannot be ticked`: `coverage.differs.have = 0` renders that checkbox disabled; with `sources.crm = "unavailable"` every CRM row is disabled and the CRM review block is absent (Review Focus 2).
  - `the list and CSV still work` (existing tests unchanged and passing).
  - `an employee with only refusals shows None under Confirmed frauds`.
- [ ] **Step 2: Run** `npx vitest run src/modules/fraud/components/FraudEmployees.test.jsx` → FAIL.
- [ ] **Step 3: Implement** `FraudCase` and the wiring as specified.
- [ ] **Step 4: Run** the file → PASS; then `npm run lint`, `npm run typecheck`, `npm test` (all of vitest) → clean.
- [ ] **Step 5: Commit** `feat(fraud-ui): case cards in the fraud report`; push.

---

### Task 10: Postman collection and live verification

**Files:**
- Modify: `docs/postman/py-image-analysis-full-api.postman_collection.json` (add a GET item after the existing `fraud-employees` item: `{{baseUrl}}/api/v1/history/fraud-employees/{{emp_id}}`, same auth and headers as its neighbour)

- [ ] **Step 1: Add the request** by copying the neighbouring item and appending `/{{emp_id}}` to its path; keep the JSON valid (`node -e "JSON.parse(require('fs').readFileSync('docs/postman/py-image-analysis-full-api.postman_collection.json','utf8'))"` from the repo root exits 0).
- [ ] **Step 2: Build the front end**: `npm run build` (from `react-image-analysis/`) exits 0.
- [ ] **Step 3: Ask Soumya before running the API locally**: starting it runs the numbered migrations on the stage record database (they only add empty tables today). With their yes, start the API on port 8000 (`openapi.json` must list the new route; a stale API there breaks the fraud screens), run the front end, open History > Fraud employees > employee 3453.
- [ ] **Step 4: Verify on real data** (read-only): the report shows 35 cases; the first filed 2026-04-15 for TAUSIK PAK ISMAIL shows both photographs upright (the sideways card from the original screenshot is upright), the reason sentence, the CRM review "Rejected in the CRM", and no "the same photograph" wording (0 of 35 are identical files); the Details popup opens top right, greys the notes and objection rows (0/35), and ticking changes the cards.
- [ ] **Step 5: Verify the print copy** (Review Focus 5): with Chrome DevTools emulate `print` media (or Download PDF and the browser's preview), confirm the turned photograph is not clipped or sideways, cards do not split across pages, and the popup and buttons are absent. If a turned photo prints sideways, fix `PRINT_CSS` (the copy must be measured) before finishing.
- [ ] **Step 6: Commit** `docs(postman): add the fraud employee detail route`; push. Report the verification results, the two probe outcomes from Task 5, and anything skipped (for example record-DB tests that skipped without a test DB).
