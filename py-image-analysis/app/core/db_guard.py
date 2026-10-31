"""One rule for both connection layers: pytest never reaches a live target.

`tests/conftest.py` sets `UZI_TEST_SUITE=1` before anything reads the settings.
From then on a connection to a database or schema whose name does not end in
`_test` is refused before the driver is called, so a test that builds a database
object from `.env` fails loudly instead of writing to the live stage tables.
"""
import os
from typing import Optional

TEST_SUFFIX = "_test"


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
