"""The one decision in this pipeline a person can enter after the fact.

The intake gate refuses a photograph in arithmetic plus a third of a cent of
model time, and the party who was actually at the site never gets a say.
`image_intake_challenges` is that say. What is worth pinning is not the CRUD but
the four rules that keep it honest, because each is a way the table could
quietly become something else:

  * **a challenge does not rewrite the verdict.** The refusal is the evidence a
    re-fit reads -- 61% of them are one policy rule, and the disputed ones are
    the only list that rule can be corrected against -- so letting the challenged
    party edit it would make the log a record of what people wanted rather than
    of what happened;
  * **but it does now release the photograph.** This is the half that reversed.
    The table used to record an objection beside the verdict and stop there, and
    a field executive who was right about a foundation still had nothing in the
    corpus to show for it. `released` and `released_at` are a SECOND pair of
    columns rather than an edit to the first, which is what lets both facts be
    true at once: the gate refused this photograph, and a person put it through
    anyway. `app/core/intake_reuse.released_for` is what reads the pair back, and
    the objection is what the ingest is charged to;
  * NULL is not false. Nobody having objected is a different state from an
    objection withdrawn, and only the second is a decision. The same three states
    again on `released`, one column over;
  * a challenge without a sentence is a button press, and a button press cannot
    correct a rule -- so the reason is required.
"""
import pytest

from tests.conftest import _NoDecorations

from app.core.intake_challenge import (
    CREATE_TABLE_SQL,
    TABLE,
    IntakeChallengeStore,
    normalise,
    to_row,
)


@pytest.fixture()
def challenges(record_tables):
    """A store bound to the TEST database, emptied before each test.

    Given the handle explicitly rather than by patching `get_record_db`, for the
    reason `tests/test_comparison_api.py::wired` gives: the module imports that
    function at import time, so patching it leaves this store's own binding
    pointing at whatever `RECORD_DB_HOST` names.

    **The schema comes up through the store's own `db` property, not through
    `ensure_table` directly**, and that is the whole point rather than a detail.
    `ensure_table` runs `CREATE TABLE IF NOT EXISTS` and cannot reshape a table
    that is already there -- and in a test database that has run this suite
    before, `image_intake_challenges` IS already there, from before `released`
    and `released_at` existed. Calling it directly therefore skips
    `_ensure_columns`, leaves the two columns off, and then fails inside
    `ensure_table` on the `CREATE INDEX ... (released)` at the end of
    `CREATE_TABLE_SQL` -- which is exactly the failure a deployment would hit,
    reported here as a broken fixture rather than as the bug it is.

    Going through the property runs the migration and then the create, in that
    order, which is the order production uses and the only one that works on a
    table that predates the columns.
    """
    store = IntakeChallengeStore(record_tables)
    store.db  # noqa: B018 -- _ensure_columns then ensure_table, in that order
    record_tables.execute(f"DELETE FROM {TABLE}")
    yield store
    record_tables.execute(f"DELETE FROM {TABLE}")


# --- the shape of one row -------------------------------------------------------


def test_a_reason_is_kept_whole_and_a_name_is_trimmed():
    row = to_row({
        "intake_id": "a" * 64,
        "challenged": True,
        "challenger": "  field   executive  ",
        "reason": "The whole plot is in the frame; there is no building yet to be whole.",
    })
    assert row["challenger"] == "field executive"
    assert row["reason"].startswith("The whole plot is in the frame")
    assert row["challenged"] == 1
    assert row["decided_at"]


def test_nobody_having_objected_is_not_a_no():
    """Three-state, like every decision column in this service. A screen drawing
    an em dash for one and a cross for the other shows two different things."""
    assert normalise({"intake_id": "x", "challenged": None})["challenged"] is None
    assert normalise({"intake_id": "x", "challenged": 0})["challenged"] is False
    assert normalise({"intake_id": "x", "challenged": 1})["challenged"] is True


def test_an_objection_needs_an_intake_id():
    with pytest.raises(ValueError, match="intake_id"):
        IntakeChallengeStore(None).put({"reason": "no id on this one"})


# --- against the database -------------------------------------------------------


