# Image field spec

Derived from 979 free-form descriptions of a random 1,000-image sample
(`image_data/discovery/responses.jsonl`, seed 20260805, gemini-2.5-flash).

Every field below was **observed in the corpus**, not invented. The percentage on
a field is the share of the 979 records in which the model volunteered something
about it unprompted -- so it is a floor on how often the thing is present, never
a ceiling. The model mentions an attribute when it is noteworthy and stays silent
otherwise, which is why these columns have to be *asked for* on a second pass
rather than parsed out of the descriptions already on disk.

Marked `[ASK]` where a decision is not ours to make.

---

## A. Identity and provenance

Already known before any model call. Free.

| column | type | source |
|---|---|---|
| `image_id` | string | `"img-" + sha256(source_url)[:32]` |
| `source_url` | string | visit CSV |
| `dealer_id` | string | visit CSV |
| `post_user` | string | visit CSV |
| `entry_timestamp` | datetime | visit CSV |
| `visit_date` | date | visit CSV |
| `latitude` | float | visit CSV |
| `longitude` | float | visit CSV |
| `size_bytes` | int | fetch |
| `mime_type` | string | byte sniff |
| `content_sha256` | string | fetch -- exact-duplicate detection, free |

## B. What the picture is

The primary classifier. Everything downstream conditions on it.

| column | type | values | seen |
|---|---|---|---|
| `primary_subject` | enum | `construction_site`, `dealer_shop_exterior`, `dealer_shop_interior`, `material_stock`, `office_indoor`, `office_outdoor`, `person_only`, `document_or_screen`, `road_or_street`, `vehicle`, `farmland`, `other`, `unusable` | site 39%, shop 29%, office/indoor 19%, road 14%, document/screen 14%, farmland 5% |
| `secondary_subject` | enum, nullable | same vocabulary | -- |
| `setting` | enum | `outdoor`, `indoor`, `covered_outdoor`, `indeterminate` | 95% |
| `locale` | enum | `urban`, `semi_urban`, `rural`, `indeterminate` | in `setting`/`setting_type` |
| `subject_confidence` | enum | `high`, `medium`, `low` | -- |

Note the shape of the corpus: **fewer than half these images are construction
sites.** A schema built only for sites would have nothing to say about 60% of it.

## C. Construction state

Meaningful only when `primary_subject = construction_site` (or secondary).

| column | type | values | seen |
|---|---|---|---|
| `construction_present` | bool | | 85% family hit |
| `construction_stage` | enum | `not_started`, `excavation_foundation`, `structural_frame`, `walls_masonry`, `roofing_slab`, `plastering_finishing`, `complete`, `renovation`, `indeterminate` | 35% (213 distinct free-text values -- must be forced to enum) |
| `storeys_visible` | int, nullable | | `multi-story building` was the single commonest `building_type` |
| `scaffolding_present` | bool | | 13% |
| `formwork_present` | bool | | 0.9% |
| `equipment_present` | list | `mixer`, `crane`, `excavator_jcb`, `ladder`, `generator`, `hand_tools`, `none` | 16% |
| `work_activity` | enum | `active_work`, `idle`, `no_workers`, `indeterminate` | -- |

## D. Materials -- the business payload

For a steel producer this is the reason the corpus is worth reading at all.

| column | type | values | seen |
|---|---|---|---|
| `materials_present` | list | `tmt_bars_rods`, `steel_sections`, `steel_coils`, `wire_mesh`, `roofing_sheets`, `cement_bags`, `bricks`, `blocks`, `sand`, `aggregate_gravel`, `tiles`, `pipes`, `timber`, `paint`, `hardware`, `none` | 70% family hit |
| `steel_visible` | bool | | **29%** (bars/rebar) |
| `steel_form` | enum | `tmt_bars`, `coils`, `sections_angles`, `wire_mesh`, `sheets`, `mixed`, `none`, `indeterminate` | -- |
| `steel_quantity_band` | enum | `none`, `few_pieces`, `one_bundle`, `several_bundles`, `large_stock`, `indeterminate` | bands, not counts -- exact counts are not recoverable from a photo |
| `cement_bags_visible` | bool | | 3.8% |
| `cement_bag_band` | enum | `none`, `1_10`, `11_50`, `51_200`, `over_200`, `indeterminate` | -- |
| `bricks_visible` | bool | | **32.5%** |
| `sand_or_aggregate_visible` | bool | | 8.6% |

