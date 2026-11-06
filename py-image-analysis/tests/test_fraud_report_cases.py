"""One employee's fraud report: the cases, the summary, and how much of each detail is on file.

Pure, like `test_fraud_report_detail.py`: the route reads the rows and hands them in.
"""
from app.core.fraud_report_detail import build_detail, differences_text

PLAIN = "It lines up with a photo of the same view filed on another account."


def item(dh_id=1, comparison_id="c1", intake_id="i1", kind="fraud", **extra):
    return {
        "kind": kind, "dh_id": dh_id, "visit_date": "2026-04-15", "ihb_id": "233120949",
        "ihb_name": "TAUSIK PAK ISMAIL", "photo_url": "https://x/a.png", "matched_url": "https://x/b.png",
        "matched_ihb_id": "233120950", "matched_ihb_name": "RINKU LINE", "note": "Fraud",
        "reviewer": "soumya", "decided_at": "2026-10-30 18:42:39", "comparison_id": comparison_id,
        "intake_id": intake_id, **extra,
    }


def pair(**extra):
    return {
        "left_image_id": "L1", "right_image_id": "R1", "right_url": "https://x/b.png",
        "similarity": 0.97, "days_apart": 12, "distance_m": 14000.0,
        "left_dealer_id": "233120949", "right_dealer_id": "233120950",
        "left_post_user": "3453", "right_post_user": "3453", "right_visit_date": "2026-04-03",
        "fraud_reasons": PLAIN, "fraud_kind": "reused_photograph", "scene_differences": "", **extra,
    }


def person_of(*items):
    return {"emp_id": "3453", "name": "Ekramul Haque", "frauds": sum(1 for i in items if i["kind"] == "fraud"),
            "refusals_upheld": sum(1 for i in items if i["kind"] == "refusal"), "last_ruling_at": None,
            "items": list(items)}


def detail(person, **over):
    args = dict(
        comparisons={"c1": pair()},
        files={"L1": "aa", "R1": "bb"},
        prints={"L1": 0, "R1": (1 << 20) - 1},
        scenes={"L1": {"summary": "A slab being shuttered."}},
        turns={"L1": 90, "R1": None},
        visits={1: {"visit_date": "2026-04-15", "entry_timestamp": "2026-04-15 11:42:09", "selfie_status": 2,
                    "approve_by": "77", "action_date": "2026-04-18", "action_remarks": "Not a site photo",
                    "remarks": "<b>Discussion:&nbsp;</b>Others(follow up)<br>"}},
        places={"233120949": {"area": "Kalyani", "pin_no": "741235"}},
        steel={"233120949": {"projects": 1, "required_kg": 40000.0}},
        names={"3453": "Ekramul Haque", "77": "Rahul Das", "9": "R. Sen"},
        challenges={},
        employee={"emp_id": "3453", "name": "Ekramul Haque", "code": "EKR-3453", "active": True,
                  "state": "West Bengal", "manager_id": "9", "joined": "2021-06-01"},
        activity={"photos_checked": 92, "photos_flagged": 71, "visits_filed": 233},
        crm_ok=True,
    )
    args.update(over)
    return build_detail(person, **args)


def test_differences_text_is_plain_words():
    assert differences_text("people_activity; lighting_condition") == "People activity, lighting condition"
    assert differences_text("") is None


def test_differences_text_reads_a_stored_list():
    # `comparison_record.normalise` hands `scene_differences` back as a list, never a string.
    assert differences_text(["people_activity", "lighting_condition"]) == "People activity, lighting condition"
    assert differences_text(["lighting_condition"]) == "Lighting condition"
    assert differences_text([]) is None
    assert differences_text(["", " "]) is None
    assert differences_text(None) is None


def test_a_wrong_place_case_claims_no_match_and_no_file_check():
    wrong = pair(fraud_kind="wrong_place", left_dealer_id="233120949", right_dealer_id="233120949")
    case = detail(person_of(item()), comparisons={"c1": wrong})["frauds"][0]

    assert case["headline"] == "The photo does not match this IHB's earlier photos"
    assert case["fraud_kind"] == "wrong_place"
    assert case["similarity_pct"] is None and case["file_check"] is None
    assert case["same_ihb"] is True


def test_a_wrong_place_across_two_ihbs_keeps_its_match_headline_and_file_check():
    # "The same view filed on another account" is stored as wrong_place but IS a pair across two IHBs.
    across = pair(fraud_kind="wrong_place")                       # default pair: two different IHBs
    case = detail(person_of(item()), comparisons={"c1": across})["frauds"][0]

    assert case["headline"] == "A photo of the same place was filed for two different IHBs"
    assert (case["similarity_pct"], case["file_check"], case["same_ihb"]) == (97, "new_photograph", False)
    assert case["fraud_kind"] == "wrong_place"


def test_a_reused_photograph_case_keeps_its_match_and_file_check():
    case = detail(person_of(item()))["frauds"][0]
    assert case["fraud_kind"] == "reused_photograph"
    assert (case["similarity_pct"], case["file_check"]) == (97, "new_photograph")
    assert case["headline"] == "A photo of the same place was filed for two different IHBs"


def test_a_case_without_a_pair_has_no_fraud_kind():
    assert detail(person_of(item()), comparisons={})["frauds"][0]["fraud_kind"] is None


