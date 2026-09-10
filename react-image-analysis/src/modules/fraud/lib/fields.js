/**
 * The columns each table can show.
 *
 * Field names come from `app/core/image_fields.py` — FIELDS is the source of
 * truth on the server, and every name here is one of its 55. The grouping and
 * the human labels are this screen's own: the server has no opinion about
 * which of them a reviewer wants side by side.
 *
 * A column is `[name, kind, label]`. `kind` decides alignment, formatting and
 * whether a null is drawn as an em dash or as a badge — see lib/format.js.
 */

/** Metafield groups, in the order the column picker offers them. */
export const GROUPS = [
  [
    "identity",
    "Identity",
    [
      ["candidate_image_id", "id", "Image"],
      ["candidate_rank", "rank", "Rank"],
      ["candidate_ingested_at", "date", "Ingested"],
    ],
  ],
  [
    "scores",
    "Similarity",
    [
      ["image_score", "score", "Image similarity"],
      ["agreement", "score", "Field agreement"],
      ["combined_score", "score", "Combined"],
    ],
  ],
  [
    "subject",
    "Subject & setting",
    [
      ["primary_subject", "enum", "Primary subject"],
      ["secondary_subject", "enum", "Secondary subject"],
      ["setting", "enum", "Setting"],
      ["locale", "enum", "Locale"],
      ["subject_confidence", "enum", "Confidence"],
    ],
  ],
  [
    "construction",
    "Construction state",
    [
      ["construction_present", "bool", "Construction present"],
      ["construction_stage", "enum", "Stage"],
      ["storeys_visible", "num", "Storeys"],
      ["scaffolding_present", "bool", "Scaffolding"],
      ["formwork_present", "bool", "Formwork"],
      ["equipment_present", "list", "Equipment"],
      ["work_activity", "enum", "Work activity"],
    ],
  ],
  [
    "materials",
    "Materials & steel",
    [
      ["materials_present", "list", "Materials"],
      ["steel_visible", "bool", "Steel visible"],
      ["steel_form", "enum", "Steel form"],
      ["steel_quantity_band", "enum", "Steel quantity"],
      ["cement_bags_visible", "bool", "Cement bags"],
      ["cement_bag_band", "enum", "Bag band"],
      ["bricks_visible", "bool", "Bricks"],
      ["sand_or_aggregate_visible", "bool", "Sand / aggregate"],
    ],
  ],
  [
    "signage",
    "Signage, brands, text",
    [
      ["text_present", "bool", "Text present"],
      ["signboard_present", "bool", "Signboard"],
      ["signboard_text", "text", "Signboard text"],
      ["shop_name_text", "text", "Shop name"],
      ["text_language", "enum", "Language"],
      ["text_legibility", "enum", "Legibility"],
      ["brands_visible", "list", "Brands"],
      ["own_brand_visible", "bool", "Own brand"],
      ["competitor_brand_visible", "bool", "Competitor brand"],
      ["gst_number_visible", "bool", "GST number"],
      ["phone_number_visible", "bool", "Phone number"],
    ],
  ],
  [
    "people",
    "People & PPE",
    [
      ["people_count", "num", "People"],
      ["is_selfie", "bool", "Selfie"],
      ["faces_visible_count", "num", "Faces"],
      ["people_activity", "enum", "Activity"],
      ["ppe_observed", "list", "PPE"],
      ["primary_person_gender", "enum", "Presentation"],
    ],
  ],
  [
    "capture",
    "Capture conditions",
    [
      ["lighting_condition", "enum", "Lighting"],
      ["time_of_day_estimate", "enum", "Time of day"],
      ["sky_condition", "enum", "Sky"],
      ["weather_signs", "enum", "Weather"],
      ["ground_surface", "enum", "Ground"],
      ["vegetation_present", "bool", "Vegetation"],
      ["shadows_visible", "bool", "Shadows"],
    ],
  ],
  [
    "technical",
    "Tamper signals",
    [
      ["image_orientation", "enum", "Orientation"],
      ["image_quality", "enum", "Quality"],
      ["exposure", "enum", "Exposure"],
      ["image_usable", "bool", "Usable"],
      ["watermark_present", "bool", "Watermark"],
      ["watermark_text", "text", "Watermark text"],
      ["timestamp_overlay_present", "bool", "Timestamp overlay"],
      ["timestamp_overlay_text", "text", "Overlay text"],
      ["rephotograph_suspected", "bool", "Rephotograph"],
      ["mirrored_text_present", "bool", "Mirrored text"],
    ],
  ],
  [
    // The visit each photograph was logged for, joined out of `dealerhistory` on
    // the S3 link at match time. This group is the argument: a similarity score
    // says two selfies are the same photograph, and only these columns say
    // whether that is one visit filed twice or one picture reused for two.
    "visit",
    "The visit",
    [
      ["distance_m", "distance", "Distance apart"],
      ["days_apart", "days", "Days apart"],
      ["visit_date", "date", "Visit date"],
      // When the selfie was actually uploaded, to the minute. `visit_date` is
      // the day the visit is filed under and is often just a date; this is the
      // clock time, and two photographs uploaded four minutes apart are a
      // different finding from two uploaded on the same day.
      ["visit_entry_timestamp", "date", "Uploaded at"],
      ["visit_dealer_id", "id", "Dealer"],
      ["visit_post_user", "id", "Field user"],
      ["visit_location", "text", "Location"],
      ["visit_latitude", "num", "Latitude"],
      ["visit_longitude", "num", "Longitude"],
    ],
  ],
  ["prose", "Description", [["description", "text", "Description"]]],
  [
    "record",
    "Ingest record",
    [
      ["source_url", "id", "Source URL"],
      // True when this candidate came from the very link being checked — it is
      // already in the corpus, and a 1.0000 against it is the image finding
      // itself rather than a duplicate. Decided on the URL, never on the image
      // id: ids are content hashes, so a *different* link holding the same
      // photograph shares the id and is a genuine duplicate.
      ["same_url", "bool", "Same link"],
      ["mime_type", "id", "MIME type"],
      ["size_bytes", "num", "Size"],
      ["dimensions", "num", "Dimensions"],
      ["scene_status", "enum", "Scene status"],
      ["vision_model", "id", "Vision model"],
      ["total_tokens", "num", "Tokens"],
      ["cost_usd", "num", "Cost"],
    ],
  ],
];

