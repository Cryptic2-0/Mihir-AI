"""The saved verdicts: one row per pair of photographs a reviewer compared.

Side by side was, until now, a screen with no memory. A reviewer picked two
photographs, decided, and closed the tab -- and the decision existed nowhere. The
match log records what the *service* compared; nothing recorded what a person
did, which is the half an auditor actually asks about.

**Keyed on the pair, not on the press.** `comparison_id` is a hash of the two
link keys **sorted**, so A-against-B and B-against-A are one row and pressing
Save twice updates rather than filling the table with duplicates of one decision.
That is the URL log's rule -- last write wins on a stable key -- and it is right
here for the same reason: what is worth keeping is the current verdict on a pair,
not a stack of identical ones.

`first_saved_at` is the exception. It is written on insert and deliberately left
out of the update, so a pair re-checked in August still shows when somebody first
looked at it in June.

**Ordered newest first**, which is the opposite of the other three logs. They are
append logs read forward; this is a worklist, and the row a reviewer wants is the
one they just saved.

**The third layer's answer is on this row too**, in columns generated from
`app/core/verdict_model.FIELDS` -- so a field added to that questionnaire becomes
a column here with no second edit, exactly as `app/core/scene_record.py` is
generated from the image questionnaire. Three of the older columns changed
meaning when layer three arrived and none of them changed name:

  * `verdict` is now what the *model* decided, in the same five words it always
    held, so the index and the Verdict screen's filters are untouched.
  * `band` and `band_bar` are new, and hold what the three fixed bars would have
    said. Kept on every row so the two can be set against each other.
  * `decided_by` says which of them `verdict` came from -- `judgement` or
    `thresholds`. With `JUDGE_ENABLED` off every row reads `thresholds` and the
    layer-three columns are blank, which is the pre-layer-three table exactly.

The table is made by `migrations/record/0001_baseline.sql`, applied at start-up
(app/core/migrations.py); this module assumes it is there.
`tests/test_record_db.py` compares it with `scripts/postgres_init.sql`.
"""
import hashlib
import json
import logging
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional

from app.core.record_db import get_record_db
from app.core.url_record import url_key
from app.core.verdict_model import FIELDS as VERDICT_SPEC
from app.core.verdict_model import FLAG_RULES, VERDICT_FIELDS

logger = logging.getLogger(__name__)

__all__ = [
    "COMPARISON_COLUMNS",
    "ComparisonRecordStore",
    "JUDGE_COLUMNS",
    "LIST_SEPARATOR",
    "TABLE",
    "comparison_id",
    "get_comparison_record_store",
    "normalise",
    "reset_comparison_record_store",
    "to_row",
]

MAX_URL_LENGTH = 2048
MAX_MESSAGE_LENGTH = 1000
MAX_NOTE_LENGTH = 1000

# The same separator `app/core/scene_record.py` flattens a list with, and for the
# same measured reason: a model writes items containing commas, so splitting a
# re-read cell on "," turns one indicator into two.
LIST_SEPARATOR = "; "

TABLE = "image_comparisons"

# How the judgement was obtained, as opposed to what it said. Kept apart from the
# answer's own fields because these are about the call and would be meaningless
# on a row `JUDGE_ENABLED` never touched.
JUDGE_COLUMNS = [
    # NULL means layer three never ran; 0 means it ran and could not answer,
    # which are different rows and only the second has an `unavailable` reason.
    "judged",
    "judge_unavailable",
    "judge_model",
    "judge_cost_usd",
    "judge_elapsed_ms",
    "judge_tokens",
    "judge_truncated",
    # What the dossier could not include, as one flattened list. On the row and
    # not only in the log, because a `no_evidence` reached without the visit
    # table is a weaker finding than one reached with it.
    "judge_gaps",
    "judge_images_sent",
    "judge_neighbours",
]

COMPARISON_COLUMNS = [
    "comparison_id",
    "compared_at",
    "first_saved_at",
    "dealer_id",
    # The two photographs. The links are the pictures themselves, which is what
    # the Verdict screen draws; the image ids are the join back into the corpus
    # and are deliberately dropped by the response model.
    "left_url",
    "right_url",
    "left_url_sha256",
    "right_url_sha256",
    "left_image_id",
    "right_image_id",
    # The result.
    "similarity",
    "verdict",
    "bar",
    "decided_by",
    # What the arithmetic would have said, beside what was decided.
    "band",
    "band_bar",
    "same_threshold",
    "place_threshold",
    "close_threshold",
    # What the visit table said, which is what makes the result legible.
    "left_visit_date",
    "right_visit_date",
    "left_post_user",
    "right_post_user",
    "left_dealer_id",
    "right_dealer_id",
    "distance_m",
    "days_apart",
    # The processing.
    "elapsed_ms",
    "cost_usd",
    "method",
    "message",
    # The third layer: how the call went, then what it said.
    *JUDGE_COLUMNS,
    *VERDICT_FIELDS,
    # The person.
    "reviewer",
    "note",
]

URL_COLUMNS = ("left_url", "right_url")
KEY_COLUMNS = ("comparison_id", "left_url_sha256", "right_url_sha256")
SCORE_COLUMNS = (
    "similarity", "bar", "band_bar", "same_threshold", "place_threshold", "close_threshold",
)
TIMESTAMP_COLUMNS = ("compared_at", "first_saved_at")

# Derived from the layer-three field list, so the column types cannot disagree
# with what `verdict_model.coerce` produces.
_VERDICT_BY_NAME = {spec["name"]: spec for spec in VERDICT_SPEC}
VERDICT_LIST_COLUMNS = tuple(
    name for name, spec in _VERDICT_BY_NAME.items() if spec["kind"] == "list"
)
VERDICT_INT_COLUMNS = tuple(
    name for name, spec in _VERDICT_BY_NAME.items() if spec["kind"] == "int"
)
VERDICT_NUMBER_COLUMNS = tuple(
    name for name, spec in _VERDICT_BY_NAME.items() if spec["kind"] == "number"
)

