"""The stored rule sets: publish, roll back, and what a verdict reads when asked for the live one."""
import contextlib
import copy
import json

import pytest

from app.core import verdict_rule_store
from app.core.verdict_rule_store import (
    TABLE,
    VERSION_COLUMNS,
    VerdictRuleStore,
    active_rule_set,
    forget_rule_set,
)
from app.core.verdict_rules import STARTING_RULE_SET, rule


class _Cursor:
    def __init__(self, db):
        self.db = db
        self.rowcount = 0
        self._row = None

    def execute(self, sql, params=()):
        self.rowcount = self.db.execute(sql, params)
        if "MAX(version)" in sql:
            self._row = {"next": max([row["version"] for row in self.db.rows], default=0) + 1}

    def fetchone(self):
        return self._row


class _Db:
    """The table in memory, answering the handful of statements the store sends."""

    def __init__(self):
        self.rows = []
        self.fail = False

    def _check(self):
        if self.fail:
            raise RuntimeError("the record database went away")

    def execute(self, sql, params=()):
        self._check()
        params = list(params)
        if sql.startswith("INSERT"):
            self.rows.append(dict(zip(VERSION_COLUMNS, params)))
            return 1
        if "SET active = 0" in sql:
            for row in self.rows:
                row["active"] = 0
        elif "SET active = 1" in sql:
            for row in self.rows:
                if row["version"] == params[0]:
                    row["active"] = 1
        return 0

    def select_one(self, sql, params=()):
        self._check()
        if "active = 1" in sql:
            live = [row for row in self.rows if row["active"] == 1]
            return max(live, key=lambda row: row["version"]) if live else None
        found = [row for row in self.rows if row["version"] == list(params)[0]]
        return found[0] if found else None

    def select(self, sql, params=()):
        self._check()
        return sorted(self.rows, key=lambda row: -row["version"])[: list(params)[0]]

    @contextlib.contextmanager
    def transaction(self):
        self._check()
        yield _Cursor(self)


def _stricter():
    changed = copy.deepcopy(STARTING_RULE_SET)
    rule(changed, "judge_reused")["when"][1]["value"] = 0.95
    return changed


@pytest.fixture
def store(monkeypatch):
    held = VerdictRuleStore(_Db())
    monkeypatch.setattr(verdict_rule_store, "record_db_enabled", lambda *_: True)
    monkeypatch.setattr(verdict_rule_store, "get_verdict_rule_store", lambda: held)
    forget_rule_set()
    yield held
    forget_rule_set()


def test_an_invalid_rule_set_is_refused_and_nothing_is_stored(store):
    broken = copy.deepcopy(STARTING_RULE_SET)
    broken["rules"][0]["outcome"] = "guilty"
    with pytest.raises(ValueError) as refused:
        store.publish(broken, author="soumya")
    assert "guilty" in str(refused.value)
    assert store.versions() == [] and store.active() is None


def test_a_published_rule_set_is_live_and_the_one_before_it_is_not(store):
    first = store.publish(STARTING_RULE_SET, author="soumya", note="as shipped")
    assert first["version"] == 1 and first["active"] is True
    second = store.publish(_stricter(), author="soumya", note="raise the reuse bar")
    assert second["version"] == 2
    live = store.active()
    assert live["version"] == 2 and live["note"] == "raise the reuse bar"
    assert rule(live["rule_set"], "judge_reused")["when"][1]["value"] == 0.95
    assert [(one["version"], one["active"]) for one in store.versions()] == [(2, True), (1, False)]


def test_an_earlier_version_can_be_made_live_again(store):
    store.publish(STARTING_RULE_SET)
    store.publish(_stricter())
    back = store.activate(1)
    assert back["version"] == 1 and back["active"] is True
    assert store.active()["version"] == 1
    assert store.activate(99) is None


def test_with_nothing_published_a_verdict_reads_the_starting_rules(store):
    rules, version, gap = active_rule_set()
    assert rules == STARTING_RULE_SET and version is None and gap == ""


def test_a_verdict_reads_the_live_version(store):
    store.publish(_stricter())
    rules, version, gap = active_rule_set()
    assert version == 1 and gap == ""
    assert rule(rules, "judge_reused")["when"][1]["value"] == 0.95


def test_the_live_rule_set_is_remembered_until_something_is_published(store):
    store.publish(STARTING_RULE_SET)
    assert active_rule_set()[1] == 1
    # Somebody else's publish, behind this process's back.
    store.db.rows.append({**store.db.rows[0], "version": 2, "active": 1,
                          "body": json.dumps(_stricter())})
    store.db.rows[0]["active"] = 0
    assert active_rule_set()[1] == 1
    forget_rule_set()
    assert active_rule_set()[1] == 2
    store.activate(1)
    assert active_rule_set()[1] == 1


def test_an_unreadable_store_falls_back_to_the_starting_rules_and_says_so(store):
    store.publish(_stricter())
    forget_rule_set()
    store.db.fail = True
    rules, version, gap = active_rule_set()
    assert rules == STARTING_RULE_SET and version is None
    assert "starting rules" in gap


def test_a_stored_rule_set_that_no_longer_validates_is_not_used(store):
    store.publish(STARTING_RULE_SET)
    store.db.rows[0]["body"] = json.dumps({"rules": [], "settings": {}})
    forget_rule_set()
    rules, version, gap = active_rule_set()
    assert rules == STARTING_RULE_SET and version is None and "version 1" in gap


def test_with_no_record_database_the_starting_rules_are_read_without_complaint(store, monkeypatch):
    monkeypatch.setattr(verdict_rule_store, "record_db_enabled", lambda *_: False)
    assert active_rule_set() == (STARTING_RULE_SET, None, "")


def test_round_trip_on_the_database(record_tables):
    real = VerdictRuleStore(record_tables)
    record_tables.execute(f"DELETE FROM {TABLE}")
    assert real.publish(STARTING_RULE_SET, author="test")["version"] == 1
    assert real.publish(_stricter(), author="test")["version"] == 2
    assert real.active()["version"] == 2
    assert real.activate(1)["active"] is True
    record_tables.execute(f"DELETE FROM {TABLE}")


def test_a_version_stored_before_a_later_starting_rule_keeps_its_edits_and_gains_it(store):
    """`photographed_off_a_screen` was added 2026-11-27. A version published before
    it must stay live -- falling back to the starting rules would drop its edits --
    and the new rule joins it as it starts."""
    older = _stricter()
    older["rules"] = [one for one in older["rules"] if one["id"] != "photographed_off_a_screen"]
    store.publish(older)

    rules, version, gap = active_rule_set()

    assert version == 1 and gap == ""
    assert rule(rules, "judge_reused")["when"][1]["value"] == 0.95
    assert rule(rules, "photographed_off_a_screen") is not None
    assert rule(rules, "photographed_off_a_screen") == rule(STARTING_RULE_SET,
                                                            "photographed_off_a_screen")
