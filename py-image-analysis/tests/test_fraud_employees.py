"""The fraud employee report: head office's upheld rulings, per field employee.

A ruling counts only when head office upheld it (`decision` 0) and a person made
it. Grounds containing `fraud` are confirmed frauds; `challenge` alone is a
refusal that stood -- how often somebody had to re-upload, not fraud.
"""
import pytest

from app.core.fraud_employees import build_report


def ruling(dh_id, reason="fraud", decision=False, reviewer="soumya", decided_at="2026-10-28 10:00:00",
           source_url="https://ssilcrmimage.s3.invalid/image/SELFI_1.png", **extra):
    return {"dh_id": dh_id, "reason": reason, "decision": decision, "reviewer": reviewer,
            "decided_at": decided_at, "source_url": source_url, "dealer_id": "233", "visit_date": "2026-10-01",
            "note": "same photo twice", "comparison_id": "", "intake_id": "", **extra}


def test_upheld_frauds_and_refusals_are_counted_per_employee():
    report = build_report(
        [ruling(1), ruling(2, decided_at="2026-10-29 09:00:00"), ruling(3, reason="challenge"),
         ruling(4, reason="challenge; fraud")],
        filers={1: {"post_user": "4666"}, 2: {"post_user": "4666"}, 3: {"post_user": "4666"},
                4: {"post_user": "5555"}},
    )
    first, second = report["employees"]
    assert (first["emp_id"], first["frauds"], first["refusals_upheld"]) == ("4666", 2, 1)
    assert first["last_ruling_at"] == "2026-10-29 09:00:00"
    assert [item["kind"] for item in first["items"]] == ["fraud", "fraud", "refusal"]
    assert first["items"][0]["dh_id"] == 2  # newest first
    # Both grounds count once, as a fraud.
    assert (second["emp_id"], second["frauds"], second["refusals_upheld"]) == ("5555", 1, 0)


def test_only_head_offices_upheld_rulings_count():
    report = build_report(
        [
            ruling(1, decision=True),                       # let through
            ruling(2, decision=None),                       # not ruled yet
            ruling(3, reviewer=""),                         # an objection withdrawn, nobody ruled
            ruling(4, reviewer="Smoke-Test"),               # a test ruling
            ruling(5, source_url="https://api.invalid/api/v1/decoy/crm/9/photo"),  # a decoy
            ruling(6),
        ],
        filers={n: {"post_user": "4666"} for n in range(1, 7)},
    )
    assert [(e["emp_id"], e["frauds"]) for e in report["employees"]] == [("4666", 1)]
    assert report["employees"][0]["items"][0]["dh_id"] == 6


def test_the_filer_falls_back_to_the_pair_then_the_intake_check():
    report = build_report(
        [ruling(1, comparison_id="c1"), ruling(2, reason="challenge", intake_id="i2"), ruling(3)],
        filers={},
        pairs={"c1": {"left_post_user": "4666", "right_url": "https://x/m.png", "right_dealer_id": "999",
                      "flags": [{"label": "Same photograph", "detail": "Filed on two IHBs"}]}},
        intakes={"i2": {"post_user": "5555", "reasons": ["The building is not in the frame"]}},
    )
    by_id = {e["emp_id"]: e for e in report["employees"]}
    fraud = by_id["4666"]["items"][0]
    assert (fraud["finding"], fraud["detail"]) == ("Same photograph", "Filed on two IHBs")
    assert (fraud["matched_url"], fraud["matched_ihb_id"]) == ("https://x/m.png", "999")
    assert by_id["5555"]["items"][0]["why_refused"] == "The building is not in the frame"
    # The keys the per-employee report reads its pair and intake check back by.
    assert fraud["comparison_id"] == "c1"
    assert by_id["5555"]["items"][0]["intake_id"] == "i2"
    # A ruling nobody can be tied to is counted, not dropped silently.
    assert report["untied"] == 1