def test_one_objection_round_trips(challenges):
    key = "b" * 64
    challenges.put({
        "intake_id": key,
        "challenged": True,
        "challenger": "soumya",
        "reason": "Foundation stage. The gate asked for a whole building that does not exist.",
    })
    back = challenges.get(key)
    assert back["challenged"] is True
    assert back["challenger"] == "soumya"
    assert "Foundation stage" in back["reason"]


def test_objecting_twice_replaces_rather_than_stacks(challenges):
    """One check, one objection. A second sentence is the objector correcting
    themselves, not a second dispute."""
    key = "c" * 64
    challenges.put({"intake_id": key, "challenged": True, "reason": "first go"})
    challenges.put({"intake_id": key, "challenged": True, "reason": "second, clearer go"})
    assert challenges.count() == 1
    assert challenges.get(key)["reason"] == "second, clearer go"


def test_withdrawing_removes_the_row_rather_than_setting_it_false(challenges):
    """Back to nobody having said anything -- which is the absence of a row, not
    a false in one. Withdrawing and disagreeing are different facts."""
    key = "d" * 64
    challenges.put({"intake_id": key, "challenged": True, "reason": "objecting"})
    assert challenges.delete(key) is True
    assert challenges.get(key) is None
    assert challenges.delete(key) is False


def test_the_queue_is_what_the_table_exists_for(challenges):
    """The list the rules should be re-fitted against: refusals somebody at the
    site says are wrong."""
    for i in range(3):
        challenges.put({
            "intake_id": f"{i}" * 64,
            "challenged": True,
            "reason": f"objection {i}",
        })
    challenges.put({"intake_id": "9" * 64, "challenged": False, "reason": "withdrawn"})

    queue = challenges.open_challenges(limit=10)
    assert len(queue) == 3, "a withdrawn objection is not in the queue"
    assert challenges.count(True) == 3
    assert challenges.count() == 4, "the withdrawn row is still on the table"


def test_many_checks_are_read_in_one_query(challenges):
    """What the Turned away screen needs: a page of refusals each carrying its
    objection, without a round trip per row."""
    keys = [f"{c}" * 64 for c in "efg"]
    for key in keys:
        challenges.put({"intake_id": key, "challenged": True, "reason": "objecting"})

    found = challenges.for_ids(keys + ["h" * 64])
    assert set(found) == set(keys), "an id with no objection is absent, not null"
    assert all(one["challenged"] for one in found.values())
    assert challenges.for_ids([]) == {}


def test_a_short_id_is_found_although_the_column_pads_it(challenges):
    """`intake_id` is CHAR(64): PostgreSQL hands a shorter id back blank-padded,
    and a key with sixty spaces on it matches nobody's lookup."""
    challenges.put({"intake_id": "intake-1", "challenged": True, "challenger": "ravi"})

    found = challenges.for_ids(["intake-1", " intake-1 "])
    assert list(found) == ["intake-1"]
    assert found["intake-1"]["intake_id"] == "intake-1"
    assert found["intake-1"]["challenger"] == "ravi"


# --- the release, which is the half of this table that reversed -----------------
#
# The objection used to be the end of the story. Now it is what puts the
# photograph into `image_ingest_queue` for the one sequential worker to embed,
# and `released` / `released_at` are the record that it did. What is pinned here
# is that the two facts stay apart: the refusal is still on the intake row
# exactly as the gate wrote it, and the release is a separate decision, taken
# later, by a person, at a stated moment.

# A release stamped by hand, so that "the timestamp did not move" is a real
# assertion rather than two `datetime.now()` calls landing in the same second --
# which, at this table's one-second resolution, they always would.
RELEASED_ON = "2026-01-01 09:00:00"


def _released(challenges, record_tables, key, reason="the plot is the whole of it"):
    """One objection, released, with the moment of the release pinned."""
    challenges.put({"intake_id": key, "challenged": True, "challenger": "ravi.k",
                    "reason": reason})
    assert challenges.release(key) is not None
    record_tables.execute(
        f"UPDATE {TABLE} SET released_at = %s WHERE intake_id = %s", (RELEASED_ON, key)
    )
    return challenges.get(key)


