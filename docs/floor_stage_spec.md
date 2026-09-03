# Per-floor stage detection — the contract

The spec the implementation is written against. Written by Claude (conductor);
the storage layer is delegated. **Every fact about the CRM below was measured
against the live database on 2026-09-01, not inferred from column names** — read
the "measured" notes before changing any of it.

## 1. What feeds stage detection

**Only an upload that reached a verdict and was not found fraudulent.** Stage
detection reads `image_comparisons` in the record database (`uzi_image_analysis`),
left-joined to `image_approvals`, and takes the upload side of rows where:

```sql
c.left_image_id <> ''
AND (
  a.approved = 1                              -- a reviewer ticked it
  OR (c.judged = 1                            -- or the model passed it
      AND LOWER(c.fraud) IN ('no_evidence', 'indeterminate')
      AND a.approved IS NULL)                 -- and nobody has decided otherwise
)
```

`judged = 1` and not `judged IS NOT NULL`: NULL means layer three never ran and 0
means it ran and could not answer, and neither is a verdict. `fraud` in
`('fraud', 'suspected')` is excluded — reading a construction stage off a
photograph we believe was reused would put a fabricated timeline on a real site.
`indeterminate` is admitted deliberately: it means the judge could not say, which
is missing evidence about fraud and not a finding against the photograph.

**A person outranks the model in both directions.** A reviewer's tick admits an
upload whatever layer three said, because overruling the model is what the tick is
for. A reviewer's cross vetoes it — and the veto is about the **photograph**, not
about the pair the cross was recorded against. One upload is compared against
every candidate in its dossier, so it can carry a cross on one comparison and a
clean model verdict on another; admitting it on the second would let the pipeline
route around the person who looked at it. `_disapproved_images` is that veto, as
one indexed query rather than a correlated `NOT EXISTS` (there is no index on
`left_image_id`), and it fails OPEN if the approvals table cannot be read: a
broken veto read that excluded everything would report "nothing to do" as though
the corpus were clean, which is the worse failure.

`passed_gate`, `approved` and `approved_by` are copied onto every stored reading.
The verdict row can be re-judged or removed afterwards, and "which of these did a
person clear" has to stay answerable from the stage database alone. `approved` is
three-state there but only two states can arrive: TRUE and NULL. FALSE never does,
because a cross produces no reading at all.

**`no_evidence` is not a clean bill** and nothing here may word it as one. It
means nothing said otherwise. The gate exists to keep known-bad photographs out,
not to certify the rest.

This gate is `app/core/floor_stage_source.py`. It is a READ of the record
database and never a write.

## 2. How many floors the building is meant to have

From the CRM's MySQL, table **`recomend_project_tbl`** — the estimate captured
when the IHB was created.

**`total_floor` is the estimate, and it is a foreign key, not a count.** Measured:
its value set is exactly `{0, 4, 5, 6, 7, 9, 10}`, which is precisely the id set
of the floor rows in `stages_construction_tbl`. Decode it:

| `total_floor` | `stages_construction_tbl.floor` | `.stages_name_app` |
|---|---|---|
| 4 | 1 | `1 Floor[G]` |
| 5 | 2 | `2 Floors[G+1]` |
| 6 | 3 | `3 Floors[G+2]` |
| 7 | 4 | `4 Floors[G+3]` |
| 9 | 5 | `5 Floors[G+4]` |
| 10 | 6 | `6 Floors[G+5]` |
| 0 | — | not answered |

The same id domain is used by `stages_constuction_val_tbl.floor_id` and by
`stages_floor_work_tbl_v2.stage_con_id`, which is what makes it a floor identity
in the CRM's own schema rather than a coincidence.

**`noofFloor` is NOT the floor count and must not be used as one.** It is a raw
integer 0–11 that disagrees with `total_floor` constantly — 93,120 rows have
`total_floor = 4` (one floor) alongside `noofFloor = 4`, and its mean drifted
from 1.87 in 2019 to 4.15 in 2026, which is a changed form default rather than
taller buildings. **Store it anyway**, unused, so the choice can be audited and
reversed without a re-run. `FLOOR_ESTIMATE_COLUMN` selects which one is
authoritative; it defaults to `total_floor`.

