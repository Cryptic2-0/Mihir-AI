"""Where the tamper check sits in the pipeline: asked once, of a photograph the
door let through, never able to break an ingest, and a ground for head office."""
import asyncio

import pytest

from app.core.ingest_worker import IngestQueueWorker
from app.core.review_record import REASON_TAMPER, REASONS
from app.core.tamper_check import CHECK_KEYS, PROMPT_VERSION, TamperFinding
from app.core.tamper_record import normalise, to_row

from tests.conftest import make_image
from tests.test_intake import FakeIntakeClient, answer


def _finding(**levels):
    return TamperFinding(
        levels={**{key: "no" for key in CHECK_KEYS}, **levels},
        evidence="a phone bezel runs down the left edge" if levels else "",
        model="fake-tamper", prompt_tokens=1600, output_tokens=60,
    )


class _Client:
    def __init__(self, finding):
        self.finding = finding
        self.calls = 0

    async def check(self, image_bytes, mime_type="image/jpeg"):
        self.calls += 1
        if isinstance(self.finding, Exception):
            raise self.finding
        return self.finding


class _Store:
    def __init__(self, earlier=None, fail=False):
        self.earlier = earlier
        self.fail = fail
        self.saved = []
        self.asked = []

    def latest(self, image_id):
        self.asked.append(image_id)
        return self.earlier

    def save(self, image_id, finding, settings=None, source_url=""):
        if self.fail:
            raise RuntimeError("the record database went away")
        self.saved.append((image_id, finding, source_url))
        return {}


@pytest.fixture
def wired(monkeypatch, service):
    """The service with the tamper check on, against a fake client and a fake log."""

    def install(finding=None, earlier=None, fail=False, database=True):
        client = _Client(finding if finding is not None else _finding())
        store = _Store(earlier=earlier, fail=fail)
        monkeypatch.setattr(service.settings, "tamper_check_enabled", True)
        # The cursor is not the subject here, and with it on every ingest would
        # reach for the blocked pipeline store.
        monkeypatch.setattr(service.settings, "pipeline_state_enabled", False)
        monkeypatch.setattr("app.core.record_db.record_db_enabled", lambda *_: database)
        monkeypatch.setattr("app.core.tamper_check.get_tamper_client", lambda: client)
        monkeypatch.setattr("app.core.tamper_record.get_tamper_record_store", lambda: store)
        return service, client, store

    return install


def _ask(service, new=True):
    return asyncio.run(service._tamper(b"bytes", "image/jpeg", "img_1", "https://x.test/a.jpg", new=new))


# --- the one call ------------------------------------------------------------


def test_switched_off_it_asks_nothing(wired, monkeypatch):
    service, client, store = wired()
    monkeypatch.setattr(service.settings, "tamper_check_enabled", False)
    row, spent = _ask(service)
    assert row is None and spent.total_tokens == 0
    assert client.calls == 0 and store.saved == []


def test_with_no_record_database_it_asks_nothing(wired):
    service, client, _ = wired(database=False)
    row, spent = _ask(service)
    assert row is None and spent.total_tokens == 0 and client.calls == 0


def test_a_new_photograph_is_asked_once_logged_and_billed(wired):
    service, client, store = wired(_finding(recaptured="clear"))
    row, spent = _ask(service)
    assert client.calls == 1
    # A photograph the corpus has never seen cannot have been asked before.
    assert store.asked == []
    assert [(image_id, link) for image_id, _, link in store.saved] == [("img_1", "https://x.test/a.jpg")]
    assert row["flags"] == ["recaptured"] and row["flagged"]
    assert (spent.tamper_input_tokens, spent.tamper_output_tokens) == (1600, 60)


def test_a_photograph_already_answered_is_not_asked_again(wired):
    earlier = normalise(to_row("img_1", _finding(screenshot="clear"), None))
    service, client, store = wired(earlier=earlier)
    row, spent = _ask(service, new=False)
    assert client.calls == 0 and store.saved == []
    assert row["flags"] == ["screenshot"]
    assert spent.total_tokens == 0


def test_an_answer_under_an_older_wording_is_asked_again(wired):
    earlier = normalise(to_row("img_1", _finding(), None))
    earlier["prompt_version"] = f"{PROMPT_VERSION}-old"
    service, client, _ = wired(earlier=earlier)
    _ask(service, new=False)
    assert client.calls == 1


def test_a_failed_call_is_no_finding_and_no_exception(wired):
    service, _, store = wired(RuntimeError("503 from upstream"))
    row, spent = _ask(service)
    assert row is None and spent.total_tokens == 0 and store.saved == []