def test_releasing_records_that_it_went_through_and_when(challenges):
    """Two columns, because "let it through" and "when" are both auditable.

    A row saying a photograph went into the corpus but not when is a hole in the
    trail: the ingest is $0.002828 the gate had declined to spend, and the only
    way to price what the objections cost is to be able to put each release
    beside the run it happened in. The objection itself is untouched by the
    release -- same sentence, same name, same `challenged` -- because the two are
    separate decisions and the second does not restate the first.
    """
    key = "1" * 64
    challenges.put({"intake_id": key, "challenged": True, "challenger": "ravi.k",
                    "reason": "Foundation stage. There is no whole building yet."})
    assert challenges.get(key)["released"] is None, "filing is not releasing"

    released = challenges.release(key)
    assert released is not None, "the row is read back, not a rowcount"
    assert released["released"] is True
    assert released["released_at"], "and it says when"
    assert released["challenged"] is True
    assert released["challenger"] == "ravi.k"
    assert "Foundation stage" in released["reason"]


def test_a_release_cannot_exist_without_an_objection(challenges):
    """None, and no row invented -- which is the whole reason it is not an upsert.

    A bare `released = 1` with no sentence and no name against it would be a
    refused photograph pushed into the corpus by nobody, for no stated reason:
    precisely the thing the objection exists to supply, and precisely the row a
    re-fit of the intake rules would have to throw away. So the caller files the
    objection first, and None means there is nothing here to release.
    """
    assert challenges.release("2" * 64) is None
    assert challenges.get("2" * 64) is None
    assert challenges.count() == 0
    assert challenges.release("") is None


def test_rewording_an_objection_does_not_un_release_its_photograph(challenges,
                                                                   record_tables):
    """**The rule a plain upsert breaks, and the reason `released` COALESCEs.**

    An objection is replaced rather than stacked -- a second sentence is the
    objector correcting themselves -- and `put` says nothing about the release
    because a person rewording their reason is not making a second decision about
    the photograph. A flat `released = EXCLUDED.released` would write that silence
    over the record, and the photograph would then be in the corpus, already
    embedded, with the table saying nothing had ever let it through. That is
    unrecoverable by looking: the row would be indistinguishable from an
    objection nobody has acted on.

    The timestamp is pinned by hand above, so this asserts the release was left
    alone rather than merely re-stamped a second later.
    """
    key = "3" * 64
    _released(challenges, record_tables, key, reason="first go")

    challenges.put({"intake_id": key, "challenged": True, "reason": "second, clearer go"})

    after = challenges.get(key)
    assert after["reason"] == "second, clearer go", "the reword landed"
    assert after["released"] is True, "and it did not un-release the photograph"
    assert after["released_at"] == RELEASED_ON, "nor move the moment it happened"
    assert challenges.count() == 1


def test_declining_to_release_is_a_decision_and_the_moment_stands(challenges,
                                                                  record_tables):
    """False is not None here either, and the timestamp is not unsaid.

    Three states, like `challenged` one column over: NULL is nobody having
    looked, 1 is the photograph put through, 0 is somebody looking and declining.
    Setting it back to 0 deliberately leaves `released_at` where it is, because
    the photograph really did go through at that moment and the worker really did
    embed it -- unsaying the timestamp would be rewriting history to match a
    later opinion. `released = 0` beside a populated `released_at` reads exactly
    right: it went through then, and it should not go again.
    """
    key = "4" * 64
    _released(challenges, record_tables, key)

    declined = challenges.release(key, released=False)
    assert declined["released"] is False
    assert declined["released_at"] == RELEASED_ON, "the ingest still happened"

    assert challenges.count(released=True) == 0
    assert challenges.count(released=False) == 1
    # And the row nobody has decided about is counted by neither, which is what
    # makes a number on a screen mean one thing.
    challenges.put({"intake_id": "5" * 64, "challenged": True, "reason": "not looked at"})
    assert challenges.count(released=True) == 0
    assert challenges.count(released=False) == 1
    assert challenges.count() == 2


