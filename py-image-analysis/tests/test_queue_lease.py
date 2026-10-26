"""Which API process works the step queues: the newest, and only that one.

A rolling deploy starts the new task before it stops the old one, and on stage on
2026-10-26 the old task kept claiming through its whole drain: two verdicts ran
at once, the old code ran jobs queued after the deploy, and the job it was
stopped in the middle of sat `running` until the fifteen-minute sweep paid for
it again.

Runs on the test schema (`record_tables`).
"""
import pytest

from app.core.queue_lease import TABLE, QueueLease


@pytest.fixture
def lease_for(record_tables):
    QueueLease(db=record_tables).db  # the table, in the test schema
    record_tables.execute(f"DELETE FROM {TABLE}")

    def make(holder):
        return QueueLease(db=record_tables, holder=holder, recheck_s=0)

    yield make
    record_tables.execute(f"DELETE FROM {TABLE}")


def test_the_newest_process_takes_the_queues_and_the_old_one_stands_by(lease_for):
    old, new = lease_for("old task"), lease_for("new task")
    assert old.holds() is True

    assert new.holds() is True, "a process takes the queues the first time it asks"
    assert old.holds() is False
    # And it stays that way while the new one keeps renewing.
    assert new.holds() is True
    assert old.holds() is False


def test_a_lease_whose_row_disappeared_is_taken_again(lease_for, record_tables):
    """Stage, 2026-10-26: the database was rebuilt under a running task, which had
    taken the lease in the old one and then renewed a row that no longer existed.
    Nobody held the queues, and every worker stood by."""
    holder = lease_for("running task")
    assert holder.holds() is True

    record_tables.execute(f"DELETE FROM {TABLE}")

    assert holder.holds() is True


def test_a_holder_that_stopped_renewing_is_taken_over(lease_for, record_tables):
    """A holder that died, or a laptop pointed at stage and closed, must not leave
    the queues unworked."""
    standing_by, gone = lease_for("standing by"), lease_for("gone")
    standing_by.holds()
    gone.holds()
    assert standing_by.holds() is False

    record_tables.execute(f"UPDATE {TABLE} SET renewed_at = now() - interval '5 minutes'")

    assert standing_by.holds() is True
    assert gone.holds() is False