/** Every metafield column, flat, in group order. */
export const ALL_COLUMNS = GROUPS.flatMap((group) => group[2]);

/**
 * The groups that describe the *photograph* — what the vision probe read off it.
 *
 * Filtered out of `GROUPS` rather than written again, so the questionnaire has
 * one definition and the two screens showing it cannot drift apart. What is left
 * out is everything about the comparison — identity, scores, the visit, the
 * ingest record — because those differ between a match and an area search and
 * each screen names its own.
 */
const SCENE_GROUP_IDS = [
  "subject",
  "construction",
  "materials",
  "signage",
  "people",
  "capture",
  "technical",
  "prose",
];
export const SCENE_GROUPS = GROUPS.filter(([id]) => SCENE_GROUP_IDS.includes(id));

/**
 * The Side by side table: one row per photograph in the circle.
 *
 * The same 55-field questionnaire as the match screen, over a different pair of
 * leading groups. An area search has no query image, so there is no `agreement`
 * and no `combined_score`; and every row's *own* visit is the fact being read
 * rather than its distance from somebody else's, so `visit_date` is a date here
 * and not a `days_apart`.
 */
export const AREA_GROUPS = [
  [
    "photo",
    "This photograph",
    [
      ["score", "score", "How alike"],
      ["distance_m", "distance", "Distance from centre"],
      ["note", "text", "Note"],
      ["image_id", "id", "Image"],
      ["indexed", "bool", "In the corpus"],
    ],
  ],
  [
    "visit",
    "The visit",
    [
      ["visit_date", "date", "Visit date"],
      ["visit_entry_timestamp", "date", "Logged at"],
      ["visit_post_user", "id", "Field user"],
      ["visit_dealer_id", "id", "Dealer"],
      ["visit_location", "text", "Place"],
      ["visit_latitude", "num", "Latitude"],
      ["visit_longitude", "num", "Longitude"],
      ["source_url", "id", "Source URL"],
    ],
  ],
  ...SCENE_GROUPS,
];

