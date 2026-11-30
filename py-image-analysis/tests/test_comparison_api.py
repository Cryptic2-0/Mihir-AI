"""The four /compare routes, and the rule that decides what they may say.

The load-bearing test in this file is `test_no_backend_or_scene_field_ever_reaches
_a_response`. The Verdict screen is specified by subtraction -- it shows the
result and the processing and *nothing else* -- and a specification of that shape
is only real if something checks it. So the check is by name, against the
questionnaire's own field list and against the log's own column list, and it runs
on a fully-populated response rather than on the model definition: a field added
to either side cannot leak in unnoticed.
"""
import pytest

from app.core.comparison_record import COMPARISON_COLUMNS, comparison_id
from app.core.image_fields import MODEL_FIELDS
from app.core.visit_db import DealerOption, VisitDetail

LEFT = "https://example.invalid/left.png"
RIGHT = "https://example.invalid/right.png"
THIRD = "https://example.invalid/third.png"


class FakeUrlStore:
    def __init__(self, mapping):
        self._mapping = dict(mapping)

    def image_ids_for_urls(self, urls):
        return {url: self._mapping[url] for url in urls if url in self._mapping}


class FakeVectorStore:
    def __init__(self, vectors):
        self._vectors = dict(vectors)

    def get_vectors(self, doc_ids):
        return {i: self._vectors[i] for i in doc_ids if i in self._vectors}


class FakeVisitDb:
    def __init__(self, details=None):
        self._details = dict(details or {})

    def details_for_urls(self, urls):
        return {url: self._details[url] for url in urls if url in self._details}

    # The dealer box resolves anything that is not all digits as a NAME, against
    # the CRM's master -- see `app.core.dealer_search.resolve`. The ids in this
    # file are "D1"/"D2", which are not digits, so every dealer filter here takes
    # that path and needs a master to ask. Matched the way the real one does:
    # case-insensitively, anywhere inside the text.
    def dealers_matching(self, query, limit=500):
        text = str(query or "").strip().lower()
        found = {
            detail.dealer_id
            for detail in self._details.values()
            if detail.dealer_id and text in detail.dealer_id.lower()
        }
        return [DealerOption(dealer_id=one, dealer_name=one) for one in sorted(found)][:limit]

    def dealer_names(self, dealer_ids):
        return {}

    # The list route asks this for the registered address and the state mix.
    # Answering with an empty map rather than leaving it off: absent, it raises
    # inside `dealer_search`, which is caught and logged, and every test in this
    # file would print a warning about a failure that is really just a fake.
    def dealer_profiles(self, dealer_ids):
        return {}


def visit(url, day="2026-08-01", lat=22.5726, lon=88.3639, dealer="D1", user="U1"):
    return VisitDetail(
        source_url=url, visit_date=day, entry_timestamp=f"{day} 09:00:00",
        latitude=lat, longitude=lon, dealer_id=dealer, post_user=user,
    )


@pytest.fixture(autouse=True)
def wired(monkeypatch, record_db):
    """Both corpus lookups faked, the log real -- and bound to the TEST database.

    The store is given the test handle **explicitly** rather than by patching
    `get_record_db`, and that is not a style choice. `comparison_record` imports
    that function at module scope, so patching `app.core.record_db.get_record_db`
    leaves the store's own binding untouched and every write in this file lands
    in whatever `RECORD_DB_HOST` points at. It did, once, before this fixture was
    written this way. `tests/conftest.py` builds `scene_records` and `url_records`
    the same way and for the same reason.

    The log itself is real because what is worth testing about saving is that a
    `DECIMAL(9,6)` gives back the similarity that went in, and that re-saving one
    pair updates rather than colliding on the key. A fake would test the fake.
    """
    if record_db is None:
        pytest.skip("No record database; see tests/conftest.py::record_tables")

    from app.core import approval_record, comparison_record
    from app.core.approval_record import ApprovalRecordStore
    from app.core.approval_record import TABLE as APPROVAL_TABLE
    from app.core.comparison_record import TABLE, ComparisonRecordStore

    # The tables are the migrations' (tests/conftest.py applies them).
    # Before, not after: a run that dies mid-test leaves the evidence behind and
    # the next run still starts clean. `clean_record_tables` in conftest.py does
    # the same for the other three, and does not know about this one.
    record_db.execute(f"DELETE FROM {TABLE}")
    comparison_record._comparison_records = ComparisonRecordStore(record_db)

    # `image_approvals` too, and cleared for the same reason: `save()` always
    # compares LEFT against RIGHT, so the pair's `comparison_id` is the same
    # hash across every test in this file. Without a clean table, a tick left
    # by one test would still be sitting on the row the next test reads back.
    record_db.execute(f"DELETE FROM {APPROVAL_TABLE}")
    approval_record._approval_records = ApprovalRecordStore(record_db)

    # The head office queue, bound the same way and for the same reason. It is a
    # different decision from the tick above -- keyed on the photograph, not the
    # pair -- and the Verdict response joins it, so a test asserting on that join
    # has to write into the same database the endpoint reads.
    from app.core import intake_challenge, review_record
    from app.core.intake_challenge import TABLE as CHALLENGE_TABLE
    from app.core.intake_challenge import IntakeChallengeStore
    from app.core.review_record import TABLE as REVIEW_TABLE
    from app.core.review_record import ReviewStore

    record_db.execute(f"DELETE FROM {REVIEW_TABLE}")
    reviews = ReviewStore(record_db)
    review_record._reviews = reviews
    # The getter itself, not only its cache: `no_live_clients` replaces
    # `get_review_store` with a guard, so the cached store is never reached.
    monkeypatch.setattr("app.core.review_record.get_review_store", lambda: reviews)
    record_db.execute(f"DELETE FROM {CHALLENGE_TABLE}")
    intake_challenge._intake_challenges = IntakeChallengeStore(record_db)

    monkeypatch.setattr(
        "app.core.url_record.get_url_record_store",
        lambda: FakeUrlStore({LEFT: "img-left", RIGHT: "img-right", THIRD: "img-third"}),
    )
    monkeypatch.setattr(
        "app.core.vector_store_pg.PgVectorStore",
        lambda *a, **k: FakeVectorStore({
            "img-left": [1.0, 0.0, 0.0],
            "img-right": [1.0, 0.0, 0.0],
            "img-third": [0.0, 1.0, 0.0],
        }),
    )
    monkeypatch.setattr(
        "app.core.visit_db.get_visit_db",
        lambda: FakeVisitDb({LEFT: visit(LEFT), RIGHT: visit(RIGHT, day="2026-08-04")}),
    )

    yield record_db
    record_db.execute(f"DELETE FROM {TABLE}")
    comparison_record.reset_comparison_record_store()
    record_db.execute(f"DELETE FROM {APPROVAL_TABLE}")
    approval_record.reset_approval_record_store()
    record_db.execute(f"DELETE FROM {REVIEW_TABLE}")
    review_record.reset_review_store()
    record_db.execute(f"DELETE FROM {CHALLENGE_TABLE}")
    intake_challenge.reset_intake_challenge_store()


def save(client, left=LEFT, right=RIGHT, **fields):
    payload = {"left_url": left, "right_url": right, **fields}
    response = client.post("/api/v1/compare", data=payload)
    assert response.status_code == 200, response.text
    return response.json()


# --- the rule this whole feature is specified by --------------------------------


def test_no_backend_or_scene_field_ever_reaches_a_response(client):
    """The Verdict screen shows the result and the processing. Nothing else.

    Checked on a real, fully-populated response rather than on the model, and by
    name against the two lists a leak would come from: the 55-field vision
    questionnaire, and the log's own columns. The questionnaire had no part in
    this verdict -- it is a cosine between two stored readings -- so its presence
    beside one would imply it voted.
    """
    saved = save(client, note="looks like the same wall", reviewer="soumya")
    listed = client.get("/api/v1/compare").json()["verdicts"][0]
    fetched = client.get(f"/api/v1/compare/{saved['comparison_id']}").json()

    # Every internal identifier, by name. `comparison_id` is the one handle that
    # survives, because a row has to be removable; nothing renders it.
    forbidden = {
        "left_image_id", "right_image_id", "left_url_sha256", "right_url_sha256",
        "image_id", "url_sha256", "vector", "embedding", "namespace", "dimension",
        "metadata_json", "scene_text", "content_sha256",
    }
    for body in (saved, listed, fetched):
        leaked = forbidden.intersection(body)
        assert not leaked, f"internal field(s) {sorted(leaked)} reached a response"
        scene_leak = set(MODEL_FIELDS).intersection(body)
        assert not scene_leak, f"questionnaire field(s) {sorted(scene_leak)} reached a response"