**`proCurrentStatus` is a free cross-check.** Measured: it is an id on the same
`stages_construction_tbl` domain and carries the CRM's own declared current
stage — e.g. project 422943 has `total_floor = 7` (4 floors estimated) and
`proCurrentStatus = 7` (`3rd Floor (G+3)`). It is what a field officer typed, not
what a photograph shows, so it is **recorded beside our reading and never used to
produce it**. A disagreement between the two is a finding about one of them and
the point of keeping both.

**The join**, measured to cover 264,017 of 418,327 dealers in `dealerhistory`:

```sql
dealerhistory.dealer_id
  = rec_project_account_tbl.account_id
  → rec_project_account_tbl.project_id
  = recomend_project_tbl.project_id
```

One project maps to SEVERAL accounts — measured: project 422941 is attached to
account types 1, 4 and 10 at once (the IHB owner plus the dealer and the mason
serving it). So the join can return more than one project per dealer and more
than one dealer per project. Resolve it by taking the **most recent** project row
by `date`, and record `project_count` when there was more than one, because a
floor estimate picked out of several is a weaker input than a single one.

Read once per dealer and cached: `dealerhistory.selfieimage_s3` is unindexed and
this service already knows never to loop a CRM lookup.

## 3. The stage of each floor

The layer-two questionnaire (`app/core/image_fields.py`) gains **one** field, a
bounded array of objects — the shape `objects()` already exists for:

```
floor_stages: at most 8 entries, each
  floor_index      int 0-20, 0 = ground floor, 1 = the floor above it
  stage            the stage_model ladder + renovation/indeterminate
  work_complete    bool — this floor is finished, no work outstanding on it
  evidence         text <= 80 chars, what is visible that puts it there
```

Never nullable as an array: an empty list means no floor could be read
separately, which is the ordinary answer for a close-up or a shopfront.

The prompt instruction is added to the existing `construction_stage` note's
neighbourhood and says, in the questionnaire's own voice: report a row per floor
you can actually see, count from the ground floor as 0, and do not infer floors
you cannot see. **`construction_stage` stays exactly as it is** — it remains the
whole-building reading every already-ingested row carries, and `floor_stages` is
additive.

## 4. Resolving one headline stage

`app/core/floor_stage.py`, pure arithmetic over the array above. The rule, as
asked for:

1. Drop every floor whose `work_complete` is true **when a higher floor has work
   outstanding**. A completed ground floor under an active second floor says
   nothing about where the site is.
2. The **headline floor** is the highest `floor_index` still carrying
   outstanding work.
3. The **headline stage** is that floor's `stage`.
4. Report it as the pair, never the stage alone: *"4th floor of 6 estimated —
   structural frame"*.

Edge cases, and each one returns a stated reason rather than a guess:

* **Every floor complete** → headline is the topmost floor at `complete`. That is
  a building that looks finished, not a missing reading.
* **Empty array** → no headline. Fall back to the whole-building
  `construction_stage` and say so in `basis`, because one reading of a whole
  building is a real answer and a null is not.
* **Observed floors exceed the estimate** → report both and set
  `beyond_estimate`. Do not clamp: the building is what it is, and an estimate
  captured at IHB creation is the older of the two facts.
* **No estimate** (`total_floor = 0`, no project row, no join) → the headline
  floor and stage still resolve; only the "of N" is absent. A missing estimate
  must never suppress a reading that was actually made.

**Note on the example in the request.** It named `wall_masonry` as the current
stage. That rung no longer exists — the ladder is now `not_started,
excavation_foundation, plinth, structural_frame, slab_cast, plaster_finishing,
complete` (see `docs/stage_detection_plan.md`). "4 floors up with the walls
going" is `structural_frame` on the current ladder.

## 5. Where it is stored — a separate database

A database of its own, not a table in the record database:
`STAGE_DB_HOST/PORT/USER/PASSWORD/NAME`, defaulting to the record database's host
and credentials with `STAGE_DB_NAME=uzi_stage_detection`. Unconfigured means the
readings are computed and not kept, exactly as `record_db` behaves — never a hard
failure.

Two tables, `scripts/stage_init.sql`:

**`floor_readings`** — one row per image read, keyed by `image_id`:

