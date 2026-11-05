# Overwritten-candidate fallback Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A fraud-check candidate whose photo link is no longer on any CRM visit (the visit was filed again with another photo) keeps its visit, IHB and employee from our own record of it, so it is not silently dropped; and the candidate notes reach the verdict record.

**Architecture:** `app/core/candidates.py::_attach_visits` already looks each candidate's link up (`visit_db.details_for_urls`). When that finds nothing and the candidate has an `image_id`, read the vector's stored metadata (`vector_store.get(image_id)`, which holds `dh_id`, `dealer_id`, `post_user`, `visit_date`, `latitude`, `longitude`, `location` as written at ingest) and build the same `VisitDetail` from it. `app/core/fraud_check.py` then folds `gather`'s `gaps` into `answer.gaps`.

**Tech Stack:** Python 3.14, pytest, py-image-analysis (repo `py-image-analysis/`).

**Spec:** none on file. The evidence is the 2026-11-05 stage case below; rulings without a spec are provisional.

**The case this fixes (stage, 2026-11-05):** ROI PAUL visit 14143680 had photo `SELFI_1394-1793864119-3303.png` (image `img-9751bf0e1bf45f1baee4a227d57c1aca`, accepted, cleared). At 14:31 the visit was filed again and its `selfieimage_s3` became `…8027.png`. At 14:32 VisitTest1 (visit 14143681) filed `…2988.png` (`img-49f7a175e96ff5ccdad5cf8ebcea9ff6`) of the same building. The corpus search returns `…3303` as its #1 match (cosine 0.9068), but `details_for_urls` finds no visit for that link any more, `_of_kind` drops the candidate for having no `dealer_id`, and `fraud_check` never records `gather`'s notes, so the verdict reads "12 compared, nothing flagged".

## Global Constraints

- Work on branch `dev` in the existing checkout; commit and push `dev` after each task (`git push uzi-image-analysis dev`). No new branches.
- Commit messages: one line, conventional-commit, at most 72 characters, NO `Co-Authored-By` or any AI trailer.
- Never edit the judge prompt (`app/core/judgement.py` prompt text). This plan does not touch `judgement.py`.
- Tests must never touch the live databases: use fakes, as `tests/test_candidates.py` and `tests/test_fraud_check.py` do.
- Never raise from the fallback: a store that cannot be read leaves the candidate as it was today (dropped by `_of_kind`) and adds one note to `gaps`.
- Match the surrounding code's comment density and idiom (docstrings that say why).

## Review Focus

- A candidate already carrying a visit (from a bucket, or found by `details_for_urls`) must not be overwritten by the fallback.
- Metadata without a `dealer_id` gives no fallback (the candidate is still dropped by `_of_kind`, as today).
- A vector store without `get`, or one that raises, must not fail `gather`.
- The upload itself is never a candidate; nothing here changes that.
- `gather`'s unread-candidates note must not appear twice in the verdict message (the message already words `dropped_unread` itself).

---

### Task 1: A candidate whose link left the CRM takes its visit from its own vector

**Files:**
- Modify: `py-image-analysis/app/core/candidates.py` (`_attach_visits`, and its call in `gather`)
- Test: `py-image-analysis/tests/test_candidates.py`

**Interfaces:**
- Consumes: `VisitDetail` from `app/core/visit_db.py`; the vector store's `get(doc_id) -> Optional[Dict]` (metadata keys `dh_id`, `dealer_id`, `post_user`, `visit_date`, `latitude`, `longitude`, `location`).
- Produces: `_attach_visits(candidates, upload, visit_db, latitude, longitude, gaps, vector_store=None) -> None`, and `_filed_visit(vector_store, candidate) -> Optional[VisitDetail]`.

- [ ] **Step 1: Write the failing tests** in `tests/test_candidates.py`, using the file's existing fakes for the visit db and vector store (extend the fake vector store with a `get` returning metadata by id if it lacks one):
  - `test_a_candidate_whose_link_left_the_crm_keeps_its_visit_from_our_record`: the match bucket picks image `img-old` at link `https://example.invalid/old.png`; `details_for_urls` knows nothing of that link; the vector store's `get("img-old")` returns `{"source_url": "https://example.invalid/old.png", "dh_id": 14143680, "dealer_id": "233039047", "post_user": "1394", "visit_date": "2026-11-05", "latitude": 22.5807569, "longitude": 88.4817568}`; `account_type_id` filtering allows `233039047`. Assert the candidate survives `gather` with `dealer_id == "233039047"`, `post_user == "1394"`, `same_user is True` for an upload by `"1394"`, `same_dealer is False` for an upload on another dealer, and `distance_m` computed (not None) when the upload has a position.
  - `test_our_record_without_an_ihb_does_not_rescue_a_candidate`: same, but the metadata has no `dealer_id`: the candidate is dropped, as today.
  - `test_a_vector_store_that_cannot_be_read_leaves_the_candidate_as_it_was`: `get` raises: `gather` does not raise, the candidate is dropped, and one note in `gaps` says the visit could not be read from our record.
  - `test_a_candidate_the_crm_still_has_is_not_read_from_our_record`: `details_for_urls` returns a visit for the link: `get` is never called for it and the CRM's `dealer_id` stands.