def test_the_log_stores_more_than_the_response_hands_out():
    """If it did not, the test above would be asserting nothing.

    Enumerated rather than derived, and the enumeration is the specification:
    every column of `image_comparisons` is either named here as something a
    reviewer sees, or it is one of the six identifiers the response withholds.
    A column that is neither fails this, which is the point -- a new column has to
    be a deliberate decision about whether it reaches a screen.
    """
    from app.core.comparison_record import JUDGE_COLUMNS
    from app.core.verdict_model import VERDICT_FIELDS

    handed_out = {
        "comparison_id", "compared_at", "first_saved_at", "dealer_id",
        "left_url", "right_url", "similarity", "verdict", "bar",
        "left_visit_date", "right_visit_date", "left_post_user", "right_post_user",
        "distance_m", "days_apart", "elapsed_ms", "cost_usd", "method", "message",
        "reviewer", "note", "same_threshold", "place_threshold", "close_threshold",
        # Layer two's own answer, kept beside the verdict that replaced it.
        "decided_by", "band", "band_bar",
        # Each photograph's own IHB: the Verdict overlay names both, because a
        # pair filed against two accounts was naming only the upload's.
        "left_dealer_id", "right_dealer_id",
        # Layer three: its twenty-odd answers and the shape of the call that got
        # them. Handed out *nested*, under `judgement` -- see the test above, which
        # is why none of these appears at the top level of a response.
        *VERDICT_FIELDS,
        *JUDGE_COLUMNS,
    }
    withheld = set(COMPARISON_COLUMNS) - handed_out
    assert withheld == {
        "left_image_id", "right_image_id", "left_url_sha256", "right_url_sha256",
    }


# --- comparing and saving --------------------------------------------------------


def test_a_comparison_answers_with_the_finding_and_the_processing(client):
    body = save(client)
    # The result.
    assert body["verdict"] == "same_photo"
    assert body["label"] == "The same photograph"
    assert body["tone"] == "flagged"
    assert body["similarity"] == pytest.approx(1.0)
    assert body["similarity_pct"] == 100
    assert body["bar"] == 0.95
    assert body["thresholds"] == {"same": 0.95, "place": 0.9, "close": 0.75}
    assert body["comparable"] is True
    # The processing.
    assert "stored image vectors" in body["method"]
    assert body["cost_usd"] == 0.0
    assert body["elapsed_ms"] >= 0
    assert body["compared_at"]
    # And the two pictures.
    assert body["left_url"] == LEFT
    assert body["right_url"] == RIGHT


def test_the_visit_context_comes_back_with_it(client):
    body = save(client)
    assert body["left_visit_date"] == "2026-08-01"
    assert body["right_visit_date"] == "2026-08-04"
    assert body["days_apart"] == 3
    assert body["same_dealer"] is True
    assert body["same_user"] is True
    assert body["dealer_id"] == "D1"


def test_each_photograph_carries_its_own_ihb(client, monkeypatch):
    """A pair filed against two IHBs names both, not only the upload's."""
    monkeypatch.setattr(
        "app.core.visit_db.get_visit_db",
        lambda: FakeVisitDb({LEFT: visit(LEFT),
                             RIGHT: visit(RIGHT, day="2026-08-04", dealer="D2")}),
    )
    saved = save(client)
    listed = client.get("/api/v1/compare").json()["verdicts"][0]
    fetched = client.get(f"/api/v1/compare/{saved['comparison_id']}").json()
    for body in (saved, listed, fetched):
        assert (body["left_dealer_id"], body["right_dealer_id"]) == ("D1", "D2")
        assert body["same_dealer"] is False


def test_a_saved_verdict_is_read_back_unchanged(client):
    saved = save(client, note="same wall", reviewer="soumya")
    fetched = client.get(f"/api/v1/compare/{saved['comparison_id']}").json()
    assert fetched["verdict"] == saved["verdict"]
    assert fetched["similarity"] == pytest.approx(saved["similarity"])
    assert fetched["note"] == "same wall"
    assert fetched["reviewer"] == "soumya"
    assert fetched["days_apart"] == saved["days_apart"]
    assert fetched["same_dealer"] is True


def test_one_pair_is_one_row_whichever_way_round_it_was_pressed(client):
    """Pressing Save twice must update, not fill the table with one decision."""
    first = save(client, LEFT, RIGHT, note="first look")
    second = save(client, RIGHT, LEFT, note="second look")
    assert first["comparison_id"] == second["comparison_id"]

    listing = client.get("/api/v1/compare").json()
    assert listing["total"] == 1
    assert listing["verdicts"][0]["note"] == "second look"


def test_the_first_time_it_was_recorded_survives_a_re_check(client):
    first = save(client)
    again = save(client, note="checked again")
    assert again["first_saved_at"] == first["first_saved_at"]


def test_a_pair_that_cannot_be_compared_is_saved_as_such(client, monkeypatch):
    monkeypatch.setattr(
        "app.core.url_record.get_url_record_store",
        lambda: FakeUrlStore({LEFT: "img-left"}),
    )
    body = save(client)
    assert body["verdict"] == "not_comparable"
    assert body["comparable"] is False
    assert body["similarity"] is None
    assert body["similarity_pct"] is None
    assert any("never been added" in reason for reason in body["reasons"])
    # And it is kept, because "we could not answer" is worth recording too.
    assert body["saved"] is True
    assert client.get("/api/v1/compare").json()["total"] == 1


def test_a_different_pair_gets_the_different_verdict(client):
    body = save(client, LEFT, THIRD)
    assert body["verdict"] == "different"
    assert body["similarity_pct"] == 0


def test_save_false_answers_without_keeping_it(client):
    body = save(client, save="false")
    assert body["verdict"] == "same_photo"
    assert body["saved"] is False
    assert client.get("/api/v1/compare").json()["total"] == 0


def test_a_blank_link_is_a_400(client):
    response = client.post("/api/v1/compare", data={"left_url": "  ", "right_url": RIGHT})
    assert response.status_code == 400


def test_a_missing_link_is_a_422_from_the_signature(client):
    assert client.post("/api/v1/compare", data={"left_url": LEFT}).status_code == 422


# --- the list the Verdict screen reads -------------------------------------------


def test_the_list_is_newest_first(client):
    """A worklist, not an append log: the row wanted is the one just recorded."""
    save(client, LEFT, RIGHT)
    save(client, LEFT, THIRD)
    verdicts = client.get("/api/v1/compare").json()["verdicts"]
    assert len(verdicts) == 2
    # The `different` pair was saved last, so it is first.
    assert verdicts[0]["verdict"] == "different"


def test_the_lists_rows_and_counters_are_read_at_the_same_time(client, monkeypatch):
    """One after another they cost the sum of every count; together, the slowest one.

    The page's rows, its counters and its verdict mix each wait for the others at a barrier:
    read one after the other, the first waits alone and the barrier breaks.
    """
    import threading

    from app.core import comparison_record

    save(client, LEFT, RIGHT)
    store = comparison_record._comparison_records
    meet = threading.Barrier(3, timeout=5)

    def together(read):
        def wrapped(*args, **kwargs):
            meet.wait()
            return read(*args, **kwargs)
        return wrapped

    monkeypatch.setattr(store, "all", together(store.all))
    monkeypatch.setattr(store, "tallies", together(store.tallies))
    monkeypatch.setattr(store, "verdict_mix", together(store.verdict_mix))
    body = client.get("/api/v1/compare").json()
    assert body["total"] == 1
    assert len(body["verdicts"]) == 1


def test_the_mix_counts_every_saved_row_not_this_page(client):
    save(client, LEFT, RIGHT)
    save(client, LEFT, THIRD)
    body = client.get("/api/v1/compare", params={"limit": 1}).json()
    assert len(body["verdicts"]) == 1
    assert body["total"] == 2
    assert {one["verdict"]: one["saved"] for one in body["mix"]} == {
        "same_photo": 1, "different": 1,
    }


def test_the_list_filters_by_verdict(client):
    save(client, LEFT, RIGHT)
    save(client, LEFT, THIRD)

    same = client.get("/api/v1/compare", params={"verdict": "same_photo"}).json()
    assert same["total"] == 1
    assert same["verdicts"][0]["verdict"] == "same_photo"
    assert client.get("/api/v1/compare", params={"verdict": "close"}).json()["total"] == 0


def test_the_list_filters_by_dealer_and_a_pair_only_has_one_when_both_sides_agree(client):
    """Only LEFT and RIGHT have visit rows, and both are filed under D1.

    THIRD has none, so the LEFT-THIRD pair has no account on it at all -- and
    that is the documented rule rather than an accident: a pair whose two visits
    name different dealers, or where one visit could not be read, has no single
    dealer, and picking either side's would misfile the row.
    """
    save(client, LEFT, RIGHT)
    save(client, LEFT, THIRD)

    mine = client.get("/api/v1/compare", params={"dealer_id": "D1"}).json()
    assert mine["total"] == 1
    assert mine["verdicts"][0]["verdict"] == "same_photo"
    assert client.get("/api/v1/compare", params={"dealer_id": "D9"}).json()["total"] == 0

    # And the unfiled pair is still in the unfiltered list, not lost.
    everything = client.get("/api/v1/compare").json()
    assert everything["total"] == 2
    unfiled = [one for one in everything["verdicts"] if one["dealer_id"] is None]
    assert len(unfiled) == 1
    assert unfiled[0]["verdict"] == "different"


def test_paging(client):
    save(client, LEFT, RIGHT)
    save(client, LEFT, THIRD)
    page = client.get("/api/v1/compare", params={"limit": 1, "offset": 1}).json()
    assert len(page["verdicts"]) == 1
    assert page["offset"] == 1
    assert page["total"] == 2