def test_employees_are_ordered_by_frauds_then_refusals():
    report = build_report(
        [ruling(1, reason="challenge"), ruling(2, reason="challenge"), ruling(3)],
        filers={1: {"post_user": "A"}, 2: {"post_user": "A"}, 3: {"post_user": "B"}},
    )
    assert [e["emp_id"] for e in report["employees"]] == ["B", "A"]


@pytest.mark.parametrize("excluded", [("tester",), ()])
def test_the_excluded_reviewers_are_a_setting(excluded):
    report = build_report([ruling(1, reviewer="tester")], filers={1: {"post_user": "A"}}, excluded=excluded)
    assert len(report["employees"]) == (0 if excluded else 1)


# --- the route ---------------------------------------------------------------------


class _Visits:
    def filers_of(self, dh_ids):
        return {int(one): {"post_user": "4666", "dealer_id": "233"} for one in dh_ids}

    def visit_reviews(self, dh_ids):
        return {int(one): {"visit_date": "2026-10-01", "entry_timestamp": None, "selfie_status": 2,
                           "approve_by": "77", "action_date": "2026-10-03", "action_remarks": "Not a site photo",
                           "remarks": None} for one in dh_ids}

    def employee_profile(self, emp_id):
        return {"emp_id": str(emp_id), "name": "Ruhul Amin Sheikh", "code": "RAS-4666", "active": True,
                "state_id": 5, "state": "Bihar", "manager_id": "9", "joined": "2021-06-01"}

    def dealer_places(self, dealer_ids):
        return {str(one): {"area": "Kalyani", "pin_no": "741235"} for one in dealer_ids}

    def dealer_steel(self, dealer_ids):
        return {str(one): {"projects": 1, "required_kg": 40000.0} for one in dealer_ids}


class _Directory:
    def user_names(self, emp_ids):
        return {str(one): "Ruhul Amin Sheikh" for one in emp_ids}

    def dealer_names(self, dealer_ids):
        return {str(one): "Raju Hussain" for one in dealer_ids}


@pytest.fixture
def wired(client, record_tables, monkeypatch):
    import app.api.v1.endpoints.history as module
    from app.core.comparison_record import ComparisonRecordStore
    from app.core.intake_challenge import IntakeChallengeStore
    from app.core.intake_record import IntakeRecordStore
    from app.core.print_record import PrintRecordStore
    from app.core.review_record import ReviewStore
    from app.core.scene_record import SceneRecordStore
    from app.core.url_record import UrlRecordStore

    record_tables.execute("DELETE FROM image_reviews")  # not in the fixture's clean-up list; a decided row is not reopened
    reviews = ReviewStore(record_tables)
    monkeypatch.setattr(module, "get_url_record_store", lambda: UrlRecordStore(record_tables))
    monkeypatch.setattr(module, "get_print_record_store", lambda: PrintRecordStore(record_tables))
    monkeypatch.setattr(module, "get_scene_record_store", lambda: SceneRecordStore(record_tables))
    monkeypatch.setattr(module, "get_intake_challenge_store", lambda: IntakeChallengeStore(record_tables))
    monkeypatch.setattr(module, "get_record_db", lambda: record_tables)
    monkeypatch.setattr(module, "get_review_store", lambda: reviews)
    monkeypatch.setattr(module, "get_comparison_record_store", lambda: ComparisonRecordStore(record_tables))
    monkeypatch.setattr(module, "get_intake_record_store", lambda: IntakeRecordStore(record_tables))
    monkeypatch.setattr(module, "get_visit_db", lambda: _Visits())
    monkeypatch.setattr(module, "get_crm_directory", lambda: _Directory())
    return client, reviews


