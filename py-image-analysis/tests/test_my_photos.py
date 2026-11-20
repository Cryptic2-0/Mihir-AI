"""A field executive's submitted photos, in process or answered: `list_for_user`."""
from app.core.intake_photo import IntakePhotoStore
from app.core.my_photos import list_for_user
from tests.test_visit_check import check, done, jobs  # noqa: F401 -- fixtures, used by name
from tests.test_intake_challenge import (  # noqa: F401
    _challenge_wired,
    _seed_check,
    challenges,
    wired,
)

SINCE = "2026-10-01 00:00:00"


def mine(jobs, intakes, user="ravi.k", limit=50):
    return list_for_user(user, SINCE, limit, jobs, intakes, photos=IntakePhotoStore(intakes.db))


def queue(jobs, dh_id, user="ravi.k", source_url="https://crm/p.jpg", meta=None):
    return jobs.add("intake", subject=f"dh:{dh_id}", dh_id=dh_id, post_user=user,
                    source_url=source_url, meta=meta or {})


def test_waiting_job_is_listed_as_checking(jobs, intake_records):
    queue(jobs, 1)
    (item,) = mine(jobs, intake_records)
    assert item["dh_id"] == 1 and item["state"] == "checking" and item["ahead"] == 0
    assert item["intake_id"] is None and item["photo_url"] == "https://crm/p.jpg"
    assert item["reasons"] == []


def test_refused_check_carries_reasons_and_our_photo_url(jobs, intake_records, record_tables):
    key = check(intake_records, record_tables, intake_id="a" * 64, image_id="img-2", dh_id=2)
    record_tables.execute(
        "UPDATE image_intake SET reasons = %s WHERE intake_id = %s", ("blurred", key))
    IntakePhotoStore(record_tables).put(key, _jpeg(), image_id="img-2", mime_type="image/jpeg",
                                 longest_edge=64, keep_original=False)
    (item,) = mine(jobs, intake_records)
    assert item["state"] == "refused" and item["intake_id"] == key
    assert [r["rule"] for r in item["reasons"]] == ["blurred"] and item["reasons"][0]["message"]
    assert item["photo_url"] == f"/api/v1/intake/{key}/photo"
    # image_intake_photos is not emptied between tests; do not leave a thumbnail behind.
    record_tables.execute("DELETE FROM image_intake_photos WHERE intake_id = %s", (key,))


def test_accepted_check_has_no_reasons(jobs, intake_records, record_tables):
    check(intake_records, record_tables, intake_id="b" * 64, image_id="img-3", dh_id=3,
          verdict="accept")
    (item,) = mine(jobs, intake_records)
    assert item["state"] == "accepted" and item["reasons"] == []


def test_other_users_visits_are_not_listed(jobs, intake_records, record_tables):
    queue(jobs, 4, user="someone.else")
    check(intake_records, record_tables, intake_id="c" * 64, image_id="img-5", dh_id=5,
          post_user="someone.else")
    assert mine(jobs, intake_records) == []


def test_visit_with_job_and_check_is_listed_once(jobs, intake_records, record_tables):
    check(intake_records, record_tables, intake_id="d" * 64, image_id="img-6", dh_id=6)
    job = queue(jobs, 6)
    jobs.db.execute("UPDATE pipeline_jobs SET state = 'done', image_id = 'img-6', outcome = 'held' "
                    "WHERE job_id = %s", (job["job_id"],))
    assert [i["dh_id"] for i in mine(jobs, intake_records)] == [6]


def test_empty_user_has_no_items(jobs, intake_records):
    queue(jobs, 7, user="")
    assert mine(jobs, intake_records, user="") == []


def test_challenge_release_job_does_not_duplicate(jobs, intake_records, record_tables):
    check(intake_records, record_tables, intake_id="e" * 64, image_id="img-8", dh_id=8)
    queue(jobs, 8, meta={"released_by": "challenge"})
    items = mine(jobs, intake_records)
    assert [i["dh_id"] for i in items] == [8] and items[0]["state"] == "refused"


def test_url_subject_job_without_dh_id_is_skipped(jobs, intake_records):
    jobs.add("intake", subject="url:https://crm/x.jpg", source_url="https://crm/x.jpg",
             post_user="ravi.k")
    assert mine(jobs, intake_records) == []


def test_failed_job_without_check_is_listed_as_failed(jobs, intake_records):
    job = queue(jobs, 9)
    jobs.db.execute("UPDATE pipeline_jobs SET state = 'failed' WHERE job_id = %s", (job["job_id"],))
    (item,) = mine(jobs, intake_records)
    assert item["state"] == "failed" and item["photo_url"] == "https://crm/p.jpg"


def _jpeg() -> bytes:
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (64, 64), (120, 90, 60)).save(out, "JPEG")
    return out.getvalue()


def _stamp(days_ago=0):
    from datetime import datetime, timedelta

    return (datetime.now() - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")


def test_refiled_visit_is_not_answered_from_the_old_photos_check(jobs, intake_records, record_tables):
    check(intake_records, record_tables, intake_id="f" * 64, image_id="img-A", dh_id=11,
          checked_at=_stamp(1))
    record_tables.execute("UPDATE image_intake SET source_url = %s WHERE intake_id = %s",
                          ("https://crm/a.jpg", "f" * 64))
    job = queue(jobs, 11, source_url="https://crm/b.jpg")
    jobs.db.execute("UPDATE pipeline_jobs SET state = 'done', image_id = 'img-B', "
                    "outcome = 'queued_fraud' WHERE job_id = %s", (job["job_id"],))
    (item,) = mine(jobs, intake_records)
    assert item["state"] == "accepted" and item["intake_id"] is None
    assert item["photo_url"] == "https://crm/b.jpg" and item["reasons"] == []


def test_list_is_newest_first_and_limit_keeps_the_newest(jobs, intake_records, record_tables):
    for dh_id in (101, 102):
        job = queue(jobs, dh_id)
        jobs.db.execute("UPDATE pipeline_jobs SET queued_at = %s WHERE job_id = %s",
                        (_stamp(5), job["job_id"]))
    check(intake_records, record_tables, intake_id="9" * 64, image_id="img-n", dh_id=103,
          checked_at=_stamp(0))
    assert [i["dh_id"] for i in mine(jobs, intake_records, limit=2)] == [103, 102]


def test_reused_check_does_not_hand_over_another_visits_link(jobs, intake_records, record_tables):
    check(intake_records, record_tables, intake_id="8" * 64, image_id="img-X", dh_id=20,
          checked_at=_stamp(1))
    record_tables.execute("UPDATE image_intake SET source_url = %s WHERE intake_id = %s",
                          ("https://crm/20.jpg", "8" * 64))
    job = queue(jobs, 21, source_url="https://crm/21.jpg")
    jobs.db.execute("UPDATE pipeline_jobs SET state = 'done', image_id = 'img-X', "
                    "outcome = 'held' WHERE job_id = %s", (job["job_id"],))
    (item,) = [i for i in mine(jobs, intake_records) if i["dh_id"] == 21]
    assert item["photo_url"] == "https://crm/21.jpg"


def test_every_item_has_the_reupload_block(jobs, intake_records, record_tables):
    check(intake_records, record_tables, intake_id="7" * 64, image_id="img-r", dh_id=30,
          checked_at=_stamp(0))
    (item,) = mine(jobs, intake_records)
    assert set(item["reupload"]) == {"is_reupload", "used", "max", "remaining", "deadline", "allowed"}
    assert item["state"] == "refused" and item["reupload"]["allowed"] is True