## E. Signage, text, brands -- the OCR payload

| column | type | values | seen |
|---|---|---|---|
| `text_present` | bool | | 62% family hit |
| `signboard_present` | bool | | 8.5% named explicitly |
| `signboard_text` | text | verbatim, no guessing | 6.7% |
| `shop_name_text` | text | verbatim | 4.7% |
| `text_language` | enum | `english`, `hindi`, `bengali`, `telugu`, `odia`, `tamil`, `other`, `mixed`, `none` | non-Latin script confirmed present (Telugu, Devanagari) |
| `text_legibility` | enum | `legible`, `partial`, `illegible`, `none` | -- |
| `brands_visible` | list, free text | brand names exactly as read | 51% family hit |
| `own_brand_visible` | bool | Shyam Steel | **49 records (5.0%)** |
| `competitor_brand_visible` | bool | | ACC 16, Dalmia 13, UltraTech 13, Tata 12, Bangur 9, Ambuja 6, JSW 5, Ramco 5, Jindal 5 |
| `gst_number_visible` | bool | | 1.9% `[ASK]` |
| `phone_number_visible` | bool | | 6.0% `[ASK]` |

`[ASK]` -- whether to *transcribe* phone numbers and GST numbers or only flag
their presence. Transcribing puts identifiers of real businesses in a flat file.
Default taken here: **flag only, do not transcribe.**

## F. People

| column | type | values | seen |
|---|---|---|---|
| `people_count` | int | 0-N | 73%; observed 0-6, mode 1 (283), then 2 (236), 0 (102) |
| `is_selfie` | bool | | 37.5% mentioned, 94% of those `yes` |
| `faces_visible_count` | int | | -- |
| `people_activity` | enum | `working`, `posing_for_camera`, `standing_idle`, `sitting`, `walking`, `none`, `indeterminate` | -- |
| `ppe_observed` | list | `helmet`, `hi_vis_vest`, `gloves`, `boots`, `mask`, `none`, `indeterminate` | 4.6% -- genuinely rare in this corpus |
| `primary_person_gender` | enum | `male`, `female`, `indeterminate` | 23%; 222 male / 7 female `[ASK]` |

`[ASK]` -- two open questions here:

1. **Gender.** The discovery prompt forbids identity inference; gender sits on
   that line. Included because the corpus answered it 229 times, but it is a
   policy call, not a technical one. Drop it and nothing else changes.
2. **Per-person detail.** 275 of 979 records enumerate people individually --
   `person_0_clothing`, `person_1_activity`, up to `person_6_*`. That is variable
   cardinality and does not fit fixed columns. Two options: aggregate only (the
   table above), or a second file `image_people.csv` keyed
   `(image_id, person_index)` with clothing, clothing colour, pose, activity,
   headwear, facial hair. Recommendation: **aggregate now, per-person file only
   if the fraud logic will actually read it.**

## G. Capture conditions

These feed similarity and same-place reasoning: two photos of one location on one
day should agree on them.

| column | type | values | seen |
|---|---|---|---|
| `lighting_condition` | enum | `daylight_bright`, `daylight_overcast`, `indoor_natural`, `indoor_artificial`, `dusk_dawn`, `night_artificial`, `dark` | **99.3%** -- the single most reliably reported attribute (81 distinct free-text values) |
| `time_of_day_estimate` | enum | `morning`, `midday`, `afternoon`, `evening`, `night`, `indeterminate` | 1.7% named, but derivable from lighting + shadows |
| `sky_condition` | enum | `clear`, `partly_cloudy`, `overcast`, `hazy`, `not_visible` | 24%; overcast 82, cloudy 54, clear 26 |
| `weather_signs` | enum | `dry`, `wet_or_rain`, `fog`, `dusty`, `indeterminate` | 8% |
| `ground_surface` | enum | `concrete`, `tiled`, `soil_earth`, `mud`, `gravel`, `asphalt`, `grass`, `sand`, `indoor_floor`, `indeterminate` | 60% family hit |
| `vegetation_present` | bool | | 33% |
| `shadows_visible` | bool | | 4.7% -- cross-check on `time_of_day_estimate` |