/** Every column the Side by side table can show, flat. */
export const AREA_ALL_COLUMNS = AREA_GROUPS.flatMap((group) => group[2]);

/**
 * What that table shows before anyone touches the picker: the columns it had
 * when it was a fixed table, plus the two scene fields that answer "is this even
 * the same kind of place" — which is the question asked before any of the other
 * fifty-three.
 */
export const AREA_DEFAULT_COLUMNS = [
  "score",
  "distance_m",
  "visit_date",
  "visit_entry_timestamp",
  "visit_post_user",
  "visit_dealer_id",
  "primary_subject",
  "setting",
  "note",
];

/**
 * What the candidate table shows before anyone touches the column picker.
 *
 * Identity, the two scores that decide the ranking, and the five fields that
 * answer "is this even the same kind of place" — which is the question a
 * reviewer asks before any of the other fifty.
 */
export const DEFAULT_COLUMNS = [
  "candidate_image_id",
  "candidate_rank",
  "image_score",
  "combined_score",
  // Ahead of the scene fields, because they are what turns a score into a
  // finding. 0.97 between two selfies logged at one dealer on one afternoon is
  // a filing error; 0.97 between two logged three weeks and forty kilometres
  // apart is a reused photograph. The similarity is the same number in both.
  "distance_m",
  "days_apart",
  "visit_date",
  // The clock time, beside the day. `days_apart` is whole days, so two uploads
  // on one afternoon and two uploads twelve hours apart both read "same day";
  // this is the column that separates them, and it is on by default because it
  // is asked on every row rather than looked up on one.
  "visit_entry_timestamp",
  "primary_subject",
  "setting",
  "locale",
];

/** Columns that stay visible under "only fields that differ" — the query has
 *  no value for these, so "differs from the query" is not a question they can
 *  answer, and hiding them would leave rows with nothing to identify them. */
export const IDENTITY_COLUMNS = [
  "candidate_image_id",
  "candidate_rank",
  "image_score",
  "agreement",
  "combined_score",
];

/** The ingest run table. Names match URL_COLUMNS in app/core/url_record.py. */
export const URL_COLUMNS = [
  ["image_id", "id", "Image"],
  ["status", "badge", "Status"],
  ["source_url", "id", "Source URL"],
  ["ingested_at", "date", "Ingested"],
  ["mime_type", "id", "MIME type"],
  ["size_bytes", "num", "Size"],
  ["vector_indexed", "bool", "Vector"],
  ["dimensions", "num", "Dimensions"],
  ["total_tokens", "num", "Tokens"],
  ["cost_usd", "num", "Cost"],
  ["message", "text", "Message"],
];

/**
 * The check-run table: one row per link, as `VisitCheckResult` returns it.
 *
 * `status` and `verdict` are two different facts and both are columns: a link can
 * be skipped (never checked), error (never downloaded), or checked — and only a
 * checked link has a verdict. Folding the two into one cell would make "ignored
 * as a repeat" and "found nothing" the same word.
 */