def test_the_distance_between_ihbs_is_dropped_when_it_is_one_ihb():
    # Both sides of a same-IHB pair carry the one stored account point: "0 m apart" is not evidence.
    same = pair(right_dealer_id="233120949", distance_m=0.0)
    case = detail(person_of(item()), comparisons={"c1": same})["frauds"][0]
    assert case["same_ihb"] is True and case["distance_m"] is None

    different = detail(person_of(item()), comparisons={"c1": pair(distance_m=0.0)})["frauds"][0]
    assert different["same_ihb"] is False and different["distance_m"] == 0.0     # two IHBs at one stored point

    unknown = detail(person_of(item(matched_ihb_id=None)), comparisons={"c1": pair(right_dealer_id="")})["frauds"][0]
    assert unknown["same_ihb"] is None and unknown["distance_m"] == 14000.0


def test_a_case_carries_pair_crm_and_ruling_facts():
    case = detail(person_of(item()))["frauds"][0]

    assert case["headline"] == "A photo of the same place was filed for two different IHBs"
    assert (case["similarity_pct"], case["days_apart"], case["distance_m"]) == (97, 12, 14000.0)
    assert (case["same_ihb"], case["same_employee"], case["file_check"]) == (False, True, "new_photograph")
    assert case["filed"] == {
        "url": "https://x/a.png", "turn": 90, "date": "2026-04-15", "ihb_id": "233120949",
        "ihb_name": "TAUSIK PAK ISMAIL", "area": "Kalyani", "pin_no": "741235", "visit_time": "11:42"}
    assert case["matched"]["url"] == "https://x/b.png" and case["matched"]["turn"] is None
    assert (case["matched"]["date"], case["matched"]["ihb_name"]) == ("2026-04-03", "RINKU LINE")
    assert (case["matched"]["employee_id"], case["matched"]["employee_name"]) == ("3453", "Ekramul Haque")
    assert case["crm_review"] == {"status": 2, "words": "Rejected in the CRM", "by": "Rahul Das",
                                  "on": "2026-04-18", "remark": "Not a site photo"}
    assert (case["reason"], case["shows"]) == (PLAIN, "A slab being shuttered.")
    assert case["steel"] == {"projects": 1, "required_kg": 40000.0}
    assert case["remarks"] == "Discussion: Others(follow up)"
    assert case["ruling"] == {"reviewer": "soumya", "decided_at": "2026-10-30 18:42:39",
                              "note": "Fraud", "note_is_default": True}
    assert case["objection"] is None


def test_a_missing_pair_still_renders_the_filed_photo():
    bare = item(matched_url=None, matched_ihb_id=None, matched_ihb_name=None)
    case = detail(person_of(bare), comparisons={})["frauds"][0]

    assert case["filed"]["url"] == "https://x/a.png"
    assert case["matched"]["url"] is None
    assert (case["similarity_pct"], case["days_apart"], case["file_check"], case["same_ihb"]) == (
        None, None, None, None)
    assert case["headline"] == "A photo of the same place was filed twice"


def test_the_crm_review_of_an_approved_photo_is_not_hidden():
    approved = {1: {"visit_date": "2026-04-15", "entry_timestamp": None, "selfie_status": 1,
                    "approve_by": None, "action_date": None, "action_remarks": None, "remarks": None}}
    case = detail(person_of(item()), visits=approved)["frauds"][0]
    assert case["crm_review"]["words"] == "Approved in the CRM"


def test_coverage_counts_what_is_on_file():
    two = person_of(item(1, "c1"), item(2, "c2", intake_id="i2"))
    report = detail(
        two,
        comparisons={"c1": pair(scene_differences="lighting_condition"), "c2": pair()},
        visits={},
    )
    assert report["coverage"]["differs"] == {"have": 1, "of": 2}
    assert report["coverage"]["strength"] == {"have": 2, "of": 2}
    assert report["coverage"]["note"] == {"have": 0, "of": 2}          # every note is the default "Fraud"
    assert report["coverage"]["crm"] == {"have": 0, "of": 2}
    assert report["coverage"]["emp"] == {"have": 1, "of": 1}
    assert report["employee"] == {"code": "EKR-3453", "active": True, "state": "West Bengal",
                                  "manager": "R. Sen", "joined": "2021-06-01"}
    assert report["activity"] == {"photos_checked": 92, "photos_flagged": 71, "visits_filed": 233}


def test_summary_counts_different_and_same_ihb_and_the_dates():
    same = pair(right_dealer_id="233120949")
    report = detail(
        person_of(item(1, "c1", decided_at="2026-10-30 18:42:39"),
                  item(2, "c2", intake_id="i2", visit_date="2026-04-20", decided_at="2026-10-29 14:17:43")),
        comparisons={"c1": pair(), "c2": same},
    )
    assert report["summary"] == {
        "frauds": 2, "different_ihb": 1, "same_ihb": 1,
        "first_filed": "2026-04-15", "last_filed": "2026-04-20",
        "first_ruled": "2026-10-29", "last_ruled": "2026-10-30"}


def test_an_employee_with_only_refusals_has_no_cases():
    refusal = item(kind="refusal", why_refused="The building is not in the frame")
    report = detail(person_of(refusal), comparisons={})
    assert report["frauds"] == []
    assert report["summary"]["frauds"] == 0 and report["coverage"]["strength"] == {"have": 0, "of": 0}
    assert report["refusals"] == [refusal]


def test_crm_unavailable_is_reported_and_leaves_the_postgres_details():
    report = detail(person_of(item()), visits={}, places={}, steel={}, employee=None, crm_ok=False)
    case = report["frauds"][0]
    assert report["sources"] == {"crm": "unavailable"}
    assert case["crm_review"] is None and case["filed"]["visit_time"] is None
    assert case["similarity_pct"] == 97 and report["employee"] is None
    assert report["coverage"]["crm"] == {"have": 0, "of": 1}