INT_COLUMNS = (
    "days_apart", "judge_tokens", "judge_images_sent", "judge_neighbours",
    *VERDICT_INT_COLUMNS,
)
# Stored as SMALLINT and read back as a real bool or None. NULL is load bearing
# on `judged`: see JUDGE_COLUMNS.
BOOL_COLUMNS = ("judged", "judge_truncated")
FLOAT_COLUMNS = ("judge_cost_usd", *VERDICT_NUMBER_COLUMNS)


# `first_saved_at` is not in the SET list -- see the module docstring. Everything
# else is overwritten, because a re-check of the same pair is the current answer
# about it.
_UPDATED = [c for c in COMPARISON_COLUMNS if c not in ("comparison_id", "first_saved_at")]

_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(COMPARISON_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(COMPARISON_COLUMNS))}) "
    f"ON CONFLICT (comparison_id) DO UPDATE SET "
    + ", ".join(f"{column} = EXCLUDED.{column}" for column in _UPDATED)
)

# Newest first. A worklist, not an append log -- see the module docstring. The
# key breaks the tie because `compared_at` is second-precision and two saves in
# one second are ordinary.
_ORDER_BY = "ORDER BY compared_at IS NULL, compared_at DESC, comparison_id ASC"


# --- the flagged filter, generated from the rules ------------------------------
#
# Written as SQL rather than by reading the table and calling `verdict_model
# .flags_for` on each row, and the reason is paging: the screen asks for twenty
# flagged rows out of however many thousand are stored, and a filter applied after
# the read cannot honour that. `tests/test_comparison_api.py` checks the two agree
# on the same rows, which is the guard that matters -- one definition, two
# implementations of it, asserted equal.


def _rule_predicate(rule: Dict[str, Any]) -> tuple:
    """One rule as `(sql, params)`. True when any of its columns holds a trigger.

    `LOWER(TRIM(...))` and not a bare comparison: these columns are `TEXT NOT
    NULL DEFAULT ''`, so a row written before the question was asked holds the
    empty string, and a rule must not match it.

    **Literals, not parameters** (2026-11-30). The partial index
    `image_comparisons_idx_flagged` (migration 0008) is used only when a query
    states its predicate word for word, and a `$1` never does. The values are
    code constants from `FLAG_RULES`, and each is checked to be a plain word
    before it is written into SQL.
    """
    values = []
    for value in rule["values"]:
        value = str(value).lower()
        if not re.fullmatch(r"[a-z_]+", value):
            raise ValueError(f"flag value {value!r} is not a plain word")
        values.append(f"'{value}'")
    tests = [f"LOWER(TRIM({column})) IN ({', '.join(values)})" for column in rule["columns"]]
    return f"({' OR '.join(tests)})", []


def _flag_predicate(key: Optional[str] = None) -> tuple:
    """True for a row raising **any** reason, or one named one.

    `key` narrows it to a single rule, which is what the Verdict screen's reason
    filter asks for. Generated from the same table as the any-of predicate, so
    "rows raising this reason" and the counter beside it cannot disagree — the
    counter in `flag_mix` is `_rule_predicate` on the same rule.

    An unknown key is caller error and raises here rather than quietly returning
    everything: a filter that silently ignores what it was asked for shows a
    reviewer the wrong worklist and says nothing about it.
    """
    rules = FLAG_RULES
    if key:
        rules = tuple(rule for rule in FLAG_RULES if rule["key"] == key)
        if not rules:
            raise ValueError(f"no flag rule named {key!r}")
    parts, params = [], []
    for rule in rules:
        sql, values = _rule_predicate(rule)
        parts.append(sql)
        params += values
    return f"({' OR '.join(parts)})", params


# True when the LEFT photograph of a pair is still waiting on a person.
#
# **Two join keys, and both are needed.** `image_reviews` is keyed on `image_id`,
# but `left_image_id` is blank on every row the watcher writes -- 180 of 570
# measured on this corpus -- so half the work would be invisible if this matched
# on that column alone. The second arm goes through `image_urls`, which is keyed
# on `url_sha256`, the same hash this table already stores beside the link. Both
# arms are indexed lookups.
#
# No parameters, so it is a constant rather than a builder: there is nothing in
# it a caller chooses. `decision IS NULL` is the open queue -- see
# `app/core/review_record.py`, where NULL means nobody has ruled and 0 means the
# flag was upheld.
#
# **One row per photograph.** The review is on the photograph and an upload is
# compared with many, so matching the photograph alone put every pair it was in
# on the worklist: one flagged upload and sixteen candidates was sixteen rows
# awaiting a ruling (stage, 2026-10-26). It sits on the pair the review names,
# or, naming none, on the photograph's most similar pair -- `lead_pairs` below
# is the same rule.
#
# The same join answers "head office has ruled on this photograph" with
# `decision IS NOT NULL`: one row per photograph for the Decided list
# (`_DECIDED_SQL`), and every pair of the photograph (`_RULED_SQL`, without the
# one-pair clause) for taking it off "Needs a look" -- a ruled photograph is not
# work on any of its pairs, however many of them raise a reason.
#
# **Read from the reviews out, never per pair.** The set of pairs is found once,
# starting from the few hundred reviews and reaching the pairs through indexes
# (`left_image_id`, and `image_urls` -> `left_url_sha256`), and the row is kept if
# its id is in it. The per-pair EXISTS this replaced tested all 53k pairs against
# every review through ORs no index serves -- 22.8M comparisons, 3.9 s for one
# predicate and ~20 s for a cold "Needs a look" (stage, 2026-11-20). The two arms
# are a UNION rather than an OR in the join for the same reason.
#
# **A review that names its pair goes straight to it** (2026-11-30). The old form
# expanded every pair of every reviewed photograph and then ran "is there a more
# similar pair" once per candidate: 91 ms of the 170 ms "Needs a look" took on
# stage, now about 11 ms. The lead pair -- most similar, lowest id on a tie, NULL
# similarity as -2 -- is one `DISTINCT ON` over the photographs whose review names
# no pair, the same pair the old NOT EXISTS kept. tests/test_comparison_speed.py
# runs the old SQL beside this one on seeded rows.
_REVIEW_KEEP = (
    "(r.subject = '' OR (("
    "  (r.source_url <> '' AND r.source_url = c.left_url)"
    "  OR r.comparison_id = c.comparison_id)"
    "  AND (r.dealer_id = '' OR c.left_dealer_id = '' OR r.dealer_id = c.left_dealer_id)"
    "  AND (r.visit_date = '' OR c.left_visit_date IS NULL"
    "       OR LEFT(r.visit_date, 10) = c.left_visit_date::text)))"
)