def test_the_released_list_is_what_the_objections_actually_cost(challenges,
                                                               record_tables):
    """The audit view: which refusals a person overrode, and therefore paid for.

    Only `released = 1`. A NULL is nobody having decided and a 0 is somebody
    deciding against, and neither belongs in a list of photographs that went into
    the corpus. This is emphatically not the drain order -- `image_ingest_queue`
    is worked oldest-first by one sequential worker -- and reading it as one would
    have somebody chasing a release look at the wrong table entirely.
    """
    released_key = "6" * 64
    _released(challenges, record_tables, released_key)
    challenges.put({"intake_id": "7" * 64, "challenged": True, "reason": "filed only"})
    challenges.release("8" * 64)  # nothing to release; must not appear

    assert challenges.released_ids(limit=10) == [released_key]


def test_withdrawing_an_objection_takes_its_release_with_it(challenges, record_tables):
    """Nobody is objecting, so nothing is left that released the photograph.

    What it cannot take back is the ingest. If the worker has already drained the
    queue row the vector is in the corpus and stays there -- withdrawing is a
    statement about the objection, not an undo of $0.002828 -- and the honest
    shape for that is the absence of a row rather than a row saying the release
    was cancelled, which would read as a photograph pulled back out.
    """
    key = "a" * 64
    _released(challenges, record_tables, key)
    assert challenges.released_ids(limit=10) == [key]

    assert challenges.delete(key) is True
    assert challenges.get(key) is None
    assert challenges.released_ids(limit=10) == []
    assert challenges.count(released=True) == 0


# --- through the API ------------------------------------------------------------


def _seed_check(store, *, intake_id="a" * 64, verdict="reupload"):
    """One refusal written straight to the table, without running the gate.

    Route tests need a row to object to, and the row has to be one THIS test put
    there. Reading `/api/v1/intake?limit=1` and objecting to whatever came back
    was the first shape of these tests, and it is two bugs: it skips itself on an
    empty database, so the assertions below never run in CI, and where it does
    find a row it files an objection against a real photograph in whatever
    `RECORD_DB_NAME` points at.

    Mirrors `tests/test_intake.py::_stored`. Text columns default to '' and
    numeric ones to NULL, because PostgreSQL refuses '' for a DOUBLE PRECISION
    and a row of empty strings is not what the writer produces anyway.
    """
    from app.core.intake_record import (
        INTAKE_COLUMNS, _BOOL_COLUMNS, _FLOAT_COLUMNS, _INT_COLUMNS,
    )

    numeric = set(_BOOL_COLUMNS) | set(_FLOAT_COLUMNS) | set(_INT_COLUMNS) | {"checked_at"}
    row = {column: (None if column in numeric else "") for column in INTAKE_COLUMNS}
    row.update({
        "intake_id": intake_id,
        "image_id": "img-challenge-1",
        "checked_at": "2026-08-28 10:00:00",
        "verdict": verdict,
        "status": "ok",
        "stage": "model",
        "primary_reason": "building_incomplete",
        "reasons": "building_incomplete",
        "reupload_required": 1 if verdict == "reupload" else 0,
    })
    store.put(row)
    return intake_id


@pytest.fixture()
def wired(client, intake_records, monkeypatch, challenges):
    """The routes, pointed at the TEST intake log rather than the live one.

    `no_live_clients` blocks `intake.get_intake_record_store` on purpose:
    `RECORD_DB_NAME` is the live database on a developer's machine and this
    endpoint swallows a failed write, so an unwired route test would file rows
    into production and still pass. Pointing it at the test store is what that
    guard asks for -- it is not being switched off.
    """
    import app.api.v1.endpoints.intake as module

    monkeypatch.setattr(module, "get_intake_record_store", lambda: intake_records)
    # The objection store is the SUBJECT here, so it gets the real thing on the
    # test database rather than a double -- `challenges` is already bound to
    # `record_tables` and emptied around each test.
    monkeypatch.setattr(module, "get_intake_challenge_store", lambda: challenges)
    # The other three decorations are not the subject and are blocked by
    # `no_live_clients`. Quietened rather than wired: the release path calls the
    # queue and the cursor, and a test about whether an objection is RECORDED
    # should not also be asserting what the drainer did with it.
    for name in ("get_ingest_queue_store", "get_pipeline_store", "get_review_store",
                 "get_url_record_store"):
        if hasattr(module, name):
            monkeypatch.setattr(module, name, lambda: _NoDecorations())
    return client, intake_records