def test_a_check_that_could_not_be_read_is_logged_and_billed_but_flags_nothing(wired):
    unanswered = TamperFinding(error="the answer could not be read", prompt_tokens=1600)
    service, _, store = wired(unanswered)
    row, spent = _ask(service)
    assert row["answered"] is False and row["flagged"] is False
    assert len(store.saved) == 1
    assert spent.tamper_input_tokens == 1600


def test_a_failed_log_write_still_reports_the_finding(wired):
    service, _, _ = wired(_finding(ai_made="clear"), fail=True)
    row, _ = _ask(service)
    assert row["flags"] == ["ai_made"]


# --- inside an ingest --------------------------------------------------------


def _ingest(service, colour=(70, 130, 180)):
    return asyncio.run(service.ingest_image(
        make_image(colour=colour), "image/png",
        metadata={"source_url": "https://x.test/visit.png"},
    ))


@pytest.mark.parametrize("probe_first", [True, False])
def test_an_ingest_asks_once_and_carries_the_answer_and_the_bill(wired, monkeypatch, probe_first):
    service, client, store = wired(_finding(recaptured="clear"))
    monkeypatch.setattr(service.settings, "ingest_probe_before_gate", probe_first)
    result = _ingest(service)
    assert result.status == "success"
    assert client.calls == 1 and len(store.saved) == 1
    assert result.tamper.flagged and result.tamper.flags == ["recaptured"]
    assert result.tamper.labels == ["Photo of a screen or print"]
    assert result.usage.tamper_input_tokens == 1600
    assert result.usage.cost_usd > 0


def test_the_same_photograph_ingested_again_is_not_asked_again(wired):
    service, client, _ = wired()
    _ingest(service)
    again = _ingest(service)
    assert again.reused
    assert client.calls == 1


def test_an_ingest_survives_the_check_failing(wired):
    service, _, _ = wired(RuntimeError("503 from upstream"))
    result = _ingest(service)
    assert result.status == "success"
    assert result.tamper is None
    assert result.usage.tamper_input_tokens == 0


@pytest.mark.parametrize("probe_first", [True, False])
def test_a_photograph_the_door_refuses_is_never_asked(wired, monkeypatch, probe_first):
    service, client, store = wired(_finding(recaptured="clear"))
    refusing = FakeIntakeClient(fields=answer(shows_construction=False))
    monkeypatch.setattr("app.core.intake_gate.get_intake_client", lambda: refusing)
    monkeypatch.setattr(service.settings, "intake_gate_ingest", True)
    monkeypatch.setattr(service.settings, "intake_log_enabled", False)
    monkeypatch.setattr(service.settings, "intake_local_gate", False)
    monkeypatch.setattr(service.settings, "ingest_probe_before_gate", probe_first)
    result = _ingest(service)
    assert result.status == "refused"
    assert client.calls == 0 and store.saved == []


# --- a ground for head office ------------------------------------------------


def test_tamper_is_a_ground_the_queue_counts():
    assert REASON_TAMPER == "tamper"
    assert REASON_TAMPER in REASONS


class _Rows:
    def __init__(self, row=None, error=None):
        self.row = row
        self.error = error

    def latest(self, image_id):
        if self.error:
            raise self.error
        return self.row


def _worker(monkeypatch, rows, enabled=True, database=True):
    worker = IngestQueueWorker.__new__(IngestQueueWorker)
    worker.settings = type("S", (), {"tamper_check_enabled": enabled})()
    monkeypatch.setattr("app.core.ingest_worker.record_db_enabled", lambda *_: database)
    monkeypatch.setattr("app.core.ingest_worker.get_tamper_record_store", lambda: rows)
    return worker


def test_the_worker_reads_a_flagged_photograph_in_words(monkeypatch):
    flagged = normalise(to_row("img_1", _finding(recaptured="clear"), None))
    worker = _worker(monkeypatch, _Rows(flagged))
    said = worker._tampered("img_1")
    assert said.startswith("Photo of a screen or print")
    assert "a phone bezel runs down the left edge" in said


def test_the_worker_says_nothing_for_a_clean_or_unasked_photograph(monkeypatch):
    clean = normalise(to_row("img_1", _finding(), None))
    assert _worker(monkeypatch, _Rows(clean))._tampered("img_1") == ""
    assert _worker(monkeypatch, _Rows(None))._tampered("img_1") == ""


def test_the_worker_never_stops_for_the_lookup(monkeypatch):
    flagged = normalise(to_row("img_1", _finding(recaptured="clear"), None))
    assert _worker(monkeypatch, _Rows(error=RuntimeError("db down")))._tampered("img_1") == ""
    assert _worker(monkeypatch, _Rows(flagged), enabled=False)._tampered("img_1") == ""
    assert _worker(monkeypatch, _Rows(flagged), database=False)._tampered("img_1") == ""
