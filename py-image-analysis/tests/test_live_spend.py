"""The live-test money guard, tested free: a tmp ledger, no Gemini, no LIVE_TESTS.

Lives under tests/ because tests_live/ is skipped unless LIVE_TESTS=1, and a guard
that is only tested when money can be spent is not tested.
"""
import json

import pytest

from tests_live.conftest import INR_PER_USD, LEDGER_CAP_INR, RUN_CAP_INR, Spend

FAILED = pytest.fail.Exception
USD_40 = RUN_CAP_INR / INR_PER_USD
USD_100 = LEDGER_CAP_INR / INR_PER_USD


def _spend(tmp_path, content=None):
    path = tmp_path / ".spend.json"
    if content is not None:
        path.write_text(content)
    return Spend(path)


def test_a_missing_ledger_is_nothing_spent(tmp_path):
    spend = _spend(tmp_path)
    assert spend.ledger_inr() == 0.0 and spend.total_inr() == 0.0


@pytest.mark.parametrize("content", ["not json {", "[1, 2]", '{"total_usd": null}', '{"total_usd": "5"}',
                                     '{"total_usd": -3}', "{}", ""])
def test_an_unreadable_ledger_counts_as_spent_out(tmp_path, content):
    spend = _spend(tmp_path, content)
    assert spend.ledger_inr() >= LEDGER_CAP_INR
    with pytest.raises(FAILED):
        spend.charge(0.0)


def test_the_run_cap_trips_at_rs_40_and_stays_tripped(tmp_path):
    spend = _spend(tmp_path)
    spend.charge(USD_40)  # exactly at the cap is allowed
    with pytest.raises(FAILED):
        spend.charge(0.001)
    # Later tests cannot spend: every further check and charge fails at once.
    with pytest.raises(FAILED):
        spend.check()
    with pytest.raises(FAILED):
        spend.charge(0.0)


def test_the_ledger_cap_trips_at_rs_100(tmp_path):
    path = tmp_path / ".spend.json"
    path.write_text(json.dumps({"total_usd": USD_100 - 0.01}))
    spend = Spend(path)
    spend.charge(0.005)
    with pytest.raises(FAILED):
        spend.charge(0.01)
    assert json.loads(path.read_text())["total_usd"] > USD_100


def test_a_ledger_at_rs_100_refuses_the_session(tmp_path):
    spend = _spend(tmp_path, json.dumps({"total_usd": USD_100}))
    assert spend.ledger_inr() >= LEDGER_CAP_INR


@pytest.mark.parametrize("usd", [-0.01, float("nan"), "1"])
def test_a_bad_charge_is_rejected_and_not_recorded(tmp_path, usd):
    spend = _spend(tmp_path)
    with pytest.raises(FAILED):
        spend.charge(usd)
    assert spend.ledger_inr() == 0.0 and not (tmp_path / ".spend.json").exists()


def test_the_write_is_atomic_and_leaves_a_valid_file(tmp_path):
    spend = _spend(tmp_path)
    spend.charge(0.1)
    spend.charge(0.2)
    path = tmp_path / ".spend.json"
    assert json.loads(path.read_text())["total_usd"] == pytest.approx(0.3)
    assert [p.name for p in tmp_path.iterdir()] == [".spend.json"]
