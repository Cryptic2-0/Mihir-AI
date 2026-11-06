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


def test_each_side_of_a_pair_is_named_and_says_what_was_found(client, monkeypatch):
    seen = {}

    def pairs(db, **kwargs):
        seen.update(kwargs)
        return {"pairs": [{**PAIR, "a": dict(PAIR["a"]), "b": dict(PAIR["b"])}], "total": 1,
                "counts": {"pairs": 1, "photos": 2, "different_ihb": 1, "same_ihb": 0}}

    monkeypatch.setattr(lookalikes, "list_pairs", pairs)
    body = client.get("/lookalikes", params={"scope": "different_ihb", "min_similarity": 0.95}).json()

    assert seen["scope"] == "different_ihb" and seen["min_similarity"] == 0.95
    a, b = body["pairs"][0]["a"], body["pairs"][0]["b"]
    assert (a["dealer_name"], a["user_name"]) == ("ADEEB ANJUM", "Ruhul Amin Sheikh")
    assert a["findings"]["stage"] == "examined" and a["findings"]["fraud"] == "no_evidence"
    # Nothing on file about b: said so, never read as a pass.
    assert b["findings"]["stage"] == "not_examined"
    assert body["run"] == {"pairs": 1, "photos": 2, "min_similarity": None, "neighbours": None,
                           "started_at": None, "finished_at": None}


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


def test_a_scope_it_does_not_know_is_a_400(client):
    assert client.get("/lookalikes", params={"scope": "nonsense"}).status_code == 400


def test_a_database_that_cannot_answer_is_a_503(client, monkeypatch):
    def down(db, **kwargs):
        raise RecordDatabaseError("gone")

    monkeypatch.setattr(lookalikes, "list_pairs", down)
    assert client.get("/lookalikes").status_code == 503
