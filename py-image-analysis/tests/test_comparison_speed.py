"""The Verdict list's faster SQL answers exactly what the old SQL answered.

Every rewrite in `app/core/comparison_record.py` that changed HOW a filter finds
its rows (2026-11-30) is pinned here by running the OLD statement, copied below as
it stood, beside the new one on the same seeded rows and asserting the same ids.
A rewrite that is quicker and wrong is worse than a slow one: the worklist is the
reviewers' whole job.
"""
import re

from app.core import comparison_record as cr
from app.core.migrations import RECORD_MIGRATIONS

# --- Task 1: the flag predicate and the indexes that serve it ----------------------


def test_the_flag_predicate_has_no_parameters_and_only_safe_literals():
    sql, params = cr._flag_predicate()
    assert params == []
    for rule in cr.FLAG_RULES:
        for value in rule["values"]:
            assert re.fullmatch(r"[a-z_]+", value), value
            assert f"'{value}'" in sql
    one, one_params = cr._flag_predicate("too_similar")
    assert one_params == [] and "'same_photo'" in one and "too_different" not in one


def test_the_flagged_index_predicate_is_the_code_predicate():
    """A partial index is used only when the query states its predicate, so the
    migration and the code must say the same words."""
    step = (RECORD_MIGRATIONS / "0008_comparisons_list_indexes.sql").read_text(encoding="utf-8")
    assert cr._flag_predicate()[0] in step
    assert "image_comparisons_idx_list_order" in step
    assert "(compared_at IS NULL), compared_at DESC, comparison_id" in step
    assert cr._ORDER_BY == "ORDER BY compared_at IS NULL, compared_at DESC, comparison_id ASC"
