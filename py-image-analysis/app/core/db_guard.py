"""One rule for both connection layers: pytest never reaches a live target.

`tests/conftest.py` sets `UZI_TEST_SUITE=1` before anything reads the settings.
From then on a connection to a database or schema whose name does not end in
`_test` is refused before the driver is called, so a test that builds a database
object from `.env` fails loudly instead of writing to the live stage tables.
"""
import os
from typing import Optional

TEST_SUFFIX = "_test"


class LiveTargetRefused:
    """Marks a database error raised because the suite met a live target.

    Mixed into the three database error classes at the places that raise a
    refusal (`RecordTargetRefused` and its two twins). The HTTP layer maps a
    database error to a quiet 502, which is right for an outage and wrong for this:
    a route test that reached a live database would pass green on the 502 while the
    guard was refusing it. `app/api/errors.py` lets this one through, so the test
    fails loudly. It only exists under pytest -- the guard returns None otherwise --
    so no request in production ever carries it.
    """


def crm_refusal() -> Optional[str]:
    """A refusal message for any CRM MySQL connect under the suite, else None.

    The CRM has no test database and the app writes decoy visits into it, so
    under pytest every real connect is refused. Tests that need a visit database
    replace `_connect` on the instance or use a fake.
    """
    if os.environ.get("UZI_TEST_SUITE") != "1":
        return None
    return (
        "refusing to connect to the CRM MySQL under pytest: there is no test CRM, "
        "so every real connect is a live target"
    )


def live_target_refusal(database: str, schema: str) -> Optional[str]:
    """A refusal message when the suite would connect to a live target, else None."""
    if os.environ.get("UZI_TEST_SUITE") != "1":
        return None
    if (database or "").endswith(TEST_SUFFIX) or (schema or "").endswith(TEST_SUFFIX):
        return None
    return (
        f"refusing to connect to database {database!r} (schema {schema or 'default'!r}) "
        f"under pytest: neither name ends in {TEST_SUFFIX!r}, so it is a live target"
    )