_NAMES_NONE = "COALESCE(TRIM(r.comparison_id), '') = ''"


def _review_pairs(decision: str) -> str:
    """Every (pair, review) a review of `decision` reaches through its photograph,
    by both arms, with the review's own `keep` clause."""
    return (
        "SELECT c.comparison_id, c.left_url_sha256 "
        f"FROM image_reviews r JOIN {TABLE} c ON c.left_image_id = r.image_id "
        f"WHERE r.image_id <> '' AND {decision} AND {_REVIEW_KEEP} "
        "UNION ALL "
        "SELECT c.comparison_id, c.left_url_sha256 "
        "FROM image_reviews r JOIN image_urls u ON u.image_id = r.image_id AND u.image_id <> '' "
        f"JOIN {TABLE} c ON c.left_url_sha256 = u.url_sha256 "
        f"WHERE {decision} AND {_REVIEW_KEEP}"
    )


def _review_ids(decision: str, one_per_photo: bool = True) -> str:
    """The SELECT of `comparison_id`s `_review_sql` tests a row against.

    One row per photograph splits by what the review names. A review naming a
    pair keeps only that pair, so it is looked up by its key and then checked to
    be one of the review's photograph's pairs -- by `left_image_id`, or by the
    photograph's link hash in `image_urls` -- rather than expanding every pair
    of the photograph first (743 open reviews were 27,628 candidate pairs on
    stage, 2026-11-30, nearly all thrown away). A review naming none keeps its
    photograph's lead pair, found among the pairs of only those photographs.
    """
    if not one_per_photo:
        return f"SELECT k.comparison_id FROM ({_review_pairs(decision)}) k"
    named = (
        f"SELECT c.comparison_id FROM image_reviews r JOIN {TABLE} c ON c.comparison_id = r.comparison_id "
        f"WHERE {decision} AND NOT {_NAMES_NONE} "
        "AND ((r.image_id <> '' AND c.left_image_id = r.image_id) OR EXISTS ("
        "  SELECT 1 FROM image_urls u WHERE u.url_sha256 = c.left_url_sha256 "
        "  AND u.image_id = r.image_id AND u.image_id <> '')) "
        f"AND {_REVIEW_KEEP}"
    )
    unnamed = _review_pairs(f"{decision} AND {_NAMES_NONE}")
    return (
        f"WITH unnamed AS MATERIALIZED ({unnamed}), "
        "lead AS ("
        "  SELECT DISTINCT ON (o.left_url_sha256) o.comparison_id "
        f"  FROM {TABLE} o WHERE o.left_url_sha256 IN (SELECT left_url_sha256 FROM unnamed) "
        "  ORDER BY o.left_url_sha256, COALESCE(o.similarity, -2) DESC, o.comparison_id) "
        f"{named} "
        "UNION ALL "
        "SELECT u.comparison_id FROM unnamed u JOIN lead l ON l.comparison_id = u.comparison_id"
    )


def _review_sql(decision: str, one_per_photo: bool = True) -> str:
    return f"{TABLE}.comparison_id IN ({_review_ids(decision, one_per_photo)})"


# **One row per photograph for a pipeline-state list** (In review, Cleared,
# Closed). Matching the photograph's state alone listed every pair it was in, each
# wearing the photograph's own "Rules that fired", so a same-IHB pair read as the
# cross-IHB finding (stage, 2026-11-19). The row kept is the pair the photograph's
# verdict names in `submission_verdicts` -- the pair the rule fired on -- and, when
# no verdict of this photograph names one of its pairs, its most similar pair (the
# `lead_pairs` rule). Not the review's pair: a review raised by a copy rule names
# none, and the most similar pair is then often not the copy.
#
# One uncorrelated pass, picked once per upload link with DISTINCT ON, never a
# subquery per row: the per-row form compared every pair with every other pair of
# its photograph over unindexed columns and took 91 s on stage's 53k pairs where
# the plain state filter takes 1.6 s (2026-11-19).
#
# **Started from the photographs in the state** (2026-11-30). The pass above ran
# over all 86k pairs (sorted on disk) and was then joined to the state's
# photographs through an OR no index serves, 3.2M row tests: 300-690 ms a tab on
# stage. Now the state's photographs reach their pairs by three indexed arms --
# `left_image_id`, or, with it blank, the link or the link hash in `image_urls` --
# and the named pair is picked among the pairs of only those photographs. Same
# rows; tests/test_comparison_speed.py runs the old SQL beside it. The state is
# a parameter three times.
_PIPELINE_STATE_SQL = (
    f"{TABLE}.comparison_id IN ("
    "WITH hit AS MATERIALIZED ("
    # OFFSET 0 keeps the lookup per photograph, by index: flattened, the planner
    # hashed all 86k pairs to find the ~14k of 743 photographs.
    "  SELECT c.comparison_id, c.left_url_sha256 FROM image_pipeline p JOIN LATERAL ("
    f"    SELECT x.comparison_id, x.left_url_sha256 FROM {TABLE} x WHERE x.left_image_id = p.image_id "
    "    OFFSET 0) c ON TRUE WHERE p.state = %s AND p.image_id <> '' "
    "  UNION ALL "
    "  SELECT c.comparison_id, c.left_url_sha256 FROM image_pipeline p JOIN LATERAL ("
    f"    SELECT x.comparison_id, x.left_url_sha256 FROM {TABLE} x WHERE x.left_url = p.source_url "
    "    AND COALESCE(x.left_image_id, '') = '' OFFSET 0) c ON TRUE WHERE p.state = %s "
    "  UNION ALL "
    "  SELECT c.comparison_id, c.left_url_sha256 FROM image_pipeline p "
    f"    JOIN image_urls u ON u.image_id = p.image_id JOIN {TABLE} c ON c.left_url_sha256 = u.url_sha256 "
    "    WHERE p.state = %s AND COALESCE(c.left_image_id, '') = ''), "
    "named AS ("
    "  SELECT DISTINCT ON (c.left_url_sha256) c.comparison_id "
    "  FROM (SELECT DISTINCT left_url_sha256 FROM hit) g JOIN LATERAL ("
    "    SELECT x.comparison_id, x.left_url_sha256, x.left_image_id, x.similarity "
    f"    FROM {TABLE} x WHERE x.left_url_sha256 = g.left_url_sha256 OFFSET 0) c ON TRUE "
    "  LEFT JOIN submission_verdicts s ON s.comparison_id = c.comparison_id "
    "    AND (s.image_id = NULLIF(c.left_image_id, '') OR (COALESCE(c.left_image_id, '') = '' "
    "         AND s.image_id IN (SELECT u.image_id FROM image_urls u "
    "                            WHERE u.url_sha256 = c.left_url_sha256 AND u.image_id <> ''))) "
    "  ORDER BY c.left_url_sha256, (s.comparison_id IS NULL), COALESCE(c.similarity, -2) DESC, "
    "    c.comparison_id) "
    "SELECT h.comparison_id FROM hit h JOIN named n ON n.comparison_id = h.comparison_id)"
)