```
image_id            VARCHAR(128) NOT NULL   PRIMARY KEY
read_at             TIMESTAMP NULL
source_url          VARCHAR(2048)
comparison_id       CHAR(64)      the verdict row that let it through the gate
passed_gate         TEXT          ho_approved | model_pass
approved            SMALLINT NULL TRUE a reviewer ticked it, NULL nobody decided
approved_by         VARCHAR(64)   who ticked it
dealer_id           VARCHAR(64)
visit_date          DATE NULL
project_id          BIGINT NULL
floors_estimated    SMALLINT NULL   decoded from total_floor
floor_estimate_raw  SMALLINT NULL   total_floor as stored, undecoded
floor_estimate_alt  SMALLINT NULL   noofFloor, recorded and unused
project_count       SMALLINT NULL   how many project rows the dealer had
crm_current_stage   SMALLINT NULL   proCurrentStatus, for the cross-check
floors_observed     SMALLINT NULL
headline_floor      SMALLINT NULL
headline_stage      TEXT NOT NULL DEFAULT ''
headline_basis      TEXT NOT NULL DEFAULT ''   floor_stages | construction_stage | none
beyond_estimate     SMALLINT NULL
floor_stages        TEXT NOT NULL DEFAULT ''   the array, JSON
whole_building_stage TEXT NOT NULL DEFAULT ''  construction_stage, for comparison
note                TEXT NOT NULL DEFAULT ''
```

**`project_floors`** — the CRM lookup, cached per dealer:

```
dealer_id           VARCHAR(64) NOT NULL   PRIMARY KEY
read_at             TIMESTAMP NULL
project_id          BIGINT NULL
project_date        DATE NULL
total_floor_raw     SMALLINT NULL
floors_estimated    SMALLINT NULL
noof_floor          SMALLINT NULL
pro_current_status  SMALLINT NULL
project_count       SMALLINT NULL
account_type_id     SMALLINT NULL
message             TEXT NOT NULL DEFAULT ''
```

Lists flatten with `"; "` and never a comma — the same rule the other two
databases use, because the model writes sentences containing commas. `floor_stages`
is the one exception and is JSON, because it is an array of objects and a
delimiter cannot carry that.

Indexes: `floor_readings (dealer_id)`, `floor_readings (headline_stage)`,
`floor_readings (read_at)`.

**Two schema rules, both learned the hard way in this change.**

`beyond_estimate` and `approved` are stored as `SMALLINT NULL` and read back as a
real bool or None, never through the integer path. `int(float("False"))` raises
and falls back to None, which collapsed False into "never compared" — and those
are the two answers the column exists to separate. `BOOL_COLUMNS` is the list that
knows.

And the schema is written down twice — here and in the module's generated DDL —
so `tests/test_floor_stage.py` asserts they agree, the way
`tests/test_record_db.py` does for the record database. It also asserts that every
key the runner assembles onto a reading has a column to land in: `to_row` walks
the column list, so a key that is not a column is dropped on write with no error
at all. That is how `passed_gate` was being thrown away.

## 6. The questionnaire's new column, on an existing database

`floor_stages` is additive on `image_scenes`, and `CREATE TABLE IF NOT EXISTS`
will not add it to a table that already exists. Two things cover that, and both
are needed:

* `SceneRecordStore._ensure_columns` probes every column in `SCENE_COLUMNS` with a
  `LIMIT 0` and `ALTER`s in whatever is missing, once per process, on the first
  write. Verified: the log line `Added image_scenes.floor_stages to an older
  table` fires and the value round-trips.
* `scripts/postgres_init.sql` carries the explicit
  `ALTER TABLE image_scenes ADD COLUMN IF NOT EXISTS floor_stages ...` as well,
  because the app role may not own the table — and then only an admin running that
  file can add it.

**Nothing is back-filled.** No image read before the field existed was ever asked
the per-floor question, so those rows keep a blank cell and
`floor_stage.resolve` falls back to the whole-building `construction_stage`,
recording `headline_basis = 'construction_stage'` so the two are told apart.
Measured against the live corpus on 2026-09-01: 16 uploads pass the gate and every
one of them resolves on that fallback, because nothing has been re-ingested yet.
