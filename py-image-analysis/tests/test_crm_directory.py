"""Our copy of the CRM's dealers, employees and projects.

What has to hold:
- a read never asks the CRM; it queues what it did not know;
- `remember` asks only for ids not already held, and remembers a "no such row"
  so it is not asked again on every read;
- a dealer brings its newest project, and that project's site, with it;
- `refresh_all` re-reads everything, so a rename reaches the screens;
- the answers have the shapes the CRM reader's own methods returned, so the
  screens switch over without changing.

Postgres and the CRM are both stood in for here; the SQL itself is exercised by
`scripts/backfill_crm_directory.py` against the real database.
"""
import pytest

from app.core import crm_directory
from app.core.crm_directory import DEALERS, PROJECTS, USERS, CrmDirectory, _escape_like, _ids
from app.core.visit_db import DealerProfile


class FakeCrm:
    def __init__(self):
        self.dealers = {
            "101": DealerProfile(dealer_id="101", dealer_name="ANITA DEVI", account_type_id=10,
                                 account_title="IHB OWNER", state_id=5, area="KANTI", pin_no="843109"),
            "102": DealerProfile(dealer_id="102", dealer_name="RAMESH", account_type_id=10, state_id=2),
        }
        self.projects_of = {"101": {"project_id": 9001, "name": "", "projects": 2}}
        self.users = {"7": "SUJIT CHANDA"}
        self.sites = {"9001": {"project_id": 9001, "name": "ANITA HOUSE", "area_sqft": 1200.0,
                               "floors_estimated": 2, "total_floor_raw": 3, "crm_steel_kg": 900.0}}
        self.asked = []

    def dealer_profiles(self, ids):
        self.asked.append(("dealers", list(ids)))
        return {one: self.dealers[one] for one in ids if one in self.dealers}

    def projects_of_dealers(self, ids):
        return {one: self.projects_of[one] for one in ids if one in self.projects_of}

    def user_names(self, ids):
        self.asked.append(("users", list(ids)))
        return {one: self.users[one] for one in ids if one in self.users}

    def project_sites(self, ids):
        self.asked.append(("projects", list(ids)))
        return {one: self.sites[one] for one in ids if one in self.sites}


class MemoryDirectory(CrmDirectory):
    """The store with its three Postgres touch points held in memory."""

    def __init__(self, crm):
        super().__init__(db=object(), visit_db=crm)
        self.tables = {DEALERS: {}, USERS: {}, PROJECTS: {}}

    def _select_rows(self, table, ids):
        return [dict(self.tables[table][one]) for one in ids if one in self.tables[table]]

    def _present(self, table, ids):
        return {one for one in ids if one in self.tables[table]}

    def _upsert(self, table, rows):
        key = crm_directory.KEYS[table]
        for row in rows:
            self.tables[table][row[key]] = dict(row)
        return len(rows)

    def _all_keys(self, table):
        return sorted(self.tables[table])


@pytest.fixture(autouse=True)
def clean_queue():
    crm_directory.reset_crm_directory()
    yield
    crm_directory.reset_crm_directory()


@pytest.fixture
def crm():
    return FakeCrm()


@pytest.fixture
def directory(crm, monkeypatch):
    store = MemoryDirectory(crm)
    monkeypatch.setattr(crm_directory, "get_crm_directory", lambda: store)
    return store


def test_ids_are_normalised():
    assert _ids(["12", 12, "12.0", " 13 ", "", None, 0, "None"]) == ["12", "13"]


def test_a_typed_wildcard_matches_itself():
    assert _escape_like("50%_off") == "50\\%\\_off"


def test_a_read_never_asks_the_crm_and_queues_what_it_did_not_know(directory, crm):
    assert directory.dealer_names(["101"]) == {}
    assert crm.asked == []
    assert crm_directory.pending()[DEALERS] == 1


def test_draining_the_queue_fills_the_names_in(directory, crm):
    directory.dealer_names(["101", "102"])
    directory.user_names(["7"])
    crm_directory.drain_pending()
    assert directory.dealer_names(["101", "102"]) == {"101": "ANITA DEVI", "102": "RAMESH"}
    assert directory.user_names(["7"]) == {"7": "SUJIT CHANDA"}
    assert crm_directory.pending() == {DEALERS: 0, USERS: 0, PROJECTS: 0}


def test_remember_asks_only_for_what_is_not_held(directory, crm):
    directory.remember(dealers=["101"])
    crm.asked.clear()
    directory.remember(dealers=["101", "102"])
    assert ("dealers", ["102"]) in crm.asked
    assert ("dealers", ["101", "102"]) not in crm.asked


def test_an_id_the_crm_lacks_is_remembered_as_missing_and_not_asked_again(directory, crm):
    directory.remember(dealers=["999"])
    assert directory.tables[DEALERS]["999"]["found"] is False
    crm.asked.clear()
    directory.remember(dealers=["999"])
    assert crm.asked == []
    # A read treats it as unknown, and does not queue it again either.
    assert directory.dealer_names(["999"]) == {}
    assert crm_directory.pending()[DEALERS] == 0


def test_a_dealer_brings_its_newest_project_and_that_projects_site(directory, crm):
    directory.remember(dealers=["101"])
    assert directory.projects_of_dealers(["101"]) == {
        "101": {"project_id": 9001, "name": "ANITA HOUSE", "projects": 2}
    }
    assert directory.project_sites(["9001"])["9001"]["floors_estimated"] == 2


def test_dealers_answers_with_the_crm_readers_own_profile_shape(directory):
    directory.remember(dealers=["101"])
    profile = directory.dealers(["101"])["101"]
    assert isinstance(profile, DealerProfile)
    assert (profile.dealer_name, profile.state_id, profile.area, profile.pin_no) == (
        "ANITA DEVI", 5, "KANTI", "843109")


def test_refresh_all_picks_up_a_rename(directory, crm):
    directory.remember(dealers=["101"], users=["7"])
    crm.dealers["101"] = DealerProfile(dealer_id="101", dealer_name="ANITA KUMARI", state_id=5)
    crm.users["7"] = "S. CHANDA"
    directory.refresh_all()
    assert directory.dealer_names(["101"]) == {"101": "ANITA KUMARI"}
    assert directory.user_names(["7"]) == {"7": "S. CHANDA"}


def test_a_failed_fill_puts_the_ids_back(directory, monkeypatch):
    directory.dealer_names(["101"])

    def broken(**_):
        raise RuntimeError("CRM unreachable")

    monkeypatch.setattr(directory, "remember", broken)
    crm_directory.drain_pending()
    assert crm_directory.pending()[DEALERS] == 1