def _upheld(reviews, dh_id, reason="fraud", reviewer="soumya", comparison_id=""):
    subject = f"dh:{dh_id}"
    reviews.open({"image_id": f"img-{dh_id}", "subject": subject, "dh_id": dh_id, "reason": reason,
                  "comparison_id": comparison_id,
                  "source_url": f"https://ssilcrmimage.s3.invalid/image/SELFI_{dh_id}.png",
                  "dealer_id": "233", "visit_date": "2026-10-01"})
    reviews.decide(f"img-{dh_id}", approved=False, subject=subject, reviewer=reviewer, note="same photo twice")


def test_the_route_lists_each_employee_with_their_rulings(wired):
    client, reviews = wired
    _upheld(reviews, 1)
    _upheld(reviews, 2, reason="challenge")
    _upheld(reviews, 3, reviewer="smoke-test")

    body = client.get("/api/v1/history/fraud-employees").json()

    (person,) = body["employees"]
    assert (person["emp_id"], person["name"], person["frauds"], person["refusals_upheld"]) == (
        "4666", "Ruhul Amin Sheikh", 1, 1)
    assert {item["kind"] for item in person["items"]} == {"fraud", "refusal"}
    assert person["items"][0]["ihb_name"] == "Raju Hussain"
    assert body["untied"] == 0
    assert body["excluded_reviewers"] == ["smoke-test"]


# --- the reads the per-employee report adds ------------------------------------------


def test_get_many_reads_stored_comparisons_by_id_in_one_query(record_tables):
    from app.core.comparison_record import ComparisonRecordStore

    record_tables.execute("DELETE FROM image_comparisons")  # not in the fixture's clean-up list
    keys = ["a" * 64, "b" * 64]
    for key in keys:
        record_tables.execute(
            "INSERT INTO image_comparisons (comparison_id, left_url, right_url, similarity) "
            "VALUES (%s, %s, %s, %s)", (key, f"https://x/{key[0]}.png", "https://x/m.png", 0.9))
    store = ComparisonRecordStore(record_tables)

    found = store.get_many([keys[0], keys[1], "c" * 64, "", None])

    assert set(found) == set(keys)
    assert found[keys[0]]["left_url"] == "https://x/a.png"
    assert store.get_many([]) == {}


def test_activity_counts_photographs_not_rows_and_the_visits_we_index(record_tables):
    from app.core.history import activity_for

    record_tables.execute("DELETE FROM image_comparisons")  # neither table is in the fixture's clean-up list
    record_tables.execute("DELETE FROM visit_points")
    for n, (url, fraud) in enumerate([("u1", "fraud"), ("u1", "fraud"), ("u2", "no_fraud")]):
        record_tables.execute(
            "INSERT INTO image_comparisons (comparison_id, left_url, right_url, left_post_user, fraud) "
            "VALUES (%s, %s, %s, %s, %s)", (f"{n}" * 64, url, "m", "3453", fraud))
    record_tables.execute(
        "INSERT INTO visit_points (dh_id, latitude, longitude, post_user) VALUES (1, 0, 0, '3453')")

    assert activity_for(record_tables, "3453") == {"photos_checked": 2, "photos_flagged": 1, "visits_filed": 1}
    assert activity_for(record_tables, "9999") == {"photos_checked": 0, "photos_flagged": 0, "visits_filed": 0}


# --- the per-employee route ---------------------------------------------------------

PAIR = "k" * 64


PLAIN_REASON = "It lines up with a photo of the same view filed on another account."


def _store_pair(db):
    """The row as the store writes it: a list-kind cell is its items joined by `LIST_SEPARATOR`."""
    from app.core.comparison_record import LIST_SEPARATOR

    db.execute("DELETE FROM image_comparisons")
    db.execute(
        "INSERT INTO image_comparisons (comparison_id, left_url, right_url, left_image_id, right_image_id, "
        "similarity, days_apart, distance_m, left_dealer_id, right_dealer_id, left_post_user, right_post_user, "
        "right_visit_date, fraud, fraud_reasons, fraud_kind, scene_differences) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (PAIR, "https://x/a.png", "https://x/b.png", "L1", "R1", 0.97, 12, 14000, "233", "999", "4666",
         "4666", "2026-04-03", "fraud", PLAIN_REASON, "reused_photograph",
         LIST_SEPARATOR.join(["people_activity", "lighting_condition"])))