export const CHECK_COLUMNS = [
  ["source_url", "id", "Link"],
  ["status", "badge", "Status"],
  ["verdict", "badge", "Verdict"],
  // Where the match was found, and it is not a detail: "corpus" means the
  // picture was indexed on some earlier day, "batch" means it was submitted
  // twice inside this one window — which the corpus search cannot see at all,
  // because a check indexes nothing.
  ["matched_in", "badge", "Found in"],
  ["best_score", "score", "Closest"],
  ["threshold", "score", "Bar"],
  ["closest_image_id", "id", "Closest image"],
  ["closest_url", "id", "Closest URL"],
  ["closest_ingested_at", "date", "Ingested"],
  ["agreement", "score", "Agreement"],
  ["total_candidates", "num", "Candidates"],
  ["indexed", "bool", "Indexed"],
  ["query_image_id", "id", "Query image"],
  ["message", "text", "Message"],
];

/**
 * The fraud-results table: one row per check, read back out of the match log.
 *
 * Close to HISTORY_COLUMNS and deliberately not the same. History answers "what
 * has run"; this answers "what did we find", so the band leads, the scores sit
 * next to it, and the ids come last — a reviewer scanning this column-first is
 * looking for the flagged rows, not for a match_id.
 */
export const FRAUD_COLUMNS = [
  ["band", "badge", "Finding"],
  ["matched_in", "badge", "Found in"],
  ["best_score", "score", "Closest"],
  ["threshold", "score", "Bar"],
  ["query_url", "id", "Checked link"],
  ["candidate_url", "id", "Matched against"],
  ["candidate_ingested_at", "date", "Ingested"],
  ["checked_at", "date", "Checked"],
  ["total_candidates", "num", "Candidates"],
  ["ranked_by", "id", "Ranked by"],
  ["query_image_id", "id", "Query image"],
  ["candidate_image_id", "id", "Closest image"],
  ["match_id", "id", "Match"],
  ["cost_usd", "num", "Cost"],
];

/**
 * The auto-watch table: one row per **upload the watcher picked up**.
 *
 * Not one row per verdict, and that is the difference from every other table
 * here. The verdicts are ordinary saved comparisons and appear on the Verdict
 * screen; this answers the question that has no other home — *what happened to
 * the photograph that just came in*. So the fraud call leads, the counts that
 * say how hard it looked come next, and what it cost is last.
 *
 * `status` is beside the finding rather than buried, because on this screen the
 * two are read together: `no_circle` means the watcher looked and could not
 * check — no GPS fix on the visit, or nothing else filed near it — and a blank
 * finding on such a row is honest rather than reassuring.
 */
export const AUTO_COLUMNS = [
  ["worst_fraud", "badge", "Finding"],
  ["status", "badge", "Outcome"],
  ["stage", "id", "Stage"],
  ["flagged", "num", "Flagged"],
  ["top_similarity", "score", "Closest"],
  ["worst_verdict", "badge", "Pair"],
  ["dealer_id", "id", "Dealer"],
  ["visit_date", "date", "Visited"],
  ["detected_at", "date", "Picked up"],
  ["in_radius", "num", "In the circle"],
  ["compared", "num", "Compared"],
  ["judged", "num", "Judged"],
  ["embedded", "num", "Added"],
  ["embed_wrong_kind", "num", "Wrong account kind"],
  ["post_user", "id", "Logged by"],
  ["location", "id", "Where"],
  ["radius_m", "num", "Radius (m)"],
  ["cost_usd", "num", "Cost"],
];

/** The history table: one row per check, folded from MATCH_COLUMNS. */
export const HISTORY_COLUMNS = [
  ["checked_at", "date", "Checked"],
  ["match_id", "id", "Match"],
  ["query_image_id", "id", "Query image"],
  ["query_url", "id", "Query URL"],
  ["candidate_image_id", "id", "Closest image"],
  ["candidate_url", "id", "Closest URL"],
  ["total_candidates", "num", "Candidates"],
  ["best_score", "score", "Closest"],
  ["verdict", "badge", "Verdict"],
  ["ranked_by", "id", "Ranked by"],
  ["total_tokens", "num", "Tokens"],
  ["cost_usd", "num", "Cost"],
];
