"""The verdict rule routes: read, publish, roll back, try, and the log."""
import copy

import pytest

from app.config import get_settings
from app.core.verdict_rule_store import VerdictRuleStore, forget_rule_set
from app.core.verdict_rules import STARTING_RULE_SET, rule

from tests.test_verdict_rule_store import _Db
from tests.test_verdict_rules import _three

ROUTE = "/api/v1/rules/verdict"
ENDPOINT = "app.api.v1.endpoints.verdict_rules"


class _Log:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def recent(self, limit=200):
        return self.rows[:limit]

    def counts(self):
        return {"total": len(self.rows), "fraud": 1, "suspected": 1, "clear": 1}


@pytest.fixture
def stores(monkeypatch):
    held = VerdictRuleStore(_Db())
    log = _Log(_three())
    for where in (ENDPOINT, "app.core.verdict_rule_store"):
        monkeypatch.setattr(f"{where}.get_verdict_rule_store", lambda: held)
        monkeypatch.setattr(f"{where}.record_db_enabled", lambda *_: True)
    monkeypatch.setattr(f"{ENDPOINT}.get_verdict_record_store", lambda: log)
    forget_rule_set()
    yield held, log
    forget_rule_set()


def _body(rule_set=None, **extra):
    rule_set = rule_set or STARTING_RULE_SET
    return {"rules": rule_set["rules"], "settings": rule_set["settings"], **extra}


def _stricter(value=0.95):
    changed = copy.deepcopy(STARTING_RULE_SET)
    rule(changed, "judge_reused")["when"][1]["value"] = value
    return changed


def test_with_nothing_published_the_starting_rules_are_in_force(client, stores):
    found = client.get(ROUTE).json()
    assert found["version"] is None and found["versions"] == []
    assert [one["id"] for one in found["rule_set"]["rules"]] == \
        [one["id"] for one in STARTING_RULE_SET["rules"]]
    # The vocabulary a screen writes a rule in comes with it.
    assert "own_best_similarity" in found["facts"] and "below" in found["operators"]
    assert found["outcomes"] == ["fraud", "suspected", "judge", "note"]
    assert found["saving"] is True


def test_an_invalid_rule_set_is_refused_with_every_problem_and_nothing_written(client, stores):
    broken = copy.deepcopy(STARTING_RULE_SET)
    broken["rules"].append({"id": "flags_everything", "name": "Everything", "family": "note",
                            "when": [], "outcome": "fraud", "kind": "none", "reason": "x"})
    rule(broken, "different_building")["when"][0]["fact"] = "no_such_fact"
    answer = client.post(ROUTE, json=_body(broken))
    assert answer.status_code == 400
    problems = answer.json()["detail"]["problems"]
    assert any("would flag every photo" in one for one in problems)
    assert any("no fact called" in one for one in problems)
    assert stores[0].versions() == []


def test_a_publish_goes_live_and_shows_in_the_history(client, stores):
    published = client.post(ROUTE, json=_body(_stricter(), note="stricter reuse bar",
                                              author="soumya"))
    assert published.status_code == 200, published.text
    assert published.json()["message"].startswith("Published as v1")
    found = client.get(ROUTE).json()
    assert found["version"] == 1
    assert rule(found["rule_set"], "judge_reused")["when"][1]["value"] == 0.95
    assert found["versions"][0]["note"] == "stricter reuse bar" and found["versions"][0]["active"]


def test_activate_rolls_back_and_an_unknown_version_is_404(client, stores):
    client.post(ROUTE, json=_body(_stricter(0.95)))
    client.post(ROUTE, json=_body(_stricter(0.97)))
    assert client.get(ROUTE).json()["version"] == 2
    back = client.post(f"{ROUTE}/1/activate")
    assert back.status_code == 200 and back.json()["version"] == 1
    assert back.json()["message"] == "v1 is live again."
    assert client.post(f"{ROUTE}/9/activate").status_code == 404


def test_try_reports_the_verdict_a_moved_bar_would_change(client, stores):
    found = client.post(f"{ROUTE}/try", json=_body(_stricter())).json()
    assert found["checked"] == 3 and found["changed"] == 1
    assert found["examples"][0]["image_id"] == "reused"
    assert found["before"]["fraud"] == 1 and found["after"]["fraud"] == 0
    # Trying writes nothing.
    assert stores[0].versions() == []


def test_try_refuses_an_invalid_set_too(client, stores):
    broken = copy.deepcopy(STARTING_RULE_SET)
    rule(broken, "judge_reused")["when"][1]["value"] = "high"
    assert client.post(f"{ROUTE}/try", json=_body(broken)).status_code == 400


def test_the_log_lists_the_newest_verdicts(client, stores):
    found = client.get(f"{ROUTE}/log?limit=2").json()
    assert [one["image_id"] for one in found["items"]] == ["reused", "clean"]
    assert found["counts"]["total"] == 3


def test_an_environment_switch_is_said_on_the_screen(client, stores, monkeypatch):
    monkeypatch.setattr(get_settings(), "suspect_without_construction", False, raising=False)
    assert client.get(ROUTE).json()["switched_off"] == ["no_building_work"]


def test_with_no_record_database_the_rules_are_read_but_not_kept(client, monkeypatch):
    monkeypatch.setattr(f"{ENDPOINT}.record_db_enabled", lambda *_: False)
    found = client.get(ROUTE).json()
    assert found["saving"] is False and found["version"] is None
    assert client.post(ROUTE, json=_body()).status_code == 404
    assert client.post(f"{ROUTE}/try", json=_body()).json()["checked"] == 0


class _Logged:
    def for_ids(self, image_ids):
        assert set(image_ids) == {"img_a", "img_b"}
        return {"img_a": {"rules": [{"id": "different_building", "name": "Different building",
                                     "family": "same_area", "outcome": "suspected",
                                     "reason": "Unlike all 3.", "settles": False}]}}


def test_each_verdict_row_carries_the_rules_fired_on_its_upload(monkeypatch):
    from app.api.v1.endpoints.compare import _fired_rules

    monkeypatch.setattr("app.api.v1.endpoints.compare.record_db_enabled", lambda *_: True)
    monkeypatch.setattr("app.core.verdict_record.get_verdict_record_store", lambda: _Logged())
    found = _fired_rules([{"comparison_id": "c1", "left_image_id": "img_a"},
                          {"comparison_id": "c2", "left_image_id": "img_b"}])
    # Keyed by the row: what a chip needs and the rule's own reason, not the facts.
    assert found == {"c1": [{"id": "different_building", "name": "Different building",
                             "family": "same_area", "outcome": "suspected", "kind": None,
                             "reason": "Unlike all 3."}]}


def test_a_log_that_cannot_be_read_leaves_the_rows_without_rules(monkeypatch):
    from app.api.v1.endpoints.compare import _fired_rules

    def broken():
        raise RuntimeError("the record database went away")

    monkeypatch.setattr("app.api.v1.endpoints.compare.record_db_enabled", lambda *_: True)
    monkeypatch.setattr("app.core.verdict_record.get_verdict_record_store", broken)
    assert _fired_rules([{"comparison_id": "c1", "left_image_id": "img_a"}]) == {}