def test_asking_for_too_many_rows_is_refused(client):
    """Every row draws two photographs from S3."""
    response = client.get("/api/v1/compare", params={"limit": 5000})
    assert response.status_code == 400
    assert "COMPARISON_PAGE_MAX" in response.json()["detail"]


def test_an_empty_list_is_not_an_error(client):
    body = client.get("/api/v1/compare").json()
    assert body["verdicts"] == []
    assert body["total"] == 0
    assert body["saving"] is True


# --- removing ---------------------------------------------------------------------


def test_a_verdict_can_be_taken_off_the_list(client):
    saved = save(client)
    response = client.delete(f"/api/v1/compare/{saved['comparison_id']}")
    assert response.status_code == 200
    assert response.json()["deleted"] is True
    assert client.get("/api/v1/compare").json()["total"] == 0


def test_removing_something_that_is_not_there_is_a_404(client):
    assert client.delete(f"/api/v1/compare/{comparison_id('a', 'b')}").status_code == 404


def test_fetching_something_that_is_not_there_is_a_404(client):
    assert client.get(f"/api/v1/compare/{comparison_id('a', 'b')}").status_code == 404


# --- a reviewer's own tick or cross, apart from the verdict ------------------------


def test_a_fresh_verdict_is_undecided(client):
    saved = save(client)
    assert saved["approved"] is None
    assert saved["approved_by"] is None


