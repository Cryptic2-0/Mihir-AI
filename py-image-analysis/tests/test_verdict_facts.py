"""The named facts: what is known about one upload, read off its brief."""
from app.core.candidates import Candidate
from app.core.judgement import Brief
from app.core.verdict_facts import collect, source
from app.core.verdict_rules import FACTS

SITE = {"construction_present": True, "primary_subject": "construction_site",
        "construction_stage": "brickwork", "faces_visible_count": 0}


def _candidate(index, **known):
    return Candidate(index=index, source_url=f"s3://c{index}.jpg", image_id=f"img_{index}", **known)


def _brief(*candidates, fields=None):
    upload = Candidate(index=0, source_url="s3://upload.jpg", image_id="img_upload",
                       dealer_id="D1", post_user="U1", fields=dict(SITE if fields is None else fields))
    return Brief(upload=upload, candidates=list(candidates))


def test_every_fact_is_always_present():
    found = collect(_brief())
    assert set(found) == set(FACTS)
    assert found["photos_compared"] == 0 and found["own_photos_compared"] == 0
    assert found["own_best_similarity"] is None and found["other_best_similarity"] is None
    assert found["same_file_other_account"] is False and found["ai_shape"] is False
    assert found["judge_asked"] is False and found["judge_verdict"] == "none"


def test_an_identical_file_on_another_account():
    brief = _brief(_candidate(1, same_image=True, same_dealer=False))
    found = collect(brief)
    assert found["same_file_other_account"] is True
    assert found["same_file_same_account"] is False
    assert source(brief, "same_file_other_account") == 1


def test_an_identical_file_on_an_unreadable_account_counts_as_the_same_account():
    found = collect(_brief(_candidate(1, same_image=True, same_dealer=None)))
    assert found["same_file_same_account"] is True
    assert found["same_file_other_account"] is False


def test_a_same_shot_is_not_also_counted_when_the_file_is_identical():
    found = collect(_brief(_candidate(1, same_image=True, near_copy="same_frame", same_dealer=True)))
    assert found["same_file_same_account"] is True
    assert found["same_shot_same_account"] is False


def test_an_edited_copy_and_a_second_view_are_told_apart_by_account():
    brief = _brief(
        _candidate(1, near_copy="same_frame", same_dealer=False),
        _candidate(2, near_copy="same_view", same_dealer=True),
        _candidate(3, near_copy="same_view", same_dealer=False),
    )
    found = collect(brief)
    assert found["same_shot_other_account"] is True and found["same_shot_same_account"] is False
    assert found["same_view_same_account"] is True and found["same_view_other_account"] is True
    assert source(brief, "same_shot_other_account") == 1
    assert source(brief, "same_view_other_account") == 3


def test_own_and_other_best_matches_are_kept_apart():
    brief = _brief(
        _candidate(1, same_dealer=True, similarity=0.62, fields=dict(SITE)),
        _candidate(2, same_dealer=True, similarity=0.71, fields=dict(SITE)),
        _candidate(3, same_dealer=False, similarity=0.88, distance_m=41000.0),
        _candidate(4, same_dealer=False, similarity=0.50, distance_m=120.0),
    )
    found = collect(brief)
    assert found["photos_compared"] == 4 and found["own_photos_compared"] == 2
    assert found["own_best_similarity"] == 0.71
    assert found["own_best_agreement"] == 1.0
    assert found["other_best_similarity"] == 0.88
    assert found["other_best_distance_km"] == 41.0
    assert source(brief, "own_best_similarity") == 2
    assert source(brief, "other_best_similarity") == 3


def test_an_identical_file_is_not_one_of_the_accounts_own_photos_to_be_unlike():
    found = collect(_brief(_candidate(1, same_dealer=True, same_image=True, similarity=1.0)))
    assert found["own_photos_compared"] == 0 and found["own_best_similarity"] is None


def test_own_agreement_is_empty_when_no_own_photo_was_ever_read():
    found = collect(_brief(_candidate(1, same_dealer=True, similarity=0.4)))
    assert found["own_best_similarity"] == 0.4 and found["own_best_agreement"] is None


def test_building_work_is_unknown_when_the_question_was_never_answered():
    assert collect(_brief(fields={}))["building_work"] == "unknown"
    assert collect(_brief(fields={"construction_present": None}))["building_work"] == "unknown"
    assert collect(_brief(fields={"construction_present": False}))["building_work"] == "no"
    assert collect(_brief())["building_work"] == "yes"


def test_the_photo_facts_come_off_the_questionnaire_and_the_shape_is_handed_in():
    found = collect(_brief(fields={"faces_visible_count": 1, "rephotograph_suspected": True}),
                    ai_shape=True)
    assert found["selfie"] is True and found["screen_photo"] is True and found["ai_shape"] is True
    assert collect(_brief())["selfie"] is False


def test_without_an_answer_the_judge_said_nothing():
    found = collect(_brief(_candidate(1, similarity=0.9)))
    assert found["judge_asked"] is False and found["judge_verdict"] == "none"
    assert found["judge_says_reused"] is False and found["judge_similarity"] is None
    assert found["judge_same_account"] == "unknown"


def test_judge_facts_follow_the_candidate_it_named():
    brief = _brief(
        _candidate(1, same_dealer=True, similarity=0.97),
        _candidate(2, same_dealer=False, similarity=0.93),
    )
    answer = {"candidate": 2, "pair": "same_photo", "fraud": "fraud",
              "fraud_kind": "reused_photograph", "fraud_confidence": 0.8}
    found = collect(brief, answer)
    assert found["judge_asked"] is True and found["judge_verdict"] == "fraud"
    assert found["judge_kind"] == "reused_photograph" and found["judge_says_reused"] is True
    assert found["judge_similarity"] == 0.93 and found["judge_same_account"] == "no"
    assert collect(brief, {**answer, "candidate": 1})["judge_same_account"] == "yes"


def test_a_judge_that_named_nobody_has_no_similarity():
    found = collect(_brief(_candidate(1, similarity=0.9)),
                    {"candidate": None, "pair": "different", "fraud": "suspected",
                     "fraud_kind": "wrong_time"})
    assert found["judge_verdict"] == "suspected" and found["judge_says_reused"] is False
    assert found["judge_similarity"] is None and found["judge_same_account"] == "unknown"


def test_an_answer_outside_the_vocabulary_reads_as_nothing_said():
    found = collect(_brief(), {"fraud": "definitely", "fraud_kind": "vibes", "pair": "close"})
    assert found["judge_verdict"] == "none" and found["judge_kind"] == "none"