_AWAITING_SQL = _review_sql("r.decision IS NULL")
_DECIDED_SQL = _review_sql("r.decision IS NOT NULL")
_RULED_SQL = _review_sql("r.decision IS NOT NULL", one_per_photo=False)


def comparison_id(left_url: str, right_url: str) -> str:
    """The stable key for one pair, whichever way round it was pressed.

    Sorted before hashing, so putting the same two photographs in the opposite
    slots does not create a second row saying the same thing. Hashed from the
    two url keys rather than the URLs, so the input is fixed-width and a
    2,048-character link cannot change the shape of the key.
    """
    keys = sorted((url_key(left_url or ""), url_key(right_url or "")))
    return hashlib.sha256("|".join(keys).encode("utf-8")).hexdigest()


def _flatten(text: str) -> str:
    return " ".join(str(text).split())


def _text(value: Any, limit: Optional[int] = None) -> str:
    if value is None:
        return ""
    out = _flatten(str(value)).strip()
    if limit is not None and len(out) > limit:
        out = out[: limit - 3] + "..."
    return out


def _as_float(value: Any) -> Optional[float]:
    if isinstance(value, Decimal):
        return float(value)
    if value is None:
        return None
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _as_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _as_timestamp(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d 00:00:00")
    text = _text(value)
    if not text:
        return None
    return text.replace("T", " ")[:19]


def _as_smallint(value: Any) -> Optional[int]:
    """A three-state flag as 1, 0 or None. None means "never asked"."""
    if value is None:
        return None
    if isinstance(value, bool):
        return 1 if value else 0
    text = str(value).strip().lower()
    if not text:
        return None
    return 1 if text in ("1", "true", "yes", "t") else 0


def join_list(values) -> str:
    """One list of short strings, flattened into a cell."""
    if values is None:
        return ""
    if isinstance(values, str):
        return _flatten(values)
    return LIST_SEPARATOR.join(_flatten(str(v)) for v in values if str(v).strip())


def split_list(value) -> List[str]:
    """One cell, back as a list. Splits on `LIST_SEPARATOR` and nothing else.

    Never on a comma, for the reason `scene_record.split_list` documents at
    length: a one-item list is written with no separator at all, so guessing the
    separator from the payload splits `"filed against dealer 40219, and again
    against 33107"` -- one reason -- into two.
    """
    if value is None:
        return []
    return [part.strip() for part in str(value).split(LIST_SEPARATOR.strip()) if part.strip()]


def to_row(record: Dict[str, Any]) -> Dict[str, Any]:
    """Render one record as the values that go into the table."""
    row: Dict[str, Any] = {}
    for column in COMPARISON_COLUMNS:
        value = record.get(column)
        if column in TIMESTAMP_COLUMNS:
            row[column] = _as_timestamp(value)
        elif column in SCORE_COLUMNS:
            number = _as_float(value)
            row[column] = None if number is None else round(number, 6)
        elif column in BOOL_COLUMNS:
            row[column] = _as_smallint(value)
        elif column in INT_COLUMNS:
            row[column] = _as_int(value)
        elif column in FLOAT_COLUMNS:
            number = _as_float(value)
            row[column] = None if number is None else round(number, 8)
        elif column in ("distance_m", "elapsed_ms", "judge_elapsed_ms"):
            number = _as_float(value)
            row[column] = None if number is None else round(number, 3)
        elif column == "cost_usd":
            row[column] = round(_as_float(value) or 0.0, 8)
        elif column in URL_COLUMNS:
            row[column] = _text(value, MAX_URL_LENGTH)
        elif column in VERDICT_LIST_COLUMNS or column == "judge_gaps":
            row[column] = join_list(value)
        elif column == "message":
            row[column] = _text(value, MAX_MESSAGE_LENGTH)
        elif column == "note":
            row[column] = _text(value, MAX_NOTE_LENGTH)
        else:
            row[column] = _text(value)

    # Derived, never taken from the record: the keys and the URLs beside them
    # have to be the same strings hashed, or a lookup silently stops finding
    # rows sitting right there. Hashed AFTER truncation, so an over-long link
    # keys on what was actually stored.
    row["left_url_sha256"] = url_key(row["left_url"]) if row["left_url"] else ""
    row["right_url_sha256"] = url_key(row["right_url"]) if row["right_url"] else ""
    row["comparison_id"] = comparison_id(row["left_url"], row["right_url"])
    return row


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """One stored row in the shape the API hands out.

    Numbers come back as `Decimal` and timestamps as `datetime`; a caller
    comparing a similarity should not have to know that. The same holds for the
    third layer: `indicators` goes in as a list and has to come back as one, or a
    saved verdict and a fresh one are two different shapes on one screen.
    """
    out: Dict[str, Any] = {column: row.get(column) for column in COMPARISON_COLUMNS}
    for column in SCORE_COLUMNS:
        out[column] = _as_float(out.get(column))
    for column in ("distance_m", "elapsed_ms", "judge_elapsed_ms"):
        out[column] = _as_float(out.get(column))
    for column in FLOAT_COLUMNS:
        out[column] = _as_float(out.get(column))
    out["cost_usd"] = _as_float(out.get("cost_usd")) or 0.0
    for column in INT_COLUMNS:
        out[column] = _as_int(out.get(column))
    for column in BOOL_COLUMNS:
        found = out.get(column)
        out[column] = None if found is None else bool(_as_int(found))
    for column in (*VERDICT_LIST_COLUMNS, "judge_gaps"):
        out[column] = split_list(out.get(column))
    # An enum or a prose field stored as '' was never answered. Handed back as
    # None rather than as an empty string, because a screen drawing an em dash for
    # a null and a blank chip for '' would show two different things for one
    # state -- and `TEXT NOT NULL DEFAULT ''` is a storage decision, not an answer.
    for column in VERDICT_FIELDS:
        if column in VERDICT_LIST_COLUMNS or column in INT_COLUMNS or column in FLOAT_COLUMNS:
            continue
        out[column] = (str(out.get(column) or "").strip() or None)
    for column in TIMESTAMP_COLUMNS:
        out[column] = _as_timestamp(out.get(column))
    return out


class ComparisonRecordStore:
    """The `image_comparisons` table, keyed by the pair."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        return self._db

    # --- writing ------------------------------------------------------------

    def put(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Save one verdict. Replaces an earlier one on the same pair.

        Returns the row as written, so a caller does not have to re-read to
        learn the `comparison_id` the pair hashed to.
        """
        row = to_row(record)
        if not row["left_url"] or not row["right_url"]:
            raise ValueError("A comparison needs both links")
        if row.get("first_saved_at") is None:
            row["first_saved_at"] = row.get("compared_at")
        self.db.execute(_INSERT_SQL, [row[column] for column in COMPARISON_COLUMNS])
        # `first_saved_at` is the one column the upsert does NOT overwrite, so on
        # a re-check the value in `row` is this check's time and the value in the
        # table is the original. Returning `row` unread reported the wrong one --
        # "first recorded" moving forward every time somebody pressed Save.
        #
        # It looked like a flaky test rather than a bug because both writes
        # usually land inside the same second, and the two are then equal by
        # accident. One primary-key read settles it.
        kept = self.db.scalar(
            f"SELECT first_saved_at FROM {TABLE} WHERE comparison_id = %s",
            (row["comparison_id"],),
        )
        if kept is not None:
            row["first_saved_at"] = _as_timestamp(kept)
        return row

    def delete(self, key: str) -> bool:
        if not key:
            return False
        return bool(
            self.db.execute(f"DELETE FROM {TABLE} WHERE comparison_id = %s", (key,))
        )

    def clear(self) -> int:
        removed = self.count()
        self.db.execute(f"DELETE FROM {TABLE}")
        return removed

    # --- reading ------------------------------------------------------------

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        if not key:
            return None
        row = self.db.select_one(
            f"SELECT * FROM {TABLE} WHERE comparison_id = %s", (key,)
        )
        return normalise(row) if row is not None else None

    def get_many(self, keys: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """Several stored pairs in one query, keyed by `comparison_id`. A key with no
        row is simply absent."""
        wanted = sorted({str(one or "").strip() for one in keys} - {""})
        if not wanted:
            return {}
        marks = ", ".join(["%s"] * len(wanted))
        rows = self.db.select(f"SELECT * FROM {TABLE} WHERE comparison_id IN ({marks})", wanted)
        return {str(row["comparison_id"]).strip(): normalise(row) for row in rows}

    def for_pair(self, left_url: str, right_url: str) -> Optional[Dict[str, Any]]:
        """Whatever is already saved about these two, whichever way round."""
        return self.get(comparison_id(left_url, right_url))

    def lead_pairs(self, left_keys: List[str]) -> Dict[str, str]:
        """The pair a review naming none sits on, per upload: its most similar
        pair, the lowest id on a tie. Keyed by `left_url_sha256`; `_AWAITING_SQL`
        is the same rule."""
        keys = sorted({str(one or "").strip() for one in left_keys} - {""})
        if not keys:
            return {}
        rows = self.db.select(
            f"SELECT DISTINCT ON (left_url_sha256) left_url_sha256, comparison_id FROM {TABLE} "
            "WHERE left_url_sha256 = ANY(%s) "
            "ORDER BY left_url_sha256, COALESCE(similarity, -2) DESC, comparison_id",
            (keys,),
        )
        return {str(row["left_url_sha256"]).strip(): str(row["comparison_id"]).strip()
                for row in rows}

    @staticmethod
    def _where(
        verdict: Optional[str] = None,
        dealer_id: Optional[str] = None,
        dealer_ids: Optional[List[str]] = None,
        fraud: Optional[str] = None,
        flagged: Optional[bool] = None,
        flag: Optional[str] = None,
        awaiting: Optional[bool] = None,
        needs_person: Optional[bool] = None,
        pipeline_state: Optional[str] = None,
        decided: Optional[bool] = None,
        rule: Optional[str] = None,
        post_user: Optional[str] = None,
    ):
        """The filter shared by `all` and `count`, so the two cannot disagree.

        `fraud` is the third layer's own filter. It is ANDed with the rest rather
        than offered as an alternative mode, because "the pairs this dealer's
        photographs were flagged fraudulent on" is one question and not two.
        There was a `stage` filter beside it; it went with the column.

        `flagged` is the Verdict screen's default and the reason this method grew
        a fifth parameter rather than the screen filtering a page in the browser.
        A page of twenty rows with three flagged ones in it is not a page of three
        flagged rows, and paging over the difference silently skips work -- so the
        narrowing has to happen in the database, over the whole table.

        `flag` is the same argument one level finer: "show me only the reused
        photographs" is a worklist of its own, and a reviewer who filters four
        reasons down to one in the browser is paging over that same difference. It
        ANDs with `flagged` rather than replacing it, and the two only ever
        contradict each other when a caller asks for `flagged=false` alongside a
        reason -- which is a request for rows raising nothing that raise this, and
        the empty answer it returns is the correct one.
        """
        clauses: List[str] = []
        params: List[Any] = []
        if pipeline_state:
            clauses.append(_PIPELINE_STATE_SQL)
            params += [pipeline_state] * 3
        if verdict:
            clauses.append("LOWER(verdict) = %s")
            params.append(str(verdict).strip().lower())
        if dealer_ids is not None:
            # A name search resolves to a set of numbers on the OTHER database,
            # so it arrives as a list rather than as a clause. An empty list is
            # "the name matched no account", which is a real answer and must
            # narrow to nothing rather than be ignored.
            ids = [str(one).strip() for one in dealer_ids if str(one or "").strip()]
            if not ids:
                clauses.append("1 = 0")
            else:
                clauses.append("dealer_id = ANY(%s)")
                params.append(ids)
        elif dealer_id:
            # Digits typed straight into the box: a prefix on the number, so
            # "2331" finds 233107804 without a round trip to the master.
            clauses.append("dealer_id LIKE %s")
            params.append(str(dealer_id).strip().replace("%", "") + "%")
        if fraud:
            clauses.append("LOWER(fraud) = %s")
            params.append(str(fraud).strip().lower())
        if flagged is not None:
            predicate, values = _flag_predicate()
            clauses.append(predicate if flagged else f"NOT ({predicate})")
            params += values
        if flag:
            predicate, values = _flag_predicate(str(flag).strip())
            clauses.append(predicate)
            params += values
        if awaiting is not None:
            clauses.append(_AWAITING_SQL if awaiting else f"NOT ({_AWAITING_SQL})")
        if needs_person is not None:
            # The Verdict screen's default, and wider than `flagged` on purpose: a
            # photograph somebody objected their way past the door is work until a
            # person rules on it, however clean the judge found the pair. Read as
            # one predicate rather than two filters ORed in the browser, for the
            # reason `flagged` is in SQL at all -- a page of twenty with three
            # pieces of work in it is not a page of three.
            #
            # A photograph head office has ruled on is not work on any of its
            # pairs, flagged or not: it is on the Decided list instead (stage,
            # 2026-10-29, where ruled flagged pairs stayed on "Needs a look").
            #
            # Read as two small sets rather than a test of every pair (2026-11-30):
            # the flagged pairs come off their partial index (283 of 85,918 on
            # stage) and the awaiting ones off the reviews, so the 86k-row scan
            # that "flagged OR awaiting" forced is gone. Same rows as
            # `((flag) OR awaiting) AND NOT ruled`; tests/test_comparison_speed.py
            # checks the two side by side.
            # The ruled pairs are taken away inside the small set (EXCEPT), not
            # tested against every pair of the table.
            predicate, values = _flag_predicate()
            both = (
                f"{TABLE}.comparison_id IN ("
                f"(SELECT f.comparison_id FROM {TABLE} f WHERE {predicate} "
                f"UNION ALL SELECT a.comparison_id FROM ({_review_ids('r.decision IS NULL')}) a) "
                f"EXCEPT SELECT d.comparison_id FROM ({_review_ids('r.decision IS NOT NULL', False)}) d)"
            )
            clauses.append(both if needs_person else f"NOT {both}")
            params += values
        if decided is not None:
            clauses.append(_DECIDED_SQL if decided else f"NOT ({_DECIDED_SQL})")
        if rule:
            # One fraud type: a verdict rule that fired on the upload, read off the
            # photograph's NEWEST verdict in the log -- what the row shows as
            # "Rules that fired". Finer than `flag`: an edited copy on the same
            # account and on another are two rules under one "Same photograph".
            #
            # Found from the verdicts out (2026-11-30): the photographs whose
            # newest verdict carries the rule, then their pairs by index -- by
            # `left_image_id`, or with it blank by the link hash in `image_urls`.
            # The per-pair lookup this replaced ran 86k times, 340 ms on stage.
            # Same rows; tests/test_comparison_speed.py checks the old SQL beside it.
            clauses.append(
                f"{TABLE}.comparison_id IN ("
                "WITH fired AS MATERIALIZED ("
                "  SELECT n.image_id FROM (SELECT DISTINCT ON (v.image_id) v.image_id, v.rules "
                "    FROM image_verdicts v ORDER BY v.image_id, v.judged_at DESC NULLS LAST, v.verdict_id) n "
                "  WHERE n.image_id <> '' AND COALESCE(NULLIF(n.rules, ''), '[]')::jsonb @> %s::jsonb) "
                f"SELECT c.comparison_id FROM fired f JOIN {TABLE} c ON c.left_image_id = f.image_id "
                "UNION ALL "
                "SELECT c.comparison_id FROM fired f JOIN image_urls u ON u.image_id = f.image_id "
                f"JOIN {TABLE} c ON c.left_url_sha256 = u.url_sha256 AND COALESCE(c.left_image_id, '') = '')"
            )
            params.append(json.dumps([{"id": str(rule).strip()}]))
        if post_user and str(post_user).strip():
            # One field executive: the one who uploaded the photograph under
            # check, which is the employee the Employees view counts a row under.
            clauses.append(f"{TABLE}.left_post_user = %s")
            params.append(str(post_user).strip())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def all(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        verdict: Optional[str] = None,
        dealer_id: Optional[str] = None,
        dealer_ids: Optional[List[str]] = None,
        fraud: Optional[str] = None,
        flagged: Optional[bool] = None,
        flag: Optional[str] = None,
        awaiting: Optional[bool] = None,
        needs_person: Optional[bool] = None,
        pipeline_state: Optional[str] = None,
        decided: Optional[bool] = None,
        rule: Optional[str] = None,
        post_user: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if awaiting is not None or needs_person is not None or decided is not None:
            from app.core.review_record import ReviewStore
            ReviewStore(self.db).db
        if pipeline_state:
            from app.core.pipeline_record import PipelineStore
            from app.core.submission_verdict import SubmissionVerdictStore
            from app.core.url_record import UrlRecordStore
            PipelineStore(self.db).db
            SubmissionVerdictStore(self.db).db
            UrlRecordStore(self.db).db
        if rule:
            from app.core.url_record import UrlRecordStore
            from app.core.verdict_record import VerdictRecordStore
            UrlRecordStore(self.db).db
            VerdictRecordStore(self.db).db
        where, params = self._where(
            verdict, dealer_id, dealer_ids, fraud, flagged, flag, awaiting, needs_person, pipeline_state,
            decided, rule, post_user,
        )
        sql = f"SELECT * FROM {TABLE} {where} {_ORDER_BY}"
        if limit is not None:
            sql += " LIMIT %s OFFSET %s"
            params += [int(limit), int(offset)]
        elif offset:
            sql += " LIMIT ALL OFFSET %s"
            params.append(int(offset))
        return [normalise(row) for row in self.db.select(sql, params)]

    def employee_counts(self, **filters) -> List[Dict[str, Any]]:
        """One row per uploading employee behind the rows `filters` select (the
        same keywords as `all`/`count`, without paging), most rows first: how
        many rows, distinct photographs and IHBs, first and last visit, and the
        last check. The Verdict screen's Employees view."""
        if any(filters.get(k) is not None for k in ("awaiting", "needs_person", "decided")):
            from app.core.review_record import ReviewStore
            ReviewStore(self.db).db
        if filters.get("pipeline_state"):
            from app.core.pipeline_record import PipelineStore
            from app.core.submission_verdict import SubmissionVerdictStore
            from app.core.url_record import UrlRecordStore
            PipelineStore(self.db).db
            SubmissionVerdictStore(self.db).db
            UrlRecordStore(self.db).db
        if filters.get("rule"):
            from app.core.url_record import UrlRecordStore
            from app.core.verdict_record import VerdictRecordStore
            UrlRecordStore(self.db).db
            VerdictRecordStore(self.db).db
        where, params = self._where(**filters)
        visit = f"NULLIF(LEFT(COALESCE({TABLE}.left_visit_date, ''), 10), '')"
        return self.db.select(
            f"SELECT COALESCE({TABLE}.left_post_user, '') AS emp_id, COUNT(*) AS rows, "
            f"COUNT(DISTINCT {TABLE}.left_url_sha256) AS photos, "
            f"COUNT(DISTINCT NULLIF({TABLE}.left_dealer_id, '')) AS ihbs, "
            f"MIN({visit}) AS first_visit, MAX({visit}) AS last_visit, "
            f"MAX({TABLE}.compared_at) AS last_checked "
            f"FROM {TABLE} {where} GROUP BY 1 ORDER BY rows DESC, emp_id",
            params,
        )

    def count(
        self,
        verdict: Optional[str] = None,
        dealer_id: Optional[str] = None,
        dealer_ids: Optional[List[str]] = None,
        fraud: Optional[str] = None,
        flagged: Optional[bool] = None,
        flag: Optional[str] = None,
        awaiting: Optional[bool] = None,
        needs_person: Optional[bool] = None,
        pipeline_state: Optional[str] = None,
        decided: Optional[bool] = None,
        rule: Optional[str] = None,
        post_user: Optional[str] = None,
    ) -> int:
        if awaiting is not None or needs_person is not None or decided is not None:
            from app.core.review_record import ReviewStore
            ReviewStore(self.db).db
        if pipeline_state:
            from app.core.pipeline_record import PipelineStore
            from app.core.submission_verdict import SubmissionVerdictStore
            from app.core.url_record import UrlRecordStore
            PipelineStore(self.db).db
            SubmissionVerdictStore(self.db).db
            UrlRecordStore(self.db).db
        if rule:
            from app.core.url_record import UrlRecordStore
            from app.core.verdict_record import VerdictRecordStore
            UrlRecordStore(self.db).db
            VerdictRecordStore(self.db).db
        where, params = self._where(
            verdict, dealer_id, dealer_ids, fraud, flagged, flag, awaiting, needs_person, pipeline_state,
            decided, rule, post_user,
        )
        return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE} {where}", params, 0))

    def verdict_mix(self) -> List[Dict[str, Any]]:
        """How many saved verdicts of each kind, commonest first.

        `GROUP BY` rather than a read-and-tally: this is the Verdict screen's
        header and it is asked for on every page load.
        """
        return self._mix("verdict")

    def fraud_mix(self) -> List[Dict[str, Any]]:
        """The same tally over the third layer's fraud call.

        A second query rather than one grouped by both, and deliberately: the
        cross-tab of five verdicts by four fraud calls is twenty rows the screen
        would have to sum back down to two headers, and the two headers are what
        a reviewer reads. Rows layer three never judged group under `unknown`.
        """
        return self._mix("fraud", key="fraud")

    def dealer_ids(self) -> List[str]:
        """Every dealer number that appears on a saved row, once each.

        The universe a state filter can narrow: the states worth offering are the
        ones these accounts are in, and the ids to test against `dealer_master`
        are these and no others. Distinct rather than one row per comparison
        because the CRM lookup that follows is keyed by account -- 347 saved
        rows are 20-odd accounts, and asking about the same account seventeen
        times would be seventeen times the `IN (...)`.
        """
        rows = self.db.select(
            f"SELECT DISTINCT dealer_id FROM {TABLE} "
            f"WHERE dealer_id IS NOT NULL AND TRIM(dealer_id) <> ''"
        )
        return [str(row["dealer_id"]).strip() for row in rows]

    def recent_dealers(self, limit: int = 10) -> List[str]:
        """The dealers checked most recently, newest first, once each.

        What the search box offers before anything is typed. Ordered by each
        account's OWN most recent comparison -- `MAX(compared_at)` per dealer,
        not the newest rows -- because a page of ten rows is often three
        accounts, and a suggestion list that repeated one of them seven times
        would offer three choices in ten slots.
        """
        rows = self.db.select(
            f"SELECT dealer_id, MAX(compared_at) AS newest FROM {TABLE} "
            f"WHERE dealer_id IS NOT NULL AND TRIM(dealer_id) <> '' "
            f"GROUP BY dealer_id ORDER BY newest DESC NULLS LAST LIMIT %s",
            [int(limit)],
        )
        return [str(row["dealer_id"]).strip() for row in rows]

    def flag_mix(
        self,
        dealer_id: Optional[str] = None,
        dealer_ids: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """How many rows raise each reason, in `FLAG_RULES` order.

        One row per rule and always all four, including the zeroes: "0 rows where
        the protective equipment was not worn" is a fact about the table, and an
        absent key is not. Counted over the whole table rather than over a page,
        so the counters do not move as somebody pages through.

        `flagged` is the number of rows raising **at least one** — deliberately
        not the sum of the four, because a row can raise three and the sum would
        report more work than exists.

        Narrowed by the dealer the same way `count` is, and that means by BOTH
        halves of the answer `dealer_search.resolve` gives. It returns exactly
        one of them: a number when digits were typed, a list of numbers when a
        name was -- and the state filter narrows to a list too, clearing the
        number as it does. Taking only `dealer_id` therefore counted the whole
        table under a name or a state while `flagged_total` beside it was
        narrowed by the list, so the reason buttons contradicted their own
        denominator and a share could exceed 100%.
        """
        rows: List[Dict[str, Any]] = []
        base, base_params = self._where(dealer_id=dealer_id, dealer_ids=dealer_ids)
        for rule in FLAG_RULES:
            predicate, values = _rule_predicate(rule)
            joiner = "AND" if base else "WHERE"
            rows.append(
                {
                    "key": rule["key"],
                    "label": rule["label"],
                    # The rule's own sentence about what it means. Carried so a
                    # screen offering these as a filter can say what one narrows
                    # to without writing a fifth copy of the wording -- the
                    # column, the counters and the filter are then one string.
                    "reason": rule["reason"],
                    "rows": int(
                        self.db.scalar(
                            f"SELECT COUNT(*) FROM {TABLE} {base} {joiner} {predicate}",
                            base_params + values,
                            0,
                        )
                    ),
                }
            )
        return rows

    def tallies(
        self,
        dealer_id: Optional[str] = None,
        dealer_ids: Optional[List[str]] = None,
        post_user: Optional[str] = None,
    ) -> Dict[str, Any]:
        """The Verdict screen's counters, in ONE statement.

        Exactly what `flag_mix(dealer...)` and the five `count(...)` calls the
        screen made answer -- each counter is the same `_where` clause -- but
        as sub-counts of one statement: one round trip instead of ten, and each
        sub-count takes its own best path (the flagged rows' partial index, the
        review sets, the key). One scan with a `COUNT(*) FILTER` per counter was
        tried first and was slower: every counter tested on every one of 86k
        rows (150 ms on stage, 2026-11-30). The reason counts ignore
        `post_user`, as `flag_mix` always has; the totals apply it.
        """
        from app.core.review_record import ReviewStore

        ReviewStore(self.db).db
        columns: List[str] = []
        params: List[Any] = []

        def count(name: str, where: str, values: List[Any]) -> None:
            columns.append(f"(SELECT COUNT(*) FROM {TABLE} {where}) AS {name}")
            params.extend(values)

        base, base_params = self._where(dealer_id=dealer_id, dealer_ids=dealer_ids)
        for index, rule in enumerate(FLAG_RULES):
            predicate, values = _rule_predicate(rule)
            where = f"{base} AND {predicate}" if base else f"WHERE {predicate}"
            count(f"rule_{index}", where, base_params + values)
        totals = {
            "flagged_total": {"flagged": True},
            "awaiting_total": {"awaiting": True},
            "needs_person_total": {"needs_person": True},
            "decided_total": {"decided": True},
            "checked_total": {},
        }
        for name, one in totals.items():
            where, values = self._where(dealer_id=dealer_id, dealer_ids=dealer_ids,
                                        post_user=post_user, **one)
            count(name, where, values)
        row = self.db.select_one(f"SELECT {', '.join(columns)}", params) or {}
        out: Dict[str, Any] = {
            "flag_mix": [
                {"key": rule["key"], "label": rule["label"], "reason": rule["reason"],
                 "rows": int(row.get(f"rule_{index}") or 0)}
                for index, rule in enumerate(FLAG_RULES)
            ],
        }
        for name in totals:
            out[name] = int(row.get(name) or 0)
        return out

    def _mix(self, column: str, key: str = "verdict") -> List[Dict[str, Any]]:
        expression = f"COALESCE(NULLIF(TRIM({column}), ''), 'unknown')"
        rows = self.db.select(
            f"SELECT {expression} AS {key}, COUNT(*) AS saved FROM {TABLE} "
            f"GROUP BY {expression} ORDER BY COUNT(*) DESC, {expression} ASC"
        )
        return [{key: row[key], "saved": _as_int(row["saved"]) or 0} for row in rows]


_comparison_records: Optional[ComparisonRecordStore] = None


def get_comparison_record_store() -> ComparisonRecordStore:
    global _comparison_records
    if _comparison_records is None:
        _comparison_records = ComparisonRecordStore()
    return _comparison_records


def reset_comparison_record_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _comparison_records
    _comparison_records = None