- [ ] **Step 2: Run them and see them fail**

Run: `./venv/Scripts/python.exe -m pytest tests/test_candidates.py -q -k "left_the_crm or without_an_ihb or cannot_be_read_leaves or still_has" -p no:cacheprovider` (from `py-image-analysis/`)
Expected: the first and third FAIL (candidate dropped / no note); the second and fourth may already pass.

- [ ] **Step 3: Implement.** In `_attach_visits`, after the `details_for_urls` read, for each candidate with `dh_id is None`, no detail found, and an `image_id`, take `_filed_visit(vector_store, candidate)` as its detail. `_filed_visit` reads `vector_store.get(candidate.image_id)` and returns a `VisitDetail` (link = the candidate's `source_url`, the metadata's date/position/dealer/user/location/dh_id) only when the metadata carries a non-empty `dealer_id`; it returns None when there is no `get`, no record, or no dealer. A raise is caught: one note per call of `_attach_visits` — `"some candidates are no longer on any CRM visit and our own record of them could not be read, so they were left without a visit"` — and that candidate keeps no detail. When any candidate is rescued, add one note: `f"{n} candidate(s) are no longer on any CRM visit -- the visit was filed again with another photo -- so their visit was read from our own record of them"`. Pass `vector_store` from `gather` to `_attach_visits`. Docstring on `_filed_visit` says why (re-filing overwrites `selfieimage_s3` on the same `dh_id`; a replaced photo is still evidence).

- [ ] **Step 4: Run the tests and the whole candidates file**

Run: `./venv/Scripts/python.exe -m pytest tests/test_candidates.py tests/test_filing_candidates.py tests/test_candidate_reads.py -q -p no:cacheprovider`
Expected: all pass.

- [ ] **Step 5: Commit and push**

```bash
git add py-image-analysis/app/core/candidates.py py-image-analysis/tests/test_candidates.py
git commit -m "fix(candidates): a re-filed visit's old photo keeps its IHB"
git push uzi-image-analysis dev
```

### Task 2: The verdict record keeps the candidate notes

**Files:**
- Modify: `py-image-analysis/app/core/fraud_check.py` (right after `answer.candidates = len(found.candidates)`)
- Test: `py-image-analysis/tests/test_fraud_check.py`

**Interfaces:**
- Consumes: `CandidateSet.gaps: List[str]`, `CandidateSet.dropped_unread: int` from `gather` (Task 1 adds notes to `gaps`).
- Produces: `answer.gaps` carries `gather`'s notes; `answer.message` therefore ends with them.

- [ ] **Step 1: Write the failing test** in `tests/test_fraud_check.py`, using its existing way of faking `gather`: `test_the_candidate_notes_reach_the_verdict_record`: `gather` returns a set with `gaps=["2 photograph(s) were picked and then left out because their account is not of the kind this check looks at (account_type_id 10)"]`; assert that note is in `answer.gaps` and in `answer.message`. And `test_the_unread_note_is_not_said_twice`: `dropped_unread=3` with the matching gather note `"3 photograph(s) picked out of the visit table have never been read into the corpus, ..."`: the message mentions it once.

- [ ] **Step 2: Run and see it fail**

Run: `./venv/Scripts/python.exe -m pytest tests/test_fraud_check.py -q -k "candidate_notes or said_twice" -p no:cacheprovider`
Expected: FAIL (note missing).

- [ ] **Step 3: Implement.** After `answer.candidates = len(found.candidates)`, extend `answer.gaps` with `found.gaps`, skipping any already present and the unread note (the one beginning `f"{found.dropped_unread} photograph(s) picked out of the visit table"`), which `_message` already words from `dropped_unread`. Read errors are unchanged.

- [ ] **Step 4: Run the fraud-check and candidates tests**

Run: `./venv/Scripts/python.exe -m pytest tests/test_fraud_check.py tests/test_candidates.py -q -p no:cacheprovider`
Expected: all pass.

- [ ] **Step 5: Commit and push**

```bash
git add py-image-analysis/app/core/fraud_check.py py-image-analysis/tests/test_fraud_check.py
git commit -m "fix(fraud): the verdict record keeps the candidate notes"
git push uzi-image-analysis dev
```
