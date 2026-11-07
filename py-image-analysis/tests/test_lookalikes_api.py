"""The CRMIT Fraud panel's routes: names and findings onto each side of a pair."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.endpoints import history, lookalikes as endpoint
from app.core import lookalikes
from app.core.record_db import RecordDatabaseError


def side(image_id, dealer, user, url):
    return {"image_id": image_id, "dh_id": 1, "dealer_id": dealer, "post_user": user,
            "visit_date": "2026-10-01", "url": url}


PAIR = {"similarity": 0.96, "a": side("img-a", "233", "4666", "https://x/a.png"),
        "b": side("img-b", "234", "4666", "https://x/b.png"),
        "same_ihb": False, "same_employee": True, "found_at": None}


class Directory:
    def dealer_names(self, ids):
        return {"233": "ADEEB ANJUM", "234": "TAUSIK"}

    def user_names(self, ids):
        return {"4666": "Ruhul Amin Sheikh"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(endpoint, "_db", lambda: object())
    monkeypatch.setattr(lookalikes, "last_run", lambda db: {"pairs": 1, "photos": 2})
    monkeypatch.setattr("app.core.crm_directory.get_crm_directory", lambda: Directory())
    monkeypatch.setattr(history, "_ours", lambda urls: {
        "https://x/a.png": {"state": "cleared", "fraud": "no_evidence", "comparison_id": "c1"},
    })
    app = FastAPI()
    app.include_router(endpoint.router, prefix="/lookalikes")
    return TestClient(app)


def test_each_picture_is_named_says_what_was_found_and_names_its_duplicates(client, monkeypatch):
    seen = {}

    def pictures(db, **kwargs):
        seen.update(kwargs)
        return {"pictures": [{"image": dict(PAIR["a"]), "count": 1, "closest": 0.96, "ihbs": 2,
                              "employees": 1, "duplicates": [{**PAIR["b"], "similarity": 0.96}]}],
                "total": 1, "counts": {"pictures": 1, "photos": 2, "different_ihbs": 1}}

    monkeypatch.setattr(lookalikes, "list_pictures", pictures)
    body = client.get("/lookalikes", params={"ihbs": "different", "employees": "same", "min_similarity": 0.98}).json()

    assert (seen["ihbs"], seen["employees"], seen["min_similarity"]) == ("different", "same", 0.98)
    row = body["pictures"][0]
    assert (row["image"]["dealer_name"], row["image"]["user_name"]) == ("ADEEB ANJUM", "Ruhul Amin Sheikh")
    assert row["image"]["findings"]["stage"] == "examined"
    assert row["image"]["findings"]["fraud"] == "no_evidence"
    assert row["duplicates"][0]["dealer_name"] == "TAUSIK"
    assert body["run"] == {"pairs": 1, "photos": 2, "min_similarity": None, "neighbours": None,
                           "started_at": None, "finished_at": None}


def test_a_picture_nothing_is_on_file_about_says_so(client, monkeypatch):
    monkeypatch.setattr(lookalikes, "list_pictures", lambda db, **kwargs: {
        "pictures": [{"image": dict(PAIR["b"]), "count": 1, "closest": 0.96, "ihbs": 1,
                      "employees": 1, "duplicates": []}],
        "total": 1, "counts": {"pictures": 1, "photos": 2, "different_ihbs": 0}})

    row = client.get("/lookalikes").json()["pictures"][0]

    # Never read as a pass.
    assert row["image"]["findings"]["stage"] == "not_examined"


def test_a_photograph_lists_its_filings_and_its_lookalikes(client, monkeypatch):
    monkeypatch.setattr(lookalikes, "links_of", lambda db, image_id: ["https://x/a.png"])
    monkeypatch.setattr(lookalikes, "filings_of", lambda db, image_id: [
        {"dh_id": 1, "dealer_id": "233", "post_user": "4666", "visit_date": "2026-10-01",
         "url": "https://x/a.png"}])
    monkeypatch.setattr(lookalikes, "lookalikes_of", lambda db, image_id, min_similarity: [
        {**PAIR["b"], "similarity": 0.96, "same_ihb": False, "same_employee": True,
         "this": PAIR["a"]}])

    body = client.get("/lookalikes/img-a").json()

    assert body["image"]["url"] == "https://x/a.png"
    assert body["image"]["findings"]["stage"] == "examined"
    assert body["filings"][0]["dealer_name"] == "ADEEB ANJUM"
    assert [one["image_id"] for one in body["lookalikes"]] == ["img-b"]
    assert "this" not in body["lookalikes"][0]
    assert body["lookalikes"][0]["dealer_name"] == "TAUSIK"


def test_a_photograph_nobody_has_is_a_404(client, monkeypatch):
    monkeypatch.setattr(lookalikes, "links_of", lambda db, image_id: [])
    monkeypatch.setattr(lookalikes, "filings_of", lambda db, image_id: [])
    monkeypatch.setattr(lookalikes, "lookalikes_of", lambda db, image_id, min_similarity: [])

    assert client.get("/lookalikes/img-nobody").status_code == 404


def test_a_filter_it_does_not_know_is_a_400(client):
    assert client.get("/lookalikes", params={"ihbs": "nonsense"}).status_code == 400
    assert client.get("/lookalikes", params={"employees": "both"}).status_code == 400


def test_a_database_that_cannot_answer_is_a_503(client, monkeypatch):
    def down(db, **kwargs):
        raise RecordDatabaseError("gone")

    monkeypatch.setattr(lookalikes, "list_pictures", down)
    assert client.get("/lookalikes").status_code == 503