## H. Image technical and tamper signals -- the fraud payload

| column | type | values | seen |
|---|---|---|---|
| `image_orientation` | enum | `portrait`, `landscape`, `rotated_90cw`, `rotated_90ccw`, `upside_down`, `tilted` | **75%**; portrait 396, landscape 170, vertical 71, rotated 29, tilted 23, upside down 14 |
| `image_quality` | enum | `sharp`, `slightly_soft`, `blurry`, `very_blurry` | 78% family hit |
| `exposure` | enum | `normal`, `overexposed`, `underexposed`, `backlit` | 20% |
| `focus_subject` | text | what the frame is actually about | 28% |
| `image_usable` | bool | is there anything to judge at all | 2.2% named |
| `watermark_present` | bool | | **8.2%** |
| `watermark_text` | text | verbatim | -- |
| `timestamp_overlay_present` | bool | | **6.2%** |
| `timestamp_overlay_text` | text | verbatim | -- |
| `rephotograph_suspected` | bool | photo of a screen or a printed photo | **3.6%** |
| `mirrored_text_present` | bool | front-camera artefact | **2.2%** |

`timestamp_overlay_text` is the highest-value single field in this table: it can
be compared against `entry_timestamp` from the visit CSV, and a disagreement is
evidence no image vector can give you.

## I. Model bookkeeping

| column | type |
|---|---|
| `description` | text -- median 815 chars, range 233-1317. This is the field worth embedding. |
| `observation_count` | int (median 23) |
| `vision_model` | string |
| `prompt_tokens` / `output_tokens` / `thought_tokens` / `total_tokens` | int |
| `cost_usd` | float |
| `finish_reason` | string -- `MAX_TOKENS` means the row is incomplete, not empty |
| `analyzed_at` | datetime |

---

## Why a second pass is required

The columns above cannot be filled from `responses.jsonl`:

* **Presence bias.** A missing attribute is not a negative. `is_selfie` was
  mentioned in 37.5% of records and was `yes` in 94% of those -- the model speaks
  up when it is a selfie and says nothing when it is not, so blank means
  "unstated", not "no". Every `*_present` field has this shape.
* **Value spread.** `construction_stage`: 213 distinct values in 343
  observations. `lighting_condition`: 81 in 976. `building_type`: 117 in 331.
  Normalising that after the fact is guesswork; asking for an enum is not.

Pass 2 sends the same images with these fields as a **required** `responseSchema`
with closed enums, so every image answers every question and blank means blank.

Cost, measured not estimated: pass 1 averaged 1,131 input and 976 output tokens
per image at $2.69 for 969 images.

**Superseded by measurement.** The projection here was 300-500 output tokens and
$1.20-$1.60 per 1,000. Actual, over 145 answers including 50 through the live
ingest API: **600 output tokens median, 2,404 input, and $2.28 per 1,000** across
all three billable calls. The two embeddings are 1% of that; 96% is the vision
call. See `docs/vision_probe_findings.md` for the full split, the truncation
failure that made the first reported figure too low, and the schema bounds that
now cap the worst case at 1,542 output tokens.

Two changes to this spec came out of those runs:

* **`focus_subject` was dropped.** Free text, never used in the embedded scene
  text, and duplicating `primary_subject` + `description`. 56 fields, 55 now.
* **Every free-text field and every array is bounded in the schema**, at just
  above observed p95 rather than at a round number. An unbounded array was the
  hole a decoder repetition loop escaped through.

The spec is implemented in `app/core/image_fields.py`, which is the single source
of truth for the prompt, the response schema, the CSV header and the scene text.
Both `scripts/extract_fields.py` and the live ingest read it, so a row produced by
the batch script and a row produced by `POST /api/v1/main/ingest` are the same row.
