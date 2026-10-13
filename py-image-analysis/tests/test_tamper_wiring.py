"""Where the tamper check sits in the pipeline: the free shape check always, the
model only when asked for, of a photograph the door let through, never able to
break an ingest, and a ground for head office."""
import asyncio

import pytest

from app.core.ingest_worker import IngestQueueWorker
from app.core.review_record import REASON_TAMPER, REASONS
from app.core.tamper_check import CHECK_KEYS, PROMPT_VERSION, SHAPE_FLAG, TamperFinding
from app.core.tamper_record import normalise, to_row

from tests.conftest import make_image
from tests.test_intake import FakeIntakeClient, answer

# 514x704 is Gemini's 864x1184 as the app would send it; 512x384 is a phone's 4:3.
TOOL_SHAPED = dict(width=514, height=704)
CAMERA_SHAPED = dict(width=512, height=384)


def _finding(**levels):
    return TamperFinding(
        levels={**{key: "no" for key in CHECK_KEYS}, **levels},
        evidence="the scaffolding melts into the wall" if levels else "",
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
    """The service with the tamper check on, against a fake client and a fake log.

    `ask` is TAMPER_ASK_MODEL. It ships off; most of these tests are about the
    call, so the fixture turns it on unless told otherwise.
    """

    def install(finding=None, earlier=None, fail=False, database=True, ask=True):
        client = _Client(finding if finding is not None else _finding())
        store = _Store(earlier=earlier, fail=fail)
        monkeypatch.setattr(service.settings, "tamper_check_enabled", True)
        monkeypatch.setattr(service.settings, "tamper_ask_model", ask)
        # The cursor is not the subject here, and with it on every ingest would
        # reach for the blocked pipeline store.
        monkeypatch.setattr(service.settings, "pipeline_state_enabled", False)
        monkeypatch.setattr("app.core.record_db.record_db_enabled", lambda *_: database)
        monkeypatch.setattr("app.core.tamper_check.get_tamper_client", lambda: client)
        monkeypatch.setattr("app.core.tamper_record.get_tamper_record_store", lambda: store)
        return service, client, store

    return install


def _ask(service, new=True, data=b"bytes"):
    return asyncio.run(service._tamper(data, "image/jpeg", "img_1", "https://x.test/a.jpg", new=new))


# --- the call, when the model is asked ---------------------------------------


def test_switched_off_it_does_nothing(wired, monkeypatch):
    service, client, store = wired()
    monkeypatch.setattr(service.settings, "tamper_check_enabled", False)
    row, spent = _ask(service, data=make_image(**TOOL_SHAPED))
    assert row is None and spent.total_tokens == 0
    assert client.calls == 0 and store.saved == []


def test_with_no_record_database_it_does_nothing(wired):
    service, client, _ = wired(database=False)
    row, spent = _ask(service)
    assert row is None and spent.total_tokens == 0 and client.calls == 0


def test_a_new_photograph_is_asked_once_logged_and_billed(wired):
    service, client, store = wired(_finding(ai_made="clear"))
    row, spent = _ask(service)
    assert client.calls == 1
    # A photograph the corpus has never seen cannot have been asked before.
    assert store.asked == []
    assert [(image_id, link) for image_id, _, link in store.saved] == [("img_1", "https://x.test/a.jpg")]
    assert row["flags"] == ["ai_made"] and row["flagged"]
    assert (spent.tamper_input_tokens, spent.tamper_output_tokens) == (1600, 60)


def test_the_screen_answers_are_recorded_and_raise_nothing(wired):
    """Out of the box this gate is about AI edits; the rest is the compare stage's."""
    service, _, _ = wired(_finding(recaptured="clear", screenshot="clear"))
    row, _ = _ask(service)
    assert row["levels"]["recaptured"] == "clear"
    assert row["flags"] == [] and not row["flagged"]


def test_a_photograph_already_answered_is_not_asked_again(wired):
    earlier = normalise(to_row("img_1", _finding(ai_made="clear"), None))
    service, client, store = wired(earlier=earlier)
    row, spent = _ask(service, new=False)
    assert client.calls == 0 and store.saved == []
    assert row["flags"] == ["ai_made"]
    assert spent.total_tokens == 0


def test_an_answer_under_an_older_wording_is_asked_again(wired):
    earlier = normalise(to_row("img_1", _finding(), None))
    earlier["prompt_version"] = f"{PROMPT_VERSION}-old"
    service, client, _ = wired(earlier=earlier)
    _ask(service, new=False)
    assert client.calls == 1


def test_a_row_kept_for_the_shape_alone_is_not_an_answer_once_the_model_is_asked(wired):
    earlier = normalise(to_row("img_1", TamperFinding(asked=False, shape="864x1184 (Gemini)"), None))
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


# --- the free half -----------------------------------------------------------


def test_unasked_a_camera_shaped_photograph_costs_nothing_and_leaves_no_row(wired):
    service, client, store = wired(ask=False)
    row, spent = _ask(service, data=make_image(**CAMERA_SHAPED))
    assert row is None and spent.total_tokens == 0
    assert client.calls == 0 and store.saved == []


def test_unasked_a_tool_shaped_photograph_is_flagged_for_nothing(wired):
    service, client, store = wired(ask=False)
    row, spent = _ask(service, data=make_image(**TOOL_SHAPED))
    assert client.calls == 0 and spent.total_tokens == 0
    assert row["flags"] == [SHAPE_FLAG] and row["flagged"]
    assert row["labels"] == ["AI tool picture shape"]
    assert row["asked"] is False and row["answered"] is True
    assert "864x1184" in row["evidence"]
    assert len(store.saved) == 1


def test_asked_the_shape_is_found_beside_whatever_the_model_said(wired):
    service, _, _ = wired(_finding())
    assert _ask(service, data=make_image(**TOOL_SHAPED))[0]["flags"] == [SHAPE_FLAG]
    service, _, _ = wired(_finding(ai_made="clear"))
    assert _ask(service, data=make_image(**TOOL_SHAPED))[0]["flags"] == ["ai_made", SHAPE_FLAG]


# --- inside an ingest --------------------------------------------------------


def _ingest(service, colour=(70, 130, 180), **size):
    return asyncio.run(service.ingest_image(
        make_image(colour=colour, **size), "image/png",
        metadata={"source_url": "https://x.test/visit.png"},
    ))


@pytest.mark.parametrize("probe_first", [True, False])
def test_an_ingest_asks_once_and_carries_the_answer_and_the_bill(wired, monkeypatch, probe_first):
    service, client, store = wired(_finding(ai_made="clear"))
    monkeypatch.setattr(service.settings, "ingest_probe_before_gate", probe_first)
    result = _ingest(service)
    assert result.status == "success"
    assert client.calls == 1 and len(store.saved) == 1
    assert result.tamper.flagged and result.tamper.flags == ["ai_made"]
    assert result.tamper.labels == ["AI-made or pasted in"]
    assert result.usage.tamper_input_tokens == 1600
    assert result.usage.cost_usd > 0


@pytest.mark.parametrize("probe_first", [True, False])
def test_as_shipped_an_ingest_flags_a_tool_shaped_photograph_and_spends_nothing_on_it(
        wired, monkeypatch, probe_first):
    service, client, store = wired(ask=False)
    monkeypatch.setattr(service.settings, "ingest_probe_before_gate", probe_first)
    result = _ingest(service, **TOOL_SHAPED)
    assert result.status == "success"
    assert client.calls == 0 and len(store.saved) == 1
    assert result.tamper.flags == [SHAPE_FLAG]
    assert result.usage.tamper_input_tokens == 0


def test_as_shipped_an_ordinary_photograph_carries_no_tamper_finding(wired):
    service, client, store = wired(ask=False)
    result = _ingest(service, **CAMERA_SHAPED)
    assert result.status == "success" and result.tamper is None
    assert client.calls == 0 and store.saved == []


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
def test_a_photograph_the_door_refuses_is_never_checked(wired, monkeypatch, probe_first):
    service, client, store = wired(_finding(ai_made="clear"))
    refusing = FakeIntakeClient(fields=answer(shows_construction=False))
    monkeypatch.setattr("app.core.intake_gate.get_intake_client", lambda: refusing)
    monkeypatch.setattr(service.settings, "intake_gate_ingest", True)
    monkeypatch.setattr(service.settings, "intake_log_enabled", False)
    monkeypatch.setattr(service.settings, "intake_local_gate", False)
    monkeypatch.setattr(service.settings, "ingest_probe_before_gate", probe_first)
    result = _ingest(service, **TOOL_SHAPED)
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
    flagged = normalise(to_row("img_1", _finding(ai_made="clear"), None))
    said = _worker(monkeypatch, _Rows(flagged))._tampered("img_1")
    assert said.startswith("AI-made or pasted in")
    assert "the scaffolding melts into the wall" in said


def test_the_worker_reads_a_shape_finding_in_words(monkeypatch):
    shaped = normalise(to_row("img_1", TamperFinding(asked=False, shape="864x1184 (Gemini)"), None))
    said = _worker(monkeypatch, _Rows(shaped))._tampered("img_1")
    assert said.startswith("AI tool picture shape")
    assert "864x1184" in said


def test_the_worker_says_nothing_for_a_clean_or_unasked_photograph(monkeypatch):
    clean = normalise(to_row("img_1", _finding(), None))
    assert _worker(monkeypatch, _Rows(clean))._tampered("img_1") == ""
    assert _worker(monkeypatch, _Rows(None))._tampered("img_1") == ""


def test_the_worker_never_stops_for_the_lookup(monkeypatch):
    flagged = normalise(to_row("img_1", _finding(ai_made="clear"), None))
    assert _worker(monkeypatch, _Rows(error=RuntimeError("db down")))._tampered("img_1") == ""
    assert _worker(monkeypatch, _Rows(flagged), enabled=False)._tampered("img_1") == ""
    assert _worker(monkeypatch, _Rows(flagged), database=False)._tampered("img_1") == ""