def test_the_verdict_is_not_touched_by_an_objection(wired, challenges):
    """**The rule this whole table rests on.** A challenge is recorded beside the
    refusal, never over it: the stored verdict is what the pipeline actually did,
    and it is the evidence `scripts/refit_intake_framing.py` reads. If objecting
    rewrote it, the log would become a record of what people wanted."""
    client, intake_records = wired
    intake_id = _seed_check(intake_records)

    listed = client.get("/api/v1/intake?limit=1").json()
    assert listed["checks"], "the seeded row should be listed"
    check = listed["checks"][0]
    assert check["intake_id"] == intake_id
    before = check["verdict"]
    assert before == "reupload"

    answer = client.post(
        f"/api/v1/intake/{check['intake_id']}/challenge",
        data={"reason": "The plot is in the frame", "challenger": "a field executive"},
    )
    assert answer.status_code == 200
    body = answer.json()
    assert body["challenged"] is True
    assert body["verdict"] == before, "objecting must not change the verdict"

    stored = intake_records.get(check["intake_id"])
    assert stored["verdict"] == before, "and must not change it on the row either"

    client.delete(f"/api/v1/intake/{check['intake_id']}/challenge")


def test_an_objection_with_no_sentence_is_refused(wired, challenges):
    """A button press cannot correct a rule."""
    client, intake_records = wired
    intake_id = _seed_check(intake_records)

    answer = client.post(
        f"/api/v1/intake/{intake_id}/challenge",
        data={"reason": "   "},
    )
    assert answer.status_code == 400
    assert "reason" in answer.json()["detail"].lower()


def test_objecting_to_a_check_that_does_not_exist_is_a_404(wired, challenges):
    """A 404 for the id and not a 500 for the lookup.

    Wired to the test log like every other route test here even though the row is
    meant to be absent: unwired, this would reach the LIVE intake log to discover
    that, and would then be asserting a 404 about production data.
    """
    client, _ = wired
    answer = client.post(
        f"/api/v1/intake/{'z' * 64}/challenge", data={"reason": "no such check"}
    )
    assert answer.status_code == 404


def test_withdrawing_something_nobody_objected_to_is_a_404(wired, challenges):
    """Unchallenged is the ABSENCE of a row, so there is nothing to delete.

    Distinct from withdrawing a real objection, which is tested above -- this is
    the case where the caller is wrong about there being one.
    """
    client, _ = wired
    answer = client.delete(f"/api/v1/intake/{'y' * 64}/challenge")
    assert answer.status_code == 404


# --- a challenge becomes a job ----------------------------------------------------


def _challenge_wired(wired, record_tables, monkeypatch, *, source_url, described):
    """The challenge route with the job store and the scene log on the test database."""
    import app.api.v1.endpoints.intake as module
    from app.core.intake_record import TABLE as INTAKE_TABLE
    from app.core.job_store import JobStore
    from app.core.scene_record import SceneRecordStore

    jobs = JobStore(record_tables)
    scenes = SceneRecordStore(record_tables)
    monkeypatch.setattr(module, "get_job_store", lambda: jobs)
    monkeypatch.setattr(module, "get_scene_record_store", lambda: scenes)
    client, intake_records = wired
    intake_id = _seed_check(intake_records)
    record_tables.execute(
        f"UPDATE {INTAKE_TABLE} SET source_url = %s, dh_id = %s, dealer_id = %s, "
        f"post_user = %s WHERE intake_id = %s",
        (source_url, 4242, "D-9001", "ravi.k", intake_id),
    )
    if described:
        scenes.put({"image_id": "img-challenge-1"})
    return client, jobs, intake_id