def test_the_detail_route_returns_a_case_with_its_pair_and_crm_review(wired, record_tables):
    client, reviews = wired
    _store_pair(record_tables)
    _upheld(reviews, 1, comparison_id=PAIR)

    body = client.get("/api/v1/history/fraud-employees/4666").json()

    case = body["frauds"][0]
    assert case["headline"] == "A photo of the same place was filed for two different IHBs"
    assert (case["similarity_pct"], case["days_apart"], case["same_ihb"]) == (97, 12, False)
    assert case["matched"]["employee_name"] == "Ruhul Amin Sheikh"
    # `fraud_reasons` and `scene_differences` come back from the store as lists, not strings.
    assert case["reason"] == PLAIN_REASON
    assert case["differs"] == "People activity, lighting condition"
    assert case["fraud_kind"] == "reused_photograph"
    assert case["crm_review"]["words"] == "Rejected in the CRM"
    assert case["crm_review"]["by"] == "Ruhul Amin Sheikh"
    assert case["filed"]["area"] == "Kalyani" and case["steel"] == {"projects": 1, "required_kg": 40000.0}
    assert body["name"] == "Ruhul Amin Sheikh" and body["summary"]["frauds"] == 1
    assert body["employee"]["state"] == "Bihar" and body["employee"]["manager"] == "Ruhul Amin Sheikh"
    assert body["coverage"]["strength"] == {"have": 1, "of": 1}
    assert body["sources"] == {"crm": "ok"}


def test_the_detail_route_survives_a_crm_failure(wired, record_tables, monkeypatch):
    import app.api.v1.endpoints.history as module

    class Down(_Visits):
        def visit_reviews(self, dh_ids):
            raise RuntimeError("the CRM is down")

    client, reviews = wired
    _store_pair(record_tables)
    _upheld(reviews, 1, comparison_id=PAIR)
    monkeypatch.setattr(module, "get_visit_db", lambda: Down())

    response = client.get("/api/v1/history/fraud-employees/4666")

    assert response.status_code == 200
    body = response.json()
    assert body["sources"] == {"crm": "unavailable"}
    assert body["frauds"][0]["similarity_pct"] == 97          # what Postgres holds is still there
    assert body["frauds"][0]["crm_review"] is None and body["employee"] is None


@pytest.mark.parametrize("failing", ["employee_profile", "dealer_places", "dealer_steel"])
def test_one_failed_optional_crm_read_keeps_the_visit_reviews(wired, record_tables, monkeypatch, failing):
    # The visit reviews are the core CRM read. The profile, the places and the steel are each
    # their own query (a hard-coded state table, the project tables): one missing grant must
    # not throw away what was already read.
    import app.api.v1.endpoints.history as module

    def broken(self, *args):
        raise RuntimeError(f"{failing} is not readable")

    client, reviews = wired
    _store_pair(record_tables)
    _upheld(reviews, 1, comparison_id=PAIR)
    monkeypatch.setattr(_Visits, failing, broken)
    monkeypatch.setattr(module, "get_visit_db", lambda: _Visits())

    response = client.get("/api/v1/history/fraud-employees/4666")

    assert response.status_code == 200
    body = response.json()
    case = body["frauds"][0]
    assert body["sources"] == {"crm": "ok"}
    assert case["crm_review"]["words"] == "Rejected in the CRM"
    assert (body["employee"] is None) == (failing == "employee_profile")
    assert (case["filed"]["area"] is None) == (failing == "dealer_places")
    assert (case["steel"] is None) == (failing == "dealer_steel")


def test_an_employee_with_no_upheld_ruling_is_a_404(wired):
    client, _ = wired
    assert client.get("/api/v1/history/fraud-employees/9999").status_code == 404
