"""Live tests: real Gemini, real CRM photos, the real `public` tables.

Deliberately outside `tests/`, so the root `tests/conftest.py` does not apply --
it blocks the live Gemini clients, forces CONFIG_FROM_ENV and switches Redis off,
and these tests want the opposite. They file work under decoy ids of 900,000,000
and up, and take it out again afterwards.

Money is capped twice: Rs 40 for one run, Rs 100 for everything ever recorded in
`.spend.json`. A test spends by calling `spend.charge(usd)` with what Gemini
reported, and the charge that passes either cap fails that test.

Off unless `LIVE_TESTS=1`.
"""
import json
import os
from pathlib import Path

import pytest

INR_PER_USD = 88.0
RUN_CAP_INR = 40.0
LEDGER_CAP_INR = 100.0
RUN_CAP_USD = RUN_CAP_INR / INR_PER_USD
LEDGER_CAP_USD = LEDGER_CAP_INR / INR_PER_USD
LEDGER = Path(__file__).with_name(".spend.json")
DECOY_FLOOR = 900_000_000


def pytest_collection_modifyitems(config, items):
    here = str(Path(__file__).parent)
    live = [item for item in items if str(item.fspath).startswith(here)]
    for item in live:
        item.add_marker(pytest.mark.live)
        if os.environ.get("LIVE_TESTS") != "1":
            item.add_marker(pytest.mark.skip(reason="live tests spend money; set LIVE_TESTS=1"))


class Spend:
    """What this run has spent, and what every run has.

    Fails closed: a missing ledger is a first run (nothing spent), but one that
    exists and cannot be read as `{"total_usd": <number>}` counts as spent out,
    so a damaged file can never reopen the budget.
    """

    def __init__(self, path: Path = LEDGER):
        self.path = Path(path)
        self._run_usd = 0.0
        self._halted = ""

    def _read(self) -> float:
        try:
            text = self.path.read_text()
        except FileNotFoundError:
            return 0.0
        except OSError:
            return float("inf")
        try:
            total = json.loads(text)["total_usd"]
            if isinstance(total, bool) or not isinstance(total, (int, float)) or total < 0:
                return float("inf")
            return float(total)
        except (ValueError, KeyError, TypeError):
            return float("inf")

    def _write(self, total_usd: float) -> None:
        # Temp file then rename, so a kill mid-write leaves the old ledger whole.
        temp = self.path.with_name(self.path.name + ".tmp")
        temp.write_text(json.dumps({"total_usd": total_usd}))
        os.replace(temp, self.path)

    def check(self) -> None:
        """Fail now if a cap has been reached; call before spending."""
        if self._halted:
            pytest.fail(self._halted)
        if self._run_usd > RUN_CAP_USD:
            self._halted = f"live run passed its Rs {RUN_CAP_INR:.0f} cap (Rs {self.total_inr():.2f})"
        elif self._read() > LEDGER_CAP_USD:
            self._halted = f"live ledger passed Rs {LEDGER_CAP_INR:.0f} (Rs {self.ledger_inr():.2f})"
        if self._halted:
            pytest.fail(self._halted)

    def charge(self, usd: float) -> None:
        if not isinstance(usd, (int, float)) or usd < 0 or usd != usd:
            pytest.fail(f"a charge must be a non-negative number; got {usd!r}")
        self.check()
        # Recorded before the verdict, so the charge that trips a cap is on the ledger.
        self._run_usd += usd
        self._write(self._read() + usd)
        self.check()

    def total_inr(self) -> float:
        return self._run_usd * INR_PER_USD

    def ledger_inr(self) -> float:
        return self._read() * INR_PER_USD


@pytest.fixture(scope="session")
def live_settings():
    """The real settings: config-manager on, the stage record database."""
    assert os.environ.get("CONFIG_FROM_ENV") != "true", "live tests need config-manager"
    from app.config import get_settings

    settings = get_settings()
    assert settings.record_db_host, "no record database configured"
    assert not settings.record_db_schema, "live tests run on the public tables"
    return settings


@pytest.fixture(scope="session")
def spend(live_settings):
    ledger = Spend()
    if ledger.ledger_inr() >= LEDGER_CAP_INR:  # also true for an unreadable ledger
        pytest.skip(f"the live ledger is at Rs {ledger.ledger_inr():.2f} of Rs {LEDGER_CAP_INR:.0f}")
    return ledger


@pytest.fixture
def fresh_visits(live_settings):
    """`fresh_visits(n)`: the newest visits whose link is not in `image_urls` yet."""
    from app.core.record_db import get_record_db

    def pick(n: int):
        db = get_record_db()
        found, after = [], None
        while len(found) < n:
            sql = (
                "SELECT dh_id, source_url, dealer_id, post_user, visit_date, latitude, longitude "
                "FROM visit_points WHERE source_url LIKE 'https://%%' "
            )
            params = []
            if after is not None:
                sql += "AND dh_id < %s "
                params.append(after)
            rows = db.select(sql + "ORDER BY dh_id DESC LIMIT 2000", params)
            if not rows:
                break
            after = rows[-1]["dh_id"]
            links = list({row["source_url"] for row in rows})
            known = {
                row["source_url"]
                for row in db.select("SELECT source_url FROM image_urls WHERE source_url = ANY(%s)", (links,))
            }
            seen = {row["source_url"] for row in found}
            for row in rows:
                if row["source_url"] not in known and row["source_url"] not in seen:
                    seen.add(row["source_url"])
                    found.append(row)
        return [
            {key: row[key] for key in
             ("source_url", "dealer_id", "post_user", "visit_date", "latitude", "longitude")}
            for row in found[:n]
        ]

    return pick


@pytest.fixture
def decoy_ids(live_settings):
    """`decoy_ids(n)`: fresh decoy ids; their rows are removed when the test ends."""
    from app.core.decoy_db import get_decoy_store
    from app.core.record_db import get_record_db

    taken = []

    def pick(n: int):
        top = get_decoy_store().next_dh_id()
        start = max(top, DECOY_FLOOR, max(taken, default=0) + 1)
        ids = list(range(start, start + n))
        taken.extend(ids)
        return ids

    yield pick

    db = get_record_db()
    ids = list(taken)
    # Reviews hang off the photo, not the visit, so they go by the image ids the
    # pipeline rows carry -- and before those rows do.
    db.execute(
        "DELETE FROM image_reviews WHERE image_id IN "
        "(SELECT image_id FROM image_pipeline WHERE dh_id = ANY(%s))", (ids,))
    # pipeline_jobs does not exist until the queue lands.
    if db.scalar("SELECT to_regclass('public.pipeline_jobs')", (), None):
        db.execute("DELETE FROM pipeline_jobs WHERE subject = ANY(%s)", ([f"dh:{i}" for i in ids],))
    db.execute("DELETE FROM image_pipeline WHERE dh_id = ANY(%s)", (ids,))
    db.execute("DELETE FROM decoy_uploads WHERE dh_id = ANY(%s)", (ids,))