def test_a_challenge_becomes_a_verdict_job(wired, record_tables, monkeypatch):
    """A photo already described goes straight to the verdict step, as a challenge."""
    client, jobs, intake_id = _challenge_wired(
        wired, record_tables, monkeypatch,
        source_url="https://example.invalid/challenged.jpg", described=True)

    answer = client.post(f"/api/v1/intake/{intake_id}/challenge",
                         data={"reason": "The plot is in the frame", "challenger": "ravi.k"})

    assert answer.status_code == 200
    rows = record_tables.select("SELECT * FROM pipeline_jobs", [])
    assert len(rows) == 1
    job = rows[0]
    assert job["step"] == "verdict"
    assert job["subject"] == "dh:4242"
    assert job["image_id"] == "img-challenge-1"
    assert job["source_url"] == "https://example.invalid/challenged.jpg"
    assert job["dealer_id"] == "D-9001"
    assert job["post_user"] == "ravi.k"
    meta = jobs.pending_for("verdict", "dh:4242")["meta"]
    assert meta == {"released_by": "challenge", "intake_id": intake_id}


def test_a_released_link_is_pointed_back_at_its_photo(wired, record_tables, monkeypatch):
    """The door logged the link refused with no image. Without the relink nothing
    that looks up by link finds the photo: not the pairs, not the circle's
    reference, not the stage gate."""
    import app.api.v1.endpoints.intake as module
    from app.core.url_record import UrlRecordStore

    link = "https://example.invalid/challenged.jpg"
    urls = UrlRecordStore(record_tables)
    client, _jobs, intake_id = _challenge_wired(
        wired, record_tables, monkeypatch, source_url=link, described=True)
    monkeypatch.setattr(module, "get_url_record_store", lambda: urls)
    urls.put({"source_url": link, "image_id": "", "status": "refused"})
    record_tables.execute("DELETE FROM image_vectors WHERE doc_id = %s", ("img-challenge-1",))
    record_tables.execute(
        "INSERT INTO image_vectors (namespace, doc_id, dimension, embedding) "
        "VALUES ('', %s, 1, %s)", ("img-challenge-1", b"\x00\x00\x80?"))
    try:
        answer = client.post(f"/api/v1/intake/{intake_id}/challenge",
                             data={"reason": "The plot is in the frame", "challenger": "ravi.k"})
        assert answer.status_code == 200
        assert urls.get(link)["image_id"] == "img-challenge-1"
    finally:
        record_tables.execute("DELETE FROM image_vectors WHERE doc_id = %s", ("img-challenge-1",))


def test_a_released_crm_photo_keeps_where_and_when_its_visit_was(
        wired, record_tables, monkeypatch):
    """The verdict draws its circle from the job's position, so the release copies
    it off the visit's own intake job; the intake row's visit date wins."""
    from app.core.intake_record import TABLE as INTAKE_TABLE

    link = "https://example.invalid/challenged.jpg"
    client, jobs, intake_id = _challenge_wired(
        wired, record_tables, monkeypatch, source_url=link, described=True)
    fed = jobs.add("intake", subject="dh:4242", dh_id=4242, source_url=link,
                   meta={"visit_date": "2026-10-01", "latitude": 22.5726,
                         "longitude": 88.3639, "location": "Kolkata", "source": "crm"})
    jobs.claim("intake")
    jobs.finish(fed["job_id"])
    record_tables.execute(f"UPDATE {INTAKE_TABLE} SET visit_date = %s WHERE intake_id = %s",
                          ("2026-10-02", intake_id))

    answer = client.post(f"/api/v1/intake/{intake_id}/challenge",
                         data={"reason": "The plot is in the frame", "challenger": "ravi.k"})

    assert answer.status_code == 200
    assert jobs.pending_for("verdict", "dh:4242")["meta"] == {
        "released_by": "challenge", "intake_id": intake_id, "visit_date": "2026-10-02",
        "latitude": 22.5726, "longitude": 88.3639, "location": "Kolkata",
    }


def test_a_challenge_of_an_undescribed_photo_becomes_an_intake_job(
        wired, record_tables, monkeypatch):
    """Never described, so it is described first; judging it now would be blind."""
    client, jobs, intake_id = _challenge_wired(
        wired, record_tables, monkeypatch,
        source_url="https://example.invalid/challenged.jpg", described=False)

    answer = client.post(f"/api/v1/intake/{intake_id}/challenge",
                         data={"reason": "The plot is in the frame", "challenger": "ravi.k"})

    assert answer.status_code == 200
    rows = record_tables.select("SELECT step, subject FROM pipeline_jobs", [])
    assert [(row["step"], row["subject"]) for row in rows] == [("intake", "dh:4242")]
    meta = jobs.pending_for("intake", "dh:4242")["meta"]
    assert meta == {"door_answered": True, "released_by": "challenge", "intake_id": intake_id,
                    "expected_content_id": "img-challenge-1"}