def test_approving_sets_the_tick(client):
    saved = save(client)
    response = client.post(
        f"/api/v1/compare/{saved['comparison_id']}/approve",
        data={"approved": True, "reviewer": "soumya"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["approved"] is True
    assert body["approved_by"] == "soumya"
    assert body["approved_at"] is not None
    # The model's own verdict is untouched -- a person's decision is a fact of
    # its own, not a rewrite of what the pipeline concluded.
    assert body["verdict"] == saved["verdict"]


def test_disapproving_sets_the_cross(client):
    saved = save(client)
    response = client.post(
        f"/api/v1/compare/{saved['comparison_id']}/approve",
        data={"approved": False},
    )
    assert response.json()["approved"] is False


def test_the_decision_survives_a_re_read(client):
    saved = save(client)
    client.post(f"/api/v1/compare/{saved['comparison_id']}/approve", data={"approved": True})
    fetched = client.get(f"/api/v1/compare/{saved['comparison_id']}").json()
    listed = client.get("/api/v1/compare").json()["verdicts"][0]
    assert fetched["approved"] is True
    assert listed["approved"] is True


def test_re_comparing_the_same_pair_keeps_the_decision(client):
    """The verdict is recomputed on every re-check; a person's decision is not."""
    saved = save(client)
    client.post(f"/api/v1/compare/{saved['comparison_id']}/approve", data={"approved": True})
    again = save(client)
    assert again["comparison_id"] == saved["comparison_id"]
    assert again["approved"] is True


def test_pressing_the_same_side_again_just_re_records_it(client):
    saved = save(client)
    endpoint = f"/api/v1/compare/{saved['comparison_id']}/approve"
    client.post(endpoint, data={"approved": True})
    response = client.post(endpoint, data={"approved": True})
    assert response.json()["approved"] is True


def test_clearing_goes_back_to_undecided(client):
    saved = save(client)
    endpoint = f"/api/v1/compare/{saved['comparison_id']}/approve"
    client.post(endpoint, data={"approved": True})
    response = client.delete(endpoint)
    assert response.status_code == 200
    assert response.json()["cleared"] is True
    assert client.get(f"/api/v1/compare/{saved['comparison_id']}").json()["approved"] is None


# --- a press settles stage detection ---------------------------------------
#
# A tick is one of the two ways into the stage gate and a cross keeps a
# photograph out of it, but a stage reading is only ever produced by a RUN -- so
# pressing Approve left the Stage detection screen showing nothing until somebody
# happened to run the whole corpus. Measured on the live tables at the time: four
# ticks, three readings, the missing one being the most recent press.


@pytest.fixture
def stage_presses(monkeypatch):
    """Records which photographs stage detection was asked to re-decide about."""
    asked = []
    monkeypatch.setattr(
        "app.core.floor_stage_source.refresh_for_image",
        lambda image_id, **kwargs: asked.append(image_id) or {"image_id": image_id},
    )
    return asked


def test_a_tick_asks_stage_detection_to_re_decide_about_that_photograph(client, stage_presses):
    saved = save(client)
    client.post(
        f"/api/v1/compare/{saved['comparison_id']}/approve", data={"approved": True}
    )
    assert stage_presses, "pressing the tick asked stage detection nothing"


def test_a_cross_asks_the_same_thing(client, stage_presses):
    """The mirror case: a reading of a photograph the gate now refuses comes out."""
    saved = save(client)
    client.post(
        f"/api/v1/compare/{saved['comparison_id']}/approve", data={"approved": False}
    )
    assert stage_presses


def test_clearing_a_decision_asks_the_same_thing(client, stage_presses):
    """Undecided is a third answer and the gate reads it differently from both."""
    saved = save(client)
    endpoint = f"/api/v1/compare/{saved['comparison_id']}/approve"
    client.post(endpoint, data={"approved": True})
    stage_presses.clear()
    client.delete(endpoint)
    assert stage_presses


def test_a_broken_stage_refresh_does_not_fail_the_press(client, monkeypatch):
    """The decision is already written and returned. A stage database that is down
    must not turn a recorded review decision into an error the reviewer sees."""
    def explode(image_id, **kwargs):
        raise RuntimeError("the stage database is not answering")

    monkeypatch.setattr("app.core.floor_stage_source.refresh_for_image", explode)
    saved = save(client)
    response = client.post(
        f"/api/v1/compare/{saved['comparison_id']}/approve", data={"approved": True}
    )
    assert response.status_code == 200
    assert response.json()["approved"] is True


def test_clearing_something_never_decided_is_a_404(client):
    saved = save(client)
    assert client.delete(f"/api/v1/compare/{saved['comparison_id']}/approve").status_code == 404


def test_approving_something_that_was_never_saved_is_a_404(client):
    response = client.post(
        f"/api/v1/compare/{comparison_id('a', 'b')}/approve", data={"approved": True}
    )
    assert response.status_code == 404


# --- layer three, through the endpoint --------------------------------------------
#
# `app/core/judgement.py` is tested on its own in tests/test_judgement.py. What is
# left to check here is the round trip: a judgement written into
# `image_comparisons` and read back out has to be the same shape it went in as --
# and the lists are where that breaks, because a list goes into a TEXT cell and a
# screen that gets `"a; b"` back where it sent `["a", "b"]` renders one chip.


JUDGED = {
    "same_site": "same_site",
    "pair": "same_place",
    "pair_reason": "the same frontage from two angles, three days apart",
    # `progress` is deliberately absent. It raised a flag of its own until
    # 2026-10-14; it no longer does, and the tests that care set it themselves.
    "structural_observations": ["reinforced concrete frame"],
    "safety_compliance": "gaps_visible",
    "safety_observations": ["no helmets on the slab"],
    "site_activity": "active_work",
    "workers_visible": 3,
    "activity_note": "shuttering being tied",
    "fraud": "suspected",
    "fraud_confidence": 0.64,
    "fraud_kind": "reused_photograph",
    "fraud_reasons": [
        "filed against two different dealers",
        "the burned-in timestamp reads 12 March and the visit is dated 4 August",
    ],
    "summary": "One frontage, two accounts. Worth a look.",
}


@pytest.fixture
def judging(monkeypatch):
    """Layer three switched on, with the model call replaced by a fixed answer."""
    from app.core.costing import Usage
    from app.core.judgement import Judgement

    answers = {"fields": dict(JUDGED)}

    async def fake_judge(comparison, **kwargs):
        return Judgement(
            answered=True,
            fields=dict(answers["fields"]),
            model="fake-judge",
            usage=Usage(vision_input_tokens=3800, vision_output_tokens=420, estimated=False),
            cost_usd=0.00219,
            elapsed_ms=1840.0,
            gaps=["the nearby photographs could not be looked up"],
            images_sent=2,
            neighbours_read=4,
        )

    monkeypatch.setattr("app.api.v1.endpoints.compare.judge_enabled", lambda *a: True)
    monkeypatch.setattr("app.api.v1.endpoints.compare.judge_pair", fake_judge)
    return answers


def test_a_judged_verdict_carries_the_whole_scope(client, judging):
    body = save(client)
    judgement = body["judgement"]

    assert judgement["answered"] is True
    # Whether a photograph can be read is NOT here: that is gate 1's question,
    # measured at the front door and stored on `image_intake`.
    assert not [key for key in judgement if key.startswith("quality")]
    # 1. whether the site moved on. The RUNG is not here -- it is answered on
    #    the Stage detection screen, off every photograph of the site.
    assert "progress" in judgement
    assert "stage" not in judgement
    assert "floor_level" not in judgement
    assert "indicators" not in judgement
    # 3. the structure, observed. The calculation is refused, in words.
    assert judgement["structural_observations"] == ["reinforced concrete frame"]
    assert "not performed" in judgement["structural_basis"]
    # 4. safety compliance.
    assert judgement["safety_compliance"] == "gaps_visible"
    # 5. site activity and workforce.
    assert judgement["site_activity"] == "active_work"
    assert judgement["workers_visible"] == 3
    # And the fraud determination.
    assert judgement["fraud"] == "suspected"
    assert judgement["fraud_kind"] == "reused_photograph"
    assert len(judgement["fraud_reasons"]) == 2


def test_the_model_decides_the_verdict_and_the_bars_are_kept_beside_it(client, judging):
    """LEFT and RIGHT are the same vector here, so the bars say `same_photo` at
    1.0. The judgement says `same_place`, and both survive on the row."""
    body = save(client)
    assert body["verdict"] == "same_place"
    assert body["decided_by"] == "judgement"
    assert body["band"] == "same_photo"
    assert body["band_bar"] == 0.95
    assert body["bar"] is None
    assert body["similarity"] == pytest.approx(1.0)
    assert "Gemini verdict" in body["method"]
    assert body["cost_usd"] == pytest.approx(0.00219)


def test_a_judged_verdict_survives_the_round_trip_through_the_table(client, judging):
    """The lists are the part that breaks. They go into one TEXT cell."""
    saved = save(client)
    fetched = client.get(f"/api/v1/compare/{saved['comparison_id']}").json()
    listed = client.get("/api/v1/compare").json()["verdicts"][0]

    for body in (fetched, listed):
        judgement = body["judgement"]
        assert judgement["answered"] is True
        assert judgement["structural_observations"] == ["reinforced concrete frame"]
        assert judgement["fraud_reasons"] == JUDGED["fraud_reasons"]
        assert judgement["safety_observations"] == ["no helmets on the slab"]
        assert judgement["gaps"] == ["the nearby photographs could not be looked up"]
        assert judgement["fraud_confidence"] == pytest.approx(0.64)
        assert judgement["workers_visible"] == 3
        assert judgement["model"] == "fake-judge"
        assert judgement["images_sent"] == 2
        assert judgement["neighbours_read"] == 4
        assert body["verdict"] == "same_place"
        assert body["band"] == "same_photo"
        assert body["decided_by"] == "judgement"


def test_a_reason_with_a_comma_in_it_survives_being_flattened(client, judging):
    """Why the separator is a semicolon. A reason is a sentence, sentences carry
    commas, and splitting a re-read cell on "," would turn one reason into two."""
    judging["fields"]["fraud_reasons"] = ["filed against 40219, and again against 33107"]
    saved = save(client)
    fetched = client.get(f"/api/v1/compare/{saved['comparison_id']}").json()
    assert fetched["judgement"]["fraud_reasons"] == [
        "filed against 40219, and again against 33107"
    ]


def test_the_list_filters_by_the_fraud_call(client, judging):
    save(client, LEFT, RIGHT)
    judging["fields"] = {**JUDGED, "fraud": "no_evidence", "fraud_kind": None,
                         "fraud_reasons": []}
    save(client, LEFT, THIRD)

    flagged = client.get("/api/v1/compare", params={"fraud": "suspected"}).json()
    assert flagged["total"] == 1
    assert flagged["verdicts"][0]["judgement"]["fraud"] == "suspected"
    assert client.get("/api/v1/compare", params={"fraud": "fraud"}).json()["total"] == 0

    everything = client.get("/api/v1/compare").json()
    assert everything["total"] == 2
    assert {one["fraud"]: one["saved"] for one in everything["fraud_mix"]} == {
        "suspected": 1, "no_evidence": 1,
    }


def test_the_stage_filter_is_gone_and_is_not_silently_honoured(client, judging):
    """The column went with the question. FastAPI ignores an unknown query
    parameter, so the risk is a caller sending `stage=` and being handed the
    whole table as though it had been narrowed -- which is why this asserts the
    count is unnarrowed rather than asserting a 422."""
    save(client, LEFT, RIGHT)
    judging["fields"] = {**JUDGED, "structural_observations": ["load-bearing brick"]}
    save(client, LEFT, THIRD)

    everything = client.get("/api/v1/compare").json()
    asked = client.get("/api/v1/compare", params={"stage": "slab_cast"}).json()
    assert everything["total"] == 2
    assert asked["total"] == everything["total"]
    assert "stage" not in asked


def test_the_two_filters_and_together(client, judging):
    """"The pairs this dealer was flagged on" is one question, not two."""
    save(client, LEFT, RIGHT)  # dealer D1
    both = client.get(
        "/api/v1/compare", params={"dealer_id": "D1", "fraud": "suspected"}
    ).json()
    assert both["total"] == 1
    mismatched = client.get(
        "/api/v1/compare", params={"dealer_id": "D1", "fraud": "no_evidence"}
    ).json()
    assert mismatched["total"] == 0


def test_a_judgement_that_could_not_answer_leaves_the_bars_deciding(client, monkeypatch):
    from app.core.judgement import unavailable

    async def refuse(comparison, **kwargs):
        return unavailable("Gemini API returned 503 for model 'gemini-2.5-flash'")

    monkeypatch.setattr("app.api.v1.endpoints.compare.judge_enabled", lambda *a: True)
    monkeypatch.setattr("app.api.v1.endpoints.compare.judge_pair", refuse)

    body = save(client)
    assert body["verdict"] == "same_photo"
    assert body["decided_by"] == "thresholds"
    assert body["band"] == "same_photo"
    assert body["judgement"]["answered"] is False
    assert "503" in body["judgement"]["unavailable"]
    assert any("no model verdict" in reason for reason in body["reasons"])
    # And that is what comes back out of the table, rather than a blank verdict.
    fetched = client.get(f"/api/v1/compare/{body['comparison_id']}").json()
    assert fetched["judgement"]["answered"] is False
    assert "503" in fetched["judgement"]["unavailable"]
    assert fetched["verdict"] == "same_photo"


def test_judge_false_skips_the_layer_for_one_press(client, judging):
    body = save(client, judge="false")
    assert body["judgement"]["answered"] is False
    assert body["verdict"] == "same_photo"
    assert body["decided_by"] == "thresholds"
    assert body["cost_usd"] == 0.0
    assert any("nothing was spent" in reason for reason in body["reasons"])


def test_a_row_written_before_layer_three_reads_back_as_never_judged(client):
    """Every deployed row is one of these, and `answered: false` with a reason is
    the honest shape for it -- not a blank progress and a blank fraud call."""
    saved = save(client)
    fetched = client.get(f"/api/v1/compare/{saved['comparison_id']}").json()
    assert fetched["judgement"]["answered"] is False
    assert "switched off" in fetched["judgement"]["unavailable"]
    assert fetched["judgement"]["progress"] is None
    assert fetched["judgement"]["structural_observations"] == []
    assert fetched["decided_by"] == "thresholds"
    assert fetched["band"] == "same_photo"


def test_no_layer_three_field_leaks_to_the_top_level_of_a_response(client, judging):
    """They are handed out nested, under `judgement`. A `progress` sitting beside
    `verdict` at the top level would read as a column of the comparison rather
    than as part of one conclusion -- and `summary` and `pair` are generic enough
    at the top level to be mistaken for the comparison's own."""
    from app.core.verdict_model import VERDICT_FIELDS

    saved = save(client)
    listed = client.get("/api/v1/compare").json()["verdicts"][0]
    fetched = client.get(f"/api/v1/compare/{saved['comparison_id']}").json()
    for body in (saved, listed, fetched):
        leaked = set(VERDICT_FIELDS).intersection(body)
        assert not leaked, f"{sorted(leaked)} reached the top level of a response"
        assert set(VERDICT_FIELDS) <= set(body["judgement"])


# --- with no record database at all -----------------------------------------------


def test_with_no_record_database_a_comparison_still_answers(client, monkeypatch):
    """Comparisons work and are forgotten. A screen that says so beats a 503."""
    monkeypatch.setattr("app.api.v1.endpoints.compare.record_db_enabled", lambda *a: False)
    body = save(client)
    assert body["verdict"] == "same_photo"
    assert body["saved"] is False

    listing = client.get("/api/v1/compare").json()
    assert listing["saving"] is False
    assert listing["verdicts"] == []


# --- the four reasons, and the filter that finds them -----------------------------
#
# `app/core/verdict_model.FLAG_RULES` is the one definition of what puts a row on a
# reviewer's worklist, and it has TWO implementations: `flags_for`, which reads one
# answer, and `comparison_record._flag_predicate`, which narrows the whole table in
# SQL. The filter has to be SQL -- a page of twenty rows with three flagged ones in
# it is not a page of three flagged rows, and paging over that difference skips work
# silently -- so the second implementation is unavoidable, and the load-bearing test
# in this section is the one asserting the two pick the same rows.


# One triggering value per rule, with the sentence the screen prints beside it.
TRIGGERS = [
    ("too_similar", {"pair": "same_photo", "pair_reason": "one picture, two visits"}),
    ("too_different", {"dealer_match": "too_different",
                       "dealer_match_note": "the closest of 4 is 52% alike by image"}),
]

# `ppe` and `ppe_note` were fields of the verdict and are gone -- not merely
# unflagged. A helmet is not evidence about whether a record describes the visit
# it is filed against, so it is no longer part of this layer at all;
# `safety_compliance` carries what survives, derived one layer down from the
# questionnaire's own `ppe_observed`.

# There is no list of "recorded but not grounds for work" any more. It held the
# quality columns, and those have gone from this layer altogether: gate 1 measures
# whether a photograph can be read, refuses what it cannot, and stores the numbers
# on `image_intake`.
#
# The rule they guarded still holds and is still tested -- a reference is evidence
# about the upload and never a thing being reviewed, which
# `tests/test_scene_verdict.py` checks directly against `derive`.


def _judged(judging, **overrides):
    """One judgement: JUDGED with these fields replaced.

    JUDGED itself raises nothing -- `same_place`, two fit-enough photographs, and
    no progress or PPE answer at all -- which is what makes it the right baseline.
    Every flag in this section is caused by the override and by nothing else.
    """
    judging["fields"] = {**JUDGED, **overrides}
    return judging


@pytest.mark.parametrize("key, answer", TRIGGERS, ids=[f"{k}-{i}" for i, (k, _) in enumerate(TRIGGERS)])
def test_each_of_the_four_reasons_flags_a_row(client, judging, key, answer):
    _judged(judging, **answer)
    body = save(client)

    assert [flag["key"] for flag in body["flags"]] == [key]
    assert body["flagged"] is True
    # The label and the reason are the words the screen prints, so they come off
    # the server rather than being written a second time in the browser.
    assert body["flags"][0]["label"]
    assert body["flags"][0]["reason"]
    # And the detail is the model's own sentence, never a restatement of the value.
    assert body["flags"][0]["detail"]


def test_the_reasons_are_worst_first(client, judging):
    """A row can raise several, and the order is `FLAG_RULES`' own -- the order a
    reviewer would have put them in, not the order the questions are asked."""
    _judged(
        judging,
        pair="same_photo",
        pair_reason="one picture, two visits",
        dealer_match="too_different",
        dealer_match_note="the closest of 4 is 52% alike by image",
        progress="regressed",
        progress_note="earlier than March",
    )
    # Two, and there is no third to raise: `blurry`, `ppe` and `not_progressing`
    # were rules here and are gone. A stalled site is read, not flagged.
    assert [flag["key"] for flag in save(client)["flags"]] == [
        "too_similar", "too_different",
    ]


def test_a_judgement_that_raises_nothing_carries_no_flags(client, judging):
    """The ordinary outcome, and it is not a pass -- see the screen's own wording.

    `same_place` with a visible gap in safety practice and a *suspected* fraud
    call is a row with plenty on it, none of which is one of the four reasons.
    That is the point: the worklist is short because the rules are few, not
    because the judgements are thin.
    """
    body = save(client)
    assert body["flags"] == []
    assert body["flagged"] is False
    assert body["judgement"]["fraud"] == "suspected"


def test_a_row_layer_three_never_judged_raises_nothing(client):
    """An unjudged row has no answers to read, and absence is not a finding."""
    body = save(client)
    assert body["judgement"]["answered"] is False
    assert body["flags"] == []
    assert body["flagged"] is False


def test_the_flagged_filter_picks_exactly_the_rows_the_rules_do(client, judging):
    """**The load-bearing test of this section.** One definition, two
    implementations, and the whole design rests on them agreeing about every row.
    """
    from app.core.verdict_model import flags_for

    _judged(judging, pair="same_photo", pair_reason="one picture twice")
    save(client, left=LEFT, right=RIGHT)
    # A live rule of its own. It was a regressed site until `not_progressing` was
    # removed (2026-10-14); a stalled site is read now, not flagged.
    _judged(judging, dealer_match="too_different",
            dealer_match_note="the closest of 4 is 52% alike by image")
    save(client, left=LEFT, right=THIRD)
    _judged(judging)  # raises nothing
    save(client, left=RIGHT, right=THIRD)

    everything = client.get("/api/v1/compare?limit=50").json()["verdicts"]
    assert len(everything) == 3

    by_rules = {row["comparison_id"] for row in everything if flags_for(row["judgement"])}
    by_sql = {
        row["comparison_id"]
        for row in client.get("/api/v1/compare?limit=50&flagged=true").json()["verdicts"]
    }
    assert by_sql == by_rules
    assert len(by_sql) == 2

    # The other side of it, which is its own query rather than a negation the
    # caller is left to work out.
    unflagged = client.get("/api/v1/compare?limit=50&flagged=false").json()["verdicts"]
    assert {row["comparison_id"] for row in unflagged} == {
        row["comparison_id"] for row in everything
    } - by_sql
    assert all(row["flags"] == [] for row in unflagged)


def test_an_empty_column_never_matches_a_rule(client):
    """Every one of these columns is `TEXT NOT NULL DEFAULT ''`, so a row written
    before the question was asked holds the empty string -- and a filter matching
    it would put the whole pre-existing table on the worklist."""
    save(client)  # unjudged: every layer-three column is ''
    assert client.get("/api/v1/compare?flagged=true").json()["verdicts"] == []
    assert len(client.get("/api/v1/compare?flagged=false").json()["verdicts"]) == 1


def test_the_counters_carry_every_reason_including_the_zeroes(client, judging):
    """"0 rows where the equipment was not worn" is a fact about the table, and an
    absent key is not. So all four come back, in rule order, always."""
    from app.core.verdict_model import FLAG_RULES

    _judged(judging, pair="same_photo", pair_reason="one picture twice")
    save(client)

    body = client.get("/api/v1/compare").json()
    assert [one["key"] for one in body["flag_mix"]] == [rule["key"] for rule in FLAG_RULES]
    assert all(one["label"] for one in body["flag_mix"])
    counted = {one["key"]: one["rows"] for one in body["flag_mix"]}
    assert counted["too_similar"] == 1
    assert "not_progressing" not in counted


def test_the_flagged_total_is_rows_and_not_the_sum_of_the_reasons(client, judging):
    """One row raising several reasons is one piece of work. Summing `flag_mix`
    would report one per reason, which is a screen telling a reviewer there is
    more to do than there is.

    The row raises two of the rules, and carries an unreadable upload and a PPE
    reading besides -- neither of which is a rule any more, so neither may add to
    either figure.
    """
    _judged(
        judging,
        pair="same_photo", pair_reason="one picture twice",
        dealer_match="too_different", dealer_match_note="the closest of 4 is 52% alike",
    )
    save(client)

    body = client.get("/api/v1/compare").json()
    raised = {one["key"]: one["rows"] for one in body["flag_mix"]}
    assert raised == {"too_similar": 1, "too_different": 1}
    assert sum(raised.values()) == 2
    assert body["flagged_total"] == 1


def test_the_counters_do_not_move_with_the_filter(client, judging):
    """They answer "how much work is there". Narrowed by the filter they would
    only ever tell a reviewer what they had just selected."""
    _judged(judging, pair="same_photo", pair_reason="one picture twice")
    save(client, left=LEFT, right=RIGHT)
    _judged(judging)
    save(client, left=RIGHT, right=THIRD)

    plain = client.get("/api/v1/compare").json()
    filtered = client.get("/api/v1/compare?flagged=true").json()
    assert filtered["flag_mix"] == plain["flag_mix"]
    assert filtered["flagged_total"] == plain["flagged_total"] == 1
    # `total` IS the filter's own count, because that is what the paging is over.
    assert plain["total"] == 2
    assert filtered["total"] == 1
    assert filtered["flagged"] is True


# --- and the same filter one grain finer ------------------------------------------
#
# `flag` narrows the worklist to ONE of the four. It is the same argument `flagged`
# is, one level down: "the reused photographs" and "the unreadable ones" are
# different work, often for different people, and narrowing four reasons to one in
# the browser pages over the difference exactly as filtering flagged rows in the
# browser did.


@pytest.mark.parametrize("key", ["too_similar", "too_different"])
def test_the_reason_filter_picks_exactly_the_rows_that_one_rule_does(client, judging, key):
    """The load-bearing test again, per rule: `_flag_predicate(key)` in SQL has to
    pick the rows `flags_for` raises that key on, and no others."""
    from app.core.verdict_model import flags_for

    _judged(judging, pair="same_photo", pair_reason="one picture twice")
    save(client, left=LEFT, right=RIGHT)
    _judged(judging, dealer_match="too_different",
            dealer_match_note="the closest of 4 is 52% alike by image")
    save(client, left=LEFT, right=THIRD)
    _judged(judging, progress="no_change", progress_note="the same bare frame")
    save(client, left=RIGHT, right=THIRD)

    everything = client.get("/api/v1/compare?limit=50").json()["verdicts"]
    by_rules = {
        row["comparison_id"]
        for row in everything
        if key in {flag["key"] for flag in flags_for(row["judgement"])}
    }
    narrowed = client.get(f"/api/v1/compare?limit=50&flag={key}").json()
    assert {row["comparison_id"] for row in narrowed["verdicts"]} == by_rules
    # And every row it returns really does carry it, read back off the response.
    assert all(
        key in {flag["key"] for flag in row["flags"]} for row in narrowed["verdicts"]
    )
    assert narrowed["total"] == len(by_rules)
    assert narrowed["flag"] == key


def test_a_row_raising_several_reasons_is_found_under_each_of_them(client, judging):
    """One row, two reasons, and it is the answer to two different questions.
    The reason filter is not a partition of the table and must not behave as one.
    A stalled site on the same row is read and raises nothing."""
    _judged(
        judging,
        pair="same_photo", pair_reason="one picture twice",
        dealer_match="too_different", dealer_match_note="the closest of 4 is 52% alike",
        progress="no_change", progress_note="the same bare frame",
    )
    saved = save(client)

    for key in ("too_similar", "too_different"):
        found = client.get(f"/api/v1/compare?flag={key}").json()
        assert [row["comparison_id"] for row in found["verdicts"]] == [
            saved["comparison_id"]
        ]
    assert client.get("/api/v1/compare?flag=not_progressing").status_code == 400


def test_a_reason_nobody_defines_is_rejected_rather_than_ignored(client):
    """A filter that silently ignores what it was asked for answers "no work" to a
    typo -- which tells a reviewer their queue is clear when it is not."""
    answer = client.get("/api/v1/compare?flag=no_helmet")
    assert answer.status_code == 400
    assert "too_similar" in answer.json()["detail"]
    # And the retired rule is not offered: a 400 naming a key the service no
    # longer has would send somebody to filter on it next.
    assert "no_ppe" not in answer.json()["detail"]


def test_the_reason_and_the_dealer_and_together(client, judging):
    """"The reused photographs filed under this dealer" is one question."""
    _judged(judging, pair="same_photo", pair_reason="one picture twice")
    save(client)  # dealer D1

    assert client.get(
        "/api/v1/compare", params={"dealer_id": "D1", "flag": "too_similar"}
    ).json()["total"] == 1
    assert client.get(
        "/api/v1/compare", params={"dealer_id": "D9", "flag": "too_similar"}
    ).json()["total"] == 0


def test_the_reason_counters_are_narrowed_by_the_dealer_too(client, judging):
    """They do not move with `flagged` or `flag` -- but the dealer is not one of
    those, and `flagged_total` beside them IS narrowed by it.

    `dealer_search.resolve` answers a NAME with a list of numbers and leaves the
    number unset, and the state filter narrows to a list too, clearing the number
    as it intersects. So a `flag_mix` that took only the number counted the whole
    table under every name and every state while the total beside it counted the
    dealer's own rows -- and a reason could be reported as raised by more rows
    than the filter admitted existed.
    """
    _judged(judging, pair="same_photo", pair_reason="one picture twice")
    save(client)  # dealer D1, and flagged

    mine = client.get("/api/v1/compare", params={"dealer_id": "D1"}).json()
    assert mine["flagged_total"] == 1
    assert sum(one["rows"] for one in mine["flag_mix"]) >= 1

    # D9 is nobody. The filter admits no rows at all, so no reason may claim one.
    nobody = client.get("/api/v1/compare", params={"dealer_id": "D9"}).json()
    assert nobody["total"] == 0
    assert nobody["flagged_total"] == 0
    assert all(one["rows"] == 0 for one in nobody["flag_mix"])


def test_the_counters_do_not_move_with_the_reason_filter(client, judging):
    """Same rule as `flagged`: they answer "how much work is there", and the whole
    point of the tiles is that a reviewer can see the other three while looking at
    one."""
    _judged(judging, pair="same_photo", pair_reason="one picture twice")
    save(client, left=LEFT, right=RIGHT)
    # A row raising a DIFFERENT reason, so narrowing to one still leaves another
    # for the tiles to report. It has been a PPE row, an unreadable one and a
    # stalled site; each stopped being work when its rule was removed.
    _judged(judging, dealer_match="too_different",
            dealer_match_note="the closest of 4 is 52% alike by image")
    save(client, left=LEFT, right=THIRD)

    plain = client.get("/api/v1/compare").json()
    narrowed = client.get("/api/v1/compare?flag=too_similar").json()
    assert narrowed["flag_mix"] == plain["flag_mix"]
    assert narrowed["flagged_total"] == plain["flagged_total"] == 2
    assert plain["total"] == 2
    assert narrowed["total"] == 1


def test_the_counters_carry_the_sentence_the_filter_prints(client, judging):
    """The screen puts the rule's own words under the dropdown. They come off the
    server for the same reason the labels do -- one definition, not a fifth copy
    of the wording in the browser."""
    from app.core.verdict_model import FLAG_RULES

    _judged(judging, pair="same_photo", pair_reason="one picture twice")
    save(client)

    said = {one["key"]: one["reason"] for one in client.get("/api/v1/compare").json()["flag_mix"]}
    assert said == {rule["key"]: rule["reason"] for rule in FLAG_RULES}


def test_a_reason_asked_for_alongside_the_unflagged_rows_answers_nothing(client, judging):
    """`flagged=false` is the rows raising none; a reason is a row raising one.
    They AND, and the empty answer is the correct one rather than a contradiction
    resolved silently in favour of whichever was written last."""
    _judged(judging, pair="same_photo", pair_reason="one picture twice")
    save(client)
    assert client.get(
        "/api/v1/compare", params={"flagged": "false", "flag": "too_similar"}
    ).json()["total"] == 0


def test_the_progress_reading_survives_the_round_trip(client, judging):
    """`progress` is one of the reasons, so a value that changed shape between
    the write and the read would change a verdict.

    It tested `ppe` alongside it until PPE stopped being a field of this layer.
    """
    _judged(
        judging,
        progress="regressed",
        progress_note="the March photograph showed a poured slab; this shows starters",
    )
    saved = save(client)
    fetched = client.get(f"/api/v1/compare/{saved['comparison_id']}").json()
    for body in (saved, fetched):
        assert body["judgement"]["progress"] == "regressed"
        assert body["judgement"]["progress_note"].startswith("the March photograph")


# --- the head office queue, joined onto the pair --------------------------------
#
# A photograph turned away at intake and argued back in by the field executive is
# work until somebody rules on it, and the Verdict screen is where that ruling is
# made. The join is the interesting part: `image_reviews` is keyed on the
# PHOTOGRAPH and this table on the pair, and the column that would link them --
# `left_image_id` -- is blank on every row the watcher writes.


def _open_review(reason="challenge", image_id="img-left", intake_id="intake-1"):
    from app.core.review_record import get_review_store

    return get_review_store().open({
        "image_id": image_id,
        "reason": reason,
        "comparison_id": "",
        "intake_id": intake_id,
    })


def _object_to(intake_id="intake-1", who="ravi", why="the building is right there"):
    from app.core.intake_challenge import get_intake_challenge_store

    store = get_intake_challenge_store()
    store.put({"intake_id": intake_id, "challenged": True, "challenger": who, "reason": why})
    return store.release(intake_id)


def test_a_challenged_photograph_is_awaiting_approval_on_its_pair(client):
    """The objection, and the fact that somebody still has to rule, reach the row."""
    _object_to()
    _open_review()
    saved = save(client)

    listed = client.get("/api/v1/compare").json()["verdicts"][0]
    fetched = client.get(f"/api/v1/compare/{saved['comparison_id']}").json()
    for body in (listed, fetched):
        assert body["challenged"] is True
        assert body["needs_approval"] is True
        assert body["review_state"] == "awaiting"
        assert body["review_reason"] == ["challenge"]
        assert body["challenger"] == "ravi"
        assert body["challenge_reason"] == "the building is right there"
        # The key the ruling is made against. Without it the screen has a row it
        # cannot act on.
        assert body["review_image_id"] == "img-left"


def _review_on(comparison_id="", image_id="img-left", reason="fraud"):
    from app.core.review_record import get_review_store

    return get_review_store().open({
        "image_id": image_id,
        "reason": reason,
        "comparison_id": comparison_id,
        "intake_id": "",
    })


def test_a_photograph_waiting_on_head_office_is_one_row_not_one_per_pair(client):
    """Stage, 2026-10-26: one flagged upload compared with 16 photographs put 16
    rows on the worklist, every one awaiting a ruling. The review is on the
    photograph, so it sits on one pair: naming none, the most similar."""
    close = save(client, LEFT, RIGHT)
    far = save(client, LEFT, THIRD)
    _review_on()

    work = client.get("/api/v1/compare", params={"needs_person": True}).json()
    assert [row["comparison_id"] for row in work["verdicts"]] == [close["comparison_id"]]
    assert work["awaiting_total"] == 1
    assert client.get(f"/api/v1/compare/{close['comparison_id']}").json()["needs_approval"] is True
    assert client.get(f"/api/v1/compare/{far['comparison_id']}").json()["needs_approval"] is False


def test_a_review_that_names_its_pair_sits_on_that_pair(client):
    close = save(client, LEFT, RIGHT)
    far = save(client, LEFT, THIRD)
    _review_on(comparison_id=far["comparison_id"])

    work = client.get("/api/v1/compare", params={"needs_person": True}).json()
    assert [row["comparison_id"] for row in work["verdicts"]] == [far["comparison_id"]]
    assert client.get(f"/api/v1/compare/{close['comparison_id']}").json()["needs_approval"] is False


def test_the_needs_a_look_count_is_the_length_of_that_list(client):
    """The Summary printed `flagged_total` under "Needs a look" while the list of
    that name also holds photographs waiting on a ruling: 1 against a list of 2
    on stage, 2026-10-26."""
    save(client)  # raises no reason
    _review_on()  # and waits on head office

    body = client.get("/api/v1/compare").json()
    work = client.get("/api/v1/compare", params={"needs_person": True}).json()
    assert body["flagged_total"] == 0
    assert body["needs_person_total"] == work["total"] == 1


def test_a_pair_whose_photograph_never_reached_the_queue_says_so(client):
    """Null and false, not a missing key: "nobody ruled" is a real answer."""
    save(client)
    row = client.get("/api/v1/compare").json()["verdicts"][0]
    assert row["challenged"] is False
    assert row["needs_approval"] is False
    assert row["review_state"] is None
    assert row["review_image_id"] is None


def test_the_worklist_holds_a_challenged_row_that_raises_no_reason(client):
    """The point of the whole change.

    A photograph argued past the door whose pair came back clean raises no flag at
    all, so `flagged` cannot see it -- and before this it sat in the archive with
    "Nothing flagged" on it and nobody ever ruled. `needs_person` is the filter
    the screen opens on.
    """
    _open_review()
    saved = save(client)
    assert saved["flags"] == []

    default = client.get("/api/v1/compare", params={"needs_person": True}).json()
    assert [row["comparison_id"] for row in default["verdicts"]] == [saved["comparison_id"]]
    assert default["awaiting_total"] == 1
    # And it is NOT counted as a flagged row: the two counters answer different
    # questions and adding one into the other would overstate the flags.
    assert default["flagged_total"] == 0
    assert client.get("/api/v1/compare", params={"flagged": True}).json()["total"] == 0
    assert client.get("/api/v1/compare", params={"awaiting": True}).json()["total"] == 1
    assert client.get("/api/v1/compare", params={"awaiting": False}).json()["total"] == 0


def test_a_ruling_takes_the_row_off_the_worklist(client):
    """Approved or upheld, it stops being work. The objection itself stays."""
    from app.core.review_record import get_review_store

    _object_to()
    _open_review()
    saved = save(client)
    get_review_store().decide(
        "img-left", approved=True, reviewer="head office", note="the site is visible"
    )

    row = client.get(f"/api/v1/compare/{saved['comparison_id']}").json()
    assert row["review_state"] == "approved"
    assert row["needs_approval"] is False
    assert row["review_decided_by"] == "head office"
    assert row["review_note"] == "the site is visible"
    # The objection outlives the ruling -- it is why the photograph is here.
    assert row["challenged"] is True
    assert client.get("/api/v1/compare", params={"needs_person": True}).json()["total"] == 0
    assert client.get("/api/v1/compare", params={"awaiting": True}).json()["total"] == 0


def test_a_flagged_photograph_head_office_ruled_on_moves_to_decided(client, judging):
    """Stage, 2026-10-29: a ruled photograph whose pair raised a reason stayed on
    "Needs a look" for raising it. Ruled is not work: it moves to Decided, one row
    per photograph, every pair of it off the worklist."""
    from app.core.review_record import get_review_store

    _judged(judging, pair="same_photo", pair_reason="one picture twice")
    close = save(client, LEFT, RIGHT)
    save(client, LEFT, THIRD)
    _review_on()
    assert client.get("/api/v1/compare", params={"decided": True}).json()["total"] == 0

    get_review_store().decide("img-left", approved=False, reviewer="head office",
                              note="one picture filed twice")

    work = client.get("/api/v1/compare", params={"needs_person": True}).json()
    assert work["total"] == 0
    assert work["needs_person_total"] == 0
    decided = client.get("/api/v1/compare", params={"decided": True}).json()
    assert [row["comparison_id"] for row in decided["verdicts"]] == [close["comparison_id"]]
    assert decided["decided_total"] == 1
    assert decided["decided"] is True
    # The reason filter narrows the decided list as it does the worklist.
    assert client.get("/api/v1/compare",
                      params={"decided": True, "flag": "too_similar"}).json()["total"] == 1


def test_the_join_finds_the_photograph_by_link_when_the_id_column_is_blank(wired, client):
    """The case that would otherwise be invisible.

    Every row the auto watcher writes carries a blank `left_image_id` -- 180 of
    570 on the live corpus when this was written. The fallback goes through
    `image_urls`, which is keyed by the same hash this table already stores beside
    the link, so a blanked column is not a lost review.
    """
    from app.core.comparison_record import TABLE
    from app.core.url_record import UrlRecordStore

    # The link's own row, for the SQL arm of the join: the list filters read
    # `image_urls` in the database, which the faked lookup above does not reach.
    UrlRecordStore(wired).put({"source_url": LEFT, "image_id": "img-left", "status": "success"})
    _open_review(reason="fraud")
    saved = save(client)
    wired.execute(f"UPDATE {TABLE} SET left_image_id = '' WHERE comparison_id = %s",
                  (saved["comparison_id"],))

    row = client.get(f"/api/v1/compare/{saved['comparison_id']}").json()
    assert row["needs_approval"] is True
    assert row["review_reason"] == ["fraud"]
    assert row["review_image_id"] == "img-left"
    assert client.get("/api/v1/compare", params={"awaiting": True}).json()["total"] == 1


def test_scoped_review_is_exposed_with_its_exact_decision_subject(client, monkeypatch):
    from app.core.review_record import get_review_store
    saved = save(client)
    store = get_review_store()
    from app.api.v1.endpoints import review as endpoint
    monkeypatch.setattr(endpoint, "get_review_store", lambda: store)
    monkeypatch.setattr(endpoint, "_move_pipeline", lambda *args: None)
    monkeypatch.setattr(endpoint, "_dossier", lambda rows: {
        "verdicts": {}, "logged": {}, "intakes": {}, "objections": {},
        "pipeline": {}, "names": {}, "photos": set(), "tampers": {},
    })
    store.open({"image_id": "img-left", "subject": "dh:101", "reason": "fraud",
                "comparison_id": saved["comparison_id"], "source_url": LEFT,
                "dealer_id": "D1", "visit_date": "2026-08-01"})
    store.open({"image_id": "img-left", "subject": "dh:202", "reason": "fraud",
                "source_url": "https://example.invalid/another-visit.png"})
    body = client.get(f"/api/v1/compare/{saved['comparison_id']}").json()
    assert body["review_image_id"] == "img-left"
    assert body["review_subject"] == "dh:101"
    assert body["review_state"] == "awaiting"
    response = client.post("/api/v1/review/img-left", json={
        "subject": body["review_subject"], "approved": True, "note": "this visit verified"})
    assert response.status_code == 200, response.text
    assert store.get("img-left", "dh:101")["decision"] is True
    assert store.get("img-left", "dh:202")["decision"] is None


def test_comparison_never_selects_an_arbitrary_review_when_filing_is_ambiguous(client, monkeypatch):
    from app.core.review_record import get_review_store
    saved = save(client)
    store = get_review_store()
    from app.api.v1.endpoints import review as endpoint
    monkeypatch.setattr(endpoint, "get_review_store", lambda: store)
    monkeypatch.setattr(endpoint, "_move_pipeline", lambda *args: None)
    monkeypatch.setattr(endpoint, "_dossier", lambda rows: {
        "verdicts": {}, "logged": {}, "intakes": {}, "objections": {},
        "pipeline": {}, "names": {}, "photos": set(), "tampers": {},
    })
    for subject in ("dh:101", "dh:202"):
        store.open({"image_id": "img-left", "subject": subject, "reason": "fraud",
                    "comparison_id": saved["comparison_id"], "source_url": LEFT})
    body = client.get(f"/api/v1/compare/{saved['comparison_id']}").json()
    assert body["review_image_id"] is None
    assert body["needs_approval"] is False
    for subject in ("dh:101", "dh:202"):
        response = client.get("/api/v1/review/img-left", params={"subject": subject})
        assert response.status_code == 200 and response.json()["subject"] == subject


def test_scoped_review_of_another_visit_does_not_put_this_pair_in_awaiting_list(client):
    from app.core.review_record import get_review_store
    save(client)
    get_review_store().open({"image_id": "img-left", "subject": "dh:202", "reason": "fraud",
                            "source_url": "https://example.invalid/another-visit.png"})
    body = client.get("/api/v1/compare", params={"awaiting": "true"}).json()
    assert body["total"] == 0 and body["verdicts"] == []


def test_pipeline_links_filter_detection_by_the_uploaded_photo_and_count(client, record_tables):
    from app.core.pipeline_record import PipelineStore
    from app.core.url_record import UrlRecordStore

    first = save(client, LEFT, RIGHT)
    save(client, THIRD, RIGHT)
    pipeline = PipelineStore(record_tables)
    pipeline.clear()
    pipeline.mark("img-left", "closed", source_url="https://example.invalid/another-link.png")
    pipeline.mark("img-third", "cleared", source_url=THIRD)
    pipeline.mark("img-right", "closed", source_url=RIGHT)
    # Watcher pairs can lack an id, and the pipeline can hold a newer link.
    record_tables.execute("UPDATE image_comparisons SET left_image_id = '' WHERE comparison_id = %s",
                          (first["comparison_id"],))
    UrlRecordStore(record_tables).put({"source_url": LEFT, "image_id": "img-left"})

    response = client.get("/api/v1/compare?pipeline_state=closed&limit=1")
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 1
    assert [row["comparison_id"] for row in response.json()["verdicts"]] == [first["comparison_id"]]
    page = client.get("/api/v1/compare?pipeline_state=closed&offset=1").json()
    assert page["total"] == 1 and page["verdicts"] == []

    pipeline.mark("img-left", "cleared")
    body = client.get("/api/v1/compare?pipeline_state=closed&limit=1").json()
    assert body["total"] == 0 and body["verdicts"] == []
    assert client.get("/api/v1/compare?pipeline_state=cleared").json()["total"] == 2
    assert client.get("/api/v1/compare?pipeline_state=unknown").status_code == 422


def test_a_pipeline_state_list_shows_each_photo_once_on_the_pair_its_verdict_names(client, record_tables):
    """In review was one row per PAIR: a flagged upload with twelve candidates
    was twelve rows, each wearing the photo's "Edited copy on another account",
    so a same-IHB pair read as the cross-IHB finding (stage, 2026-11-19). One row
    per photo, on the pair `submission_verdicts` names; naming none, the most
    similar pair."""
    from app.core.pipeline_record import PipelineStore
    from app.core.submission_verdict import SubmissionVerdictStore

    likeliest = save(client, LEFT, RIGHT)
    named = save(client, LEFT, THIRD)
    for row, similarity in ((likeliest, 0.97), (named, 0.93)):
        record_tables.execute("UPDATE image_comparisons SET similarity = %s WHERE comparison_id = %s",
                              (similarity, row["comparison_id"]))
    pipeline = PipelineStore(record_tables)
    pipeline.clear()
    pipeline.mark("img-left", "in_review", source_url=LEFT)
    verdicts = SubmissionVerdictStore(record_tables)
    verdicts.put({"image_id": "img-left", "subject": "dh:1", "state": "in_review", "fraud": "fraud",
                  "verdict": "same_photo", "source_url": LEFT, "comparison_id": named["comparison_id"]})

    body = client.get("/api/v1/compare?pipeline_state=in_review").json()
    assert body["total"] == 1
    assert [row["comparison_id"] for row in body["verdicts"]] == [named["comparison_id"]]

    record_tables.execute("DELETE FROM submission_verdicts WHERE image_id = %s", ("img-left",))
    body = client.get("/api/v1/compare?pipeline_state=in_review").json()
    assert body["total"] == 1
    assert [row["comparison_id"] for row in body["verdicts"]] == [likeliest["comparison_id"]]


def test_employees_counts_how_many_times_each_employee_is_on_the_list(client, record_tables):
    """The Verdict screen's Employees view: one row per employee behind the rows
    the list's own filters select, most first, with how many rows, photographs
    and IHBs, and the dates."""
    first = save(client, LEFT, RIGHT)
    second = save(client, LEFT, THIRD)
    other = save(client, THIRD, RIGHT)
    for row, user, dealer, visit in ((first, "4447", "233188159", "2026-10-01"),
                                     (second, "4447", "233188159", "2026-10-01"),
                                     (other, "2950", "233190249", "2026-10-06")):
        record_tables.execute(
            "UPDATE image_comparisons SET left_post_user = %s, left_dealer_id = %s, left_visit_date = %s "
            "WHERE comparison_id = %s", (user, dealer, visit, row["comparison_id"]))

    body = client.get("/api/v1/compare/employees").json()
    assert body["total_employees"] == 2 and body["total_rows"] == 3
    top, rest = body["employees"]
    assert (top["emp_id"], top["rows"], top["photos"], top["ihbs"]) == ("4447", 2, 1, 1)
    assert (top["first_visit"], top["last_visit"]) == ("2026-10-01", "2026-10-01")
    assert (rest["emp_id"], rest["rows"]) == ("2950", 1)


def _judged_by_rules(record_db, image_id, *rules):
    """A verdict log row for one photograph, with the rules that fired on it."""
    import json

    from app.core.verdict_record import TABLE as VERDICTS, VerdictRecordStore

    VerdictRecordStore(record_db).db  # noqa: B018 -- the table, in the test schema
    record_db.execute(
        f"INSERT INTO {VERDICTS} (verdict_id, image_id, judged_at, rules) VALUES (%s, %s, now(), %s)",
        (f"v-{image_id}", image_id,
         json.dumps([{"id": rule, "name": rule.replace("_", " ").capitalize(), "outcome": outcome,
                      "reason": f"Reason for {rule}."}
                     for rule, outcome in rules])),
    )


def test_the_list_filters_by_the_fraud_type_that_fired(client, record_db):
    """Each verdict rule is a fraud type: an edited copy on the same account and on
    another are two filters, not one "Same photograph"."""
    from app.core.verdict_record import TABLE as VERDICTS, VerdictRecordStore

    VerdictRecordStore(record_db).db  # noqa: B018
    record_db.execute(f"DELETE FROM {VERDICTS}")  # the test schema's log, not emptied between tests
    own = save(client, LEFT, RIGHT)
    other = save(client, THIRD, RIGHT)
    _judged_by_rules(record_db, "img-left", ("edited_copy_own_photo", "suspected"))
    _judged_by_rules(record_db, "img-third", ("edited_copy_other_account", "fraud"),
                     ("shared_between_accounts", "suspected"))

    mine = client.get("/api/v1/compare", params={"rule": "edited_copy_own_photo"}).json()
    theirs = client.get("/api/v1/compare", params={"rule": "edited_copy_other_account"}).json()

    assert [row["comparison_id"] for row in mine["verdicts"]] == [own["comparison_id"]]
    assert mine["total"] == 1 and mine["rule"] == "edited_copy_own_photo"
    assert [row["comparison_id"] for row in theirs["verdicts"]] == [other["comparison_id"]]
    mix = {one["id"]: one for one in mine["rule_mix"]}
    assert mix["edited_copy_own_photo"]["photos"] == 1
    assert mix["edited_copy_other_account"]["outcome"] == "fraud"
    assert set(mix) == {"edited_copy_own_photo", "edited_copy_other_account", "shared_between_accounts"}
    # Each row says why, in the rule's own words: the popup's evidence for a
    # row the older flag list has no word for.
    fired = mine["verdicts"][0]["rules"][0]
    assert (fired["id"], fired["reason"]) == ("edited_copy_own_photo", "Reason for edited_copy_own_photo.")


def test_a_fraud_type_that_is_not_a_rule_id_is_refused(client):
    assert client.get("/api/v1/compare", params={"rule": "x; DROP"}).status_code == 422



def test_the_fe_filter_narrows_the_list_its_tallies_and_the_employees(client, record_tables):
    """Detection's search box picks a field executive: the uploader of the pair."""
    first = save(client, LEFT, RIGHT)
    save(client, THIRD, RIGHT)
    record_tables.execute("UPDATE image_comparisons SET left_post_user = 'E1' WHERE comparison_id = %s",
                          (first["comparison_id"],))

    body = client.get("/api/v1/compare?post_user=E1").json()
    assert body["total"] == 1
    assert [row["comparison_id"] for row in body["verdicts"]] == [first["comparison_id"]]
    assert body["checked_total"] == 1
    assert client.get("/api/v1/compare?post_user=nobody").json()["total"] == 0
    employees = client.get("/api/v1/compare/employees?post_user=E1").json()
    assert [row["emp_id"] for row in employees["employees"]] == ["E1"]


def test_one_saved_verdict_carries_what_its_list_row_carries(client, monkeypatch):
    """History opens a flagged visit in the Verdict screen's window, from this one
    row: so it carries the IHB's name and place, the site, and the rules that fired,
    exactly as the list row does -- not a barer copy that draws a different window."""
    import app.api.v1.endpoints.compare as module

    saved = save(client)
    cid = saved["comparison_id"]

    class _Project:
        project_id, basis, trustworthy = 9, "nearest", True

    monkeypatch.setattr(module, "names_for", lambda rows: {r.get("dealer_id") or "": "Gupta Builders" for r in rows})
    monkeypatch.setattr(module, "places_for", lambda rows: {r.get("dealer_id") or "": "Siliguri" for r in rows})
    monkeypatch.setattr(module, "_projects_for", lambda rows: {r.get("left_url") or "": _Project() for r in rows})
    monkeypatch.setattr(module, "_fired_rules", lambda rows, store=None: {
        r["comparison_id"]: [{"id": "r1", "name": "Shared between accounts", "outcome": "fraud"}] for r in rows})

    fetched = client.get(f"/api/v1/compare/{cid}").json()
    assert fetched["dealer_name"] == "Gupta Builders"
    assert fetched["dealer_place"] == "Siliguri"
    assert fetched["project_id"] == 9 and fetched["project_trustworthy"] is True
    assert [one["name"] for one in fetched["rules"]] == ["Shared between accounts"]
