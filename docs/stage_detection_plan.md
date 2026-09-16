# Stage detection — what changed, and what is parked

Written 2026-09-01, alongside the change that gave the construction stage its own
screen and took it off the verdict.

## What was done

**The ladder was renamed, and not compatibly.** `app/core/stage_model.LADDER` is
now:

```
not_started → excavation_foundation → plinth → structural_frame → slab_cast
            → plaster_finishing → complete
```

Against the old one: `plinth` is new and sits between the foundation and the
frame, `walls_masonry` is gone, `roofing_slab` → `slab_cast`, and
`plastering_finishing` → `plaster_finishing`. Still seven rungs, so
`STAGE_COUNT`, every `stage_count` on the wire and the four-stage collapse all
keep their shape. `renovation` and `indeterminate` are still the two values off
the ladder.

**There is no alias table, deliberately.** `stage_model` could have mapped the old
spellings on read. It does not: an alias is invisible, it makes the stored value
and the reported value differ for ever, and one of the three mappings is a
judgement rather than a rename. So an already-read image has **no position on the
ladder** until the stored values are rewritten, and
`tests/test_stage_model.py::test_the_renamed_rungs_are_gone_and_not_aliased` pins
exactly that.

**The stage came off the verdict.** Seven fields left
`app/core/verdict_model.FIELDS`, `scene_verdict.DERIVED_FIELDS`, the
`image_comparisons` DDL, the `ComparisonJudgement` response model and the
`image_comparisons_idx_stage` index: `stage`, `stage_basis`, `stage_confidence`,
`indicators`, `stage_days`, `floor_level`, `floor_level_note`. The
`?stage=` filter on `GET /compare` went with them. A verdict is 23 fields now,
17 of them derived.

`progress` **stayed**, and so did its `not_progressing` flag — that was a
deliberate call. It is not a reading of the building but one of the four grounds
for review, and it reads `image_fields.construction_stage` on each side directly
rather than a `stage` column of its own, so removing the column left it working
untouched.

**The new screen** is `frontend/src/pages/StageDetectionPage.jsx`, in the rail's
**Demo** section under Verdict. It draws the ladder, the corpus-wide mix by month
(`GET /progress/summary`, one local `GROUP BY`, free), and one account's derived
sites with their vote, drop reasons, four-stage reading and timeline
(`GET /progress/dealer`, two indexed MySQL lookups, asked on a button and never
on a clock). `forecast` is not asked for — it is the only part of that route that
spends anything.

## Consequence worth knowing: `envelope` is unreachable under an RCC frame

`walls_masonry` was what made the four `SLOT_RUNGS` tables differ from each other,
and its removal leaves exactly one divergence: `slab_cast` is `structure` under
`rcc_frame` (the slab is cast with the skeleton) and `envelope` under everything
else (it lands on walls that already stand).

So under an RCC frame **no rung maps to `envelope` at all**. Closing in a framed
building is the infill masonry between standing frames, and the current ladder has
no rung for it — `structural_frame` is the frame going up, `plaster_finishing` is
a building already closed. A framed site therefore reads substructure → structure
→ finishing, and `envelope` appears only in `remaining_slots`, which is where the
forecast needs it.

This is stated rather than patched. Mapping the slab to `envelope` to fill the gap
would report a framed building as closed in the moment its skeleton was finished,
which is worse than a stage that is not separately observable. If it needs
closing, the honest fix is a rung on the ladder for infill/openings — a schema
change and a re-read, not a table edit.

## Parked, in the order it was raised

### 1. Rewrite the stored stage values — script written, NOT run

`scripts/rename_construction_stages.py`. Dry run by default; `--apply` writes
inside one transaction:

```
roofing_slab          →  slab_cast            a rename
plastering_finishing  →  plaster_finishing    a rename
walls_masonry         →  structural_frame     a judgement
```

The third is the one to argue with. The old ladder split the load-carrying work in
two (frame < walls < slab); the current one does not — raising load-bearing walls
*is* `structural_frame`, and infill between standing frames is not a rung. A
stored row cannot tell those two apart, so both land on the rung that is honest
for the first and one rung early for the second. Early rather than late on
purpose: a site reported further along than it is reads as progress that did not
happen, and `derive_progress` calls that `regressed` on the next visit, putting a
genuine visit on a reviewer's worklist.

`plinth` can only ever appear on an image read **after** this change. Nothing
invents one for an older row.

The same script has `--drop-verdict-stage-columns`, which is separate and
destructive: the seven dead columns still exist on the live `image_comparisons`
and still hold what pre-change rows said. Nothing reads them, every insert works
without naming them, and they cost only disk. Take a dump before dropping.

**Not run here.** Whether it runs at all depends on the next item.

### 2. Take Pinecone out of the project — **done, 2026-09-16**

Raised 2026-09-01, deferred, then done. It was already half-gone in effect: the
live index is 3,072-dimensional against a config that says 1,536, so every
Pinecone store raised at construction, and the free tier's 1 GB monthly read cap
was spent, so `list`/`fetch`/`query` returned 429. `VECTOR_BACKEND` was already
running `postgres` only.

It was deletion rather than migration, as expected: `PineconeVectorStore`,
`DualVectorStore` and `MirrorWriteError`; `VECTOR_BACKEND`, `VECTOR_READ_BACKEND`,
`VECTOR_MIRROR_STRICT` and every `PINECONE_*` setting; the two config-manager
keys and their `global_config.sql` rows; the `pinecone` dependency;
`scripts/mirror_vectors.py`; `scripts/ingest_visits.py`'s upsert half;
`tests/test_vector_store.py` and the two-backend tests; and
`docs/setup/pinecone_mysql_sync.md`.

The one check the note asked for came out clean: the metadata filters callers
build (`app/core/geo.py`'s bounding box, the `source` and enum equality filters)
are all flat field conditions, which `matches_filter` in
`app/core/vector_store_pg.py` implements and refuses loudly rather than silently
widening. `$and`/`$or` are still unimplemented and still raise.

One behaviour change fell out of it: **`RECORD_DB_HOST` is now required**, because
the vectors have nowhere else to live. `Settings` refuses a blank one at startup.

### 3. Move wholly onto Gemini

Stated as the direction: "we are going to be doing different things, gonna be
using Gemini altogether". Nothing has been designed against it yet. It is the
reason item 1 is parked rather than run — if the corpus is re-read by a different
model against a different questionnaire, rewriting three strings in the old rows
buys nothing, and the rewrite should happen as part of that re-read or not at all.

Worth carrying into that design, because all three are measured and all three
would otherwise be rediscovered:

* `embedContent` ignores prompts — a text part returns no answer and drags the
  image vector to 0.75 cosine.
* Vision output is ~67% of the measured $0.002828/image.
* The judge prompt is load-bearing: every "this is not fraud" rule added to it
  dropped duplicate detection from 18/19 to 1–5/19. Measured three times, all
  reverted.