def test_a_challenge_of_an_undescribed_photo_with_no_link_is_not_released(
        wired, record_tables, monkeypatch):
    """Nothing to fetch and nothing described: no job that can only fail."""
    client, jobs, intake_id = _challenge_wired(
        wired, record_tables, monkeypatch, source_url="", described=False)

    answer = client.post(f"/api/v1/intake/{intake_id}/challenge",
                         data={"reason": "The plot is in the frame", "challenger": "ravi.k"})

    assert answer.status_code == 200
    assert record_tables.select("SELECT * FROM pipeline_jobs", []) == []


def test_withdrawing_a_challenge_cancels_the_job_it_released(
        wired, record_tables, monkeypatch):
    """The release went onto the step queues, so the withdrawal takes it off them;
    a withdrawn objection must not still be judged and paid for. Only the job the
    objection added goes. The visit's own intake job stays."""
    link = "https://example.invalid/challenged.jpg"
    client, jobs, intake_id = _challenge_wired(
        wired, record_tables, monkeypatch, source_url=link, described=True)
    own = jobs.add("intake", subject="dh:4242", dh_id=4242, source_url=link,
                   meta={"source": "crm"})
    client.post(f"/api/v1/intake/{intake_id}/challenge",
                data={"reason": "The plot is in the frame", "challenger": "ravi.k"})
    assert jobs.pending_for("verdict", "dh:4242") is not None

    answer = client.delete(f"/api/v1/intake/{intake_id}/challenge")

    assert answer.status_code == 200
    body = answer.json()
    assert body["dequeued"] is True
    assert body["queue_state"] == "waiting"
    assert "Nothing was queued" not in body["message"]
    assert jobs.pending_for("verdict", "dh:4242") is None
    assert jobs.get(own["job_id"])["state"] == "waiting", "not the objection's job"


def test_a_released_job_already_running_is_not_called_back(
        wired, record_tables, monkeypatch):
    """A worker holding the job would finish into nothing, so the job stays and
    the answer says so rather than claiming a withdrawal that did not happen."""
    client, jobs, intake_id = _challenge_wired(
        wired, record_tables, monkeypatch,
        source_url="https://example.invalid/challenged.jpg", described=True)
    client.post(f"/api/v1/intake/{intake_id}/challenge",
                data={"reason": "The plot is in the frame", "challenger": "ravi.k"})
    running = jobs.claim("verdict")

    answer = client.delete(f"/api/v1/intake/{intake_id}/challenge")

    assert answer.status_code == 200
    body = answer.json()
    assert body["dequeued"] is False
    assert body["queue_state"] == "running"
    assert "cannot be called back" in body["message"]
    assert jobs.get(running["job_id"])["state"] == "running"


def test_a_challenge_to_a_free_local_refusal_is_recorded_and_not_released(wired, record_tables, monkeypatch):
    """A photo the free local check refused (a black frame) has nothing to judge:
    the objection is kept, nothing is queued. The stage run on 2026-10-30 found a
    black frame released, judged and put in front of head office."""
    from app.core.intake_record import TABLE as INTAKE_TABLE

    client, jobs, intake_id = _challenge_wired(
        wired, record_tables, monkeypatch,
        source_url="https://example.invalid/black.jpg", described=True)
    record_tables.execute(
        f"UPDATE {INTAKE_TABLE} SET stage = 'local', reasons = 'unreadable', "
        "primary_reason = 'unreadable' WHERE intake_id = %s", (intake_id,))

    answer = client.post(f"/api/v1/intake/{intake_id}/challenge",
                         data={"reason": "The camera was covered", "challenger": "ravi.k"})

    assert answer.status_code == 200
    assert answer.json()["challenged"] is True
    assert answer.json()["released"] is False
    assert record_tables.select("SELECT * FROM pipeline_jobs", []) == []
