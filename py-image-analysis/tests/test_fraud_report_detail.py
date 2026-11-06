"""The fraud report's case details: the plain-words helpers and the shape of one employee's report.

Pure: nothing here opens a database. The route reads the rows and hands them in
(see `app/api/v1/endpoints/history.py`), exactly as `build_report` is fed.
"""
from app.core.fraud_report_detail import (
    crm_review,
    file_check,
    headline,
    note_is_default,
    plain_reason,
    remarks_text,
    time_filed,
)


def test_file_check_identical_edited_new_and_unknown():
    assert file_check("a", "a", 1, 2**40) == "identical_file"           # equal hashes win over prints
    assert file_check("a", "b", 0b1111, 0) == "edited_copy"            # 4 bits apart
    assert file_check("a", "b", 0, (1 << 20) - 1) == "new_photograph"  # 20 bits apart
    assert file_check("a", "b", None, None) is None                    # different files, no prints: cannot say
    assert file_check("", "", None, None) is None


def test_headline_never_says_same_photograph_unless_identical():
    assert headline(False, "identical_file") == "The same photograph was filed twice"
    assert headline(False, "new_photograph") == "A photo of the same place was filed for two different IHBs"
    assert headline(True, "edited_copy") == "A photo of the same place was filed again for the same IHB"
    assert headline(None, None) == "A photo of the same place was filed twice"


def test_headline_for_a_wrong_place_says_the_photo_does_not_match_the_ihb():
    # The stored pair is usually against the SAME IHB: "the same place" would be the opposite claim.
    expected = "The photo does not match this IHB's earlier photos"
    assert headline(True, "new_photograph", "wrong_place") == expected
    assert headline(None, None, "wrong_place") == expected
    assert headline(True, "identical_file", "wrong_place") == expected        # wrong_place is checked first
    assert headline(True, "edited_copy", "reused_photograph") == (
        "A photo of the same place was filed again for the same IHB")         # other kinds are unchanged


def test_a_wrong_place_across_two_ihbs_keeps_the_ordinary_headline():
    # The `shared_between_accounts` rule stores "the same view filed on another account" as
    # `wrong_place` too (about 30 of 114 upheld rulings): that pair is against ANOTHER IHB, so
    # "does not match this IHB's earlier photos" would contradict the reason printed beneath it.
    ordinary = "A photo of the same place was filed for two different IHBs"
    assert headline(False, "new_photograph", "wrong_place") == ordinary
    assert headline(False, None, "wrong_place") == ordinary


def test_crm_review_words_and_an_approval_is_not_hidden():
    rejected = crm_review(2, "Rahul Das", "2026-04-18", "Not a site photo")
    assert rejected["words"] == "Rejected in the CRM"
    assert (rejected["by"], rejected["on"], rejected["remark"]) == ("Rahul Das", "2026-04-18", "Not a site photo")
    assert crm_review(1, None, None, None)["words"] == "Approved in the CRM"
    assert crm_review(0, None, None, None)["words"] == "Not yet reviewed in the CRM"
    assert crm_review(None, None, None, None) is None


def test_time_filed_only_when_the_timestamp_is_the_visit_day():
    assert time_filed("2026-04-15 11:42:09", "2026-04-15") == "11:42"
    assert time_filed("2026-10-13 15:03:00", "2026-04-15") is None   # stage rewrote the timestamp
    assert time_filed(None, "2026-04-15") is None


def test_remarks_text_strips_the_forms_html():
    assert remarks_text("<b>Discussion:&nbsp;</b>Others Discussion(follow up)<br>") == (
        "Discussion: Others Discussion(follow up)")
    assert remarks_text("  ") is None


def test_plain_reason_takes_the_first_plain_sentence():
    row = {
        "fraud_reasons": "It lines up with a photo of the same view filed on another account. "
                         "Candidate 2 has a similarity of 0.9768.",
        "pair_reason": "Candidate 2, filed by the same field user, is 301.0 metres away.",
    }
    assert plain_reason(row) == "It lines up with a photo of the same view filed on another account."


def test_plain_reason_skips_console_wording_scores_and_cut_off_sentences():
    candidate = "Candidate 1 is this same photograph, edited: 503 points line up under a turn, zoom or crop."
    scored = "The two photographs are 98% alike."
    cut = "Gemini set it beside this account's photos and says it shows a different building: The first image…"
    row = {"fraud": "fraud", "fraud_reasons": candidate, "pair_reason": scored, "summary": cut,
           "fraud_kind": "reused_photograph"}
    assert plain_reason(row) == "This photograph matches one filed before."   # the fixed sentence for its kind


def test_plain_reason_reads_a_stored_list_item_by_item():
    # `comparison_record.normalise` hands `fraud_reasons` back as a list, never a string.
    console = "Candidate 2 has a similarity of 0.9768."
    first_plain = "It lines up with a photo of the same view filed on another account. Candidate 2 is edited."
    row = {"fraud": "fraud", "fraud_reasons": [console, first_plain, "Another plain sentence."]}
    assert plain_reason(row) == "It lines up with a photo of the same view filed on another account."
    assert plain_reason({"fraud": "fraud", "fraud_reasons": [console], "fraud_kind": "wrong_place"}) == (
        "The photograph shows a different place from the IHB it was filed for.")
    assert plain_reason({"fraud": "fraud", "fraud_reasons": []}) is None
    assert plain_reason({"fraud": "fraud", "fraud_reasons": [""]}) is None


def test_plain_reason_never_prints_the_judges_not_fraud_sentence():
    # verdict_model writes `pair_reason` for every pair but empties `fraud_reasons` when the judge cleared it.
    cleared = "The two photographs show different buildings."
    for verdict in ("no_evidence", "indeterminate", "", None):
        row = {"fraud": verdict, "pair_reason": cleared, "fraud_reasons": []}
        assert plain_reason(row) is None, verdict
    assert plain_reason({"fraud": "no_evidence", "pair_reason": cleared, "fraud_kind": "wrong_place"}) == (
        "The photograph shows a different place from the IHB it was filed for.")
    # The same row, with the judge's own ruling being fraud or suspected, may use it.
    for verdict in ("fraud", "suspected", " Fraud "):
        assert plain_reason({"fraud": verdict, "pair_reason": cleared, "fraud_reasons": []}) == cleared


def test_plain_reason_falls_back_by_kind_and_has_no_other_source():
    assert plain_reason({"fraud_kind": "wrong_place"}) == (
        "The photograph shows a different place from the IHB it was filed for.")
    assert plain_reason({"fraud_kind": "something_new"}) is None
    assert plain_reason({}) is None


def test_note_is_default():
    assert note_is_default("Fraud") and note_is_default(" fraud ") and note_is_default(None)
    assert not note_is_default("same photo as visit 12")
