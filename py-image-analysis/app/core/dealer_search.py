"""Turning what somebody typed into a dealer box into a filter.

Both worklists -- Verdict and Turned away -- carry a dealer box, and both store
only the dealer NUMBER on their rows. The name lives in `dealer_master`, on the
CRM's MySQL, which is a different database from the PostgreSQL these rows are in:
there is no join to be had, so a name has to be resolved to numbers first and the
numbers used as the filter.

**Digits mean a number, letters mean a name, and never both at once.**
`VisitDatabase.dealers_of_type` learned this the hard way and says so in its own
docstring -- a box that tried both returned, for "33", dealers whose number does
not contain 33, because the digits appeared in somebody's name. One field, one
meaning:

    2331          -> every account whose number starts 2331, matched on the row
                     itself, so it works for accounts `dealer_master` has since
                     dropped
    BASANTA       -> resolved against the master, then filtered by the numbers
                     that came back

A name that matches nothing narrows to nothing. That is the honest answer and
not an error: "no account is called that" and "that account has no rows" look the
same on screen, and both are empty.
"""
import logging
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


def _directory():
    """Where names, places and states are read from: our own copy of the CRM's
    accounts (`app.core.crm_directory`), never the CRM itself on a page load.
    A name typed into a dealer box searches the accounts this service has
    seen, which are the only ones any of its rows can be filtered to."""
    from app.core.crm_directory import get_crm_directory

    return get_crm_directory()

__all__ = [
    "STATE_NAMES", "dealers_in_states", "names_for", "places_for", "resolve",
    "state_name", "states_present", "users_for",
]

# `dealer_master.state_id` -> the state it means.
#
# **There is no state table on this connection.** Three tables are readable --
# `dealerhistory`, `dealer_master`, `account_type_tbl` -- and none of them names
# a state, so this had to be derived. It was derived from PIN codes, which are a
# national standard: for each `state_id`, the modal `pin_no` prefix across the
# whole master, at two digits and at three where two were ambiguous.
#
#     state_id 5  -> 84, 82, 85       Bihar
#     state_id 4  -> 81               Jharkhand      (PIN-2 alone cannot split
#                                                     these two; state_id can)
#     state_id 24 -> 263, 248, 249    Uttarakhand    (not UP, which is 23)
#     state_id 8  -> 793, 794         Meghalaya      (79 covers all of the NE,
#     state_id 9  -> 797, 798         Nagaland        so the NE ids needed the
#     state_id 10 -> 795              Manipur         third digit to separate)
#     state_id 11 -> 790, 791, 792    Arunachal Pradesh
#     state_id 13 -> 796              Mizoram
#     state_id 19 -> 799              Tripura
#
# **The label is derived; the FILTER is not.** Filtering is on `state_id`, which
# is filled on 100% of accounts and is exact. A name that is wrong here mislabels
# a dropdown entry; it cannot put the wrong rows behind it.
#
# Ids absent from this table fall back to "State 41" rather than being guessed.
# They are the long tail and they are mostly not states: `state_id` 43 carries
# 1,899 accounts of which 1,722 have a PIN beginning 999, which is not a real
# PIN -- it is test data, and calling it a state would be inventing one.
STATE_NAMES: Dict[int, str] = {
    2: "West Bengal",
    3: "Odisha",
    4: "Jharkhand",
    5: "Bihar",
    6: "Chhattisgarh",
    7: "Assam",
    8: "Meghalaya",
    9: "Nagaland",
    10: "Manipur",
    11: "Arunachal Pradesh",
    13: "Mizoram",
    14: "Andhra Pradesh",
    15: "Telangana",
    16: "Karnataka",
    17: "Tamil Nadu",
    18: "Kerala",
    19: "Tripura",
    22: "Maharashtra",
    23: "Uttar Pradesh",
    24: "Uttarakhand",
    25: "Himachal Pradesh",
    26: "Rajasthan",
    27: "Chandigarh",
    28: "Madhya Pradesh",
    29: "Punjab",
    30: "Haryana",
    31: "Gujarat",
    32: "Delhi",
    33: "Jammu & Kashmir",
    39: "Goa",
}


def state_name(state_id: Any) -> str:
    """The state's name, or `State 41` where this connection cannot say."""
    try:
        number = int(state_id)
    except (TypeError, ValueError):
        return "Unknown"
    return STATE_NAMES.get(number) or f"State {number}"

# What one name search may pull back. It becomes an `IN (...)` on the other
# database, and a single letter typed into the box should not turn into a
# clause naming a quarter of the master.
MAX_MATCHES = 500


def resolve(query: Optional[str]) -> Tuple[Optional[str], Optional[List[str]]]:
    """One typed search as `(dealer_id, dealer_ids)` for a record store's filter.

    Exactly one of the two is ever set:

      * `dealer_id` -- the text was digits. Matched as a prefix on the row, with
        no round trip to the master at all.
      * `dealer_ids` -- the text was a name. The numbers it resolved to, which
        may be an empty list.

    Never raises. A visit database that cannot be reached means a name cannot be
    resolved, and the honest response is to narrow to nothing and log it rather
    than to quietly return every row -- a search box that answers an outage with
    "here is everything" is worse than one that answers with nothing.
    """
    text = str(query or "").strip()
    if not text:
        return None, None
    if text.isdigit():
        return text, None

    try:
        found = _directory().search_dealers(text, limit=MAX_MATCHES)
    except Exception as exc:  # noqa: BLE001 -- a search must not 500
        logger.warning("Could not resolve the dealer name %r: %s", text, exc)
        return None, []
    return None, [str(one["dealer_id"]) for one in found]


def names_for(rows: List[Dict[str, Any]], key: str = "dealer_id") -> Dict[str, str]:
    """The dealer name behind each row of a page, keyed by number.

    One indexed lookup for the whole page rather than one per row. Never raises:
    a screen that could not read the names should print the numbers it already
    has, not fail.
    """
    try:
        return _directory().dealer_names(
            [row.get(key) for row in rows if row.get(key)]
        )
    except Exception as exc:  # noqa: BLE001 -- a label must not fail a list
        logger.debug("Could not read the dealer names: %s", exc)
        return {}


def users_for(rows: List[Dict[str, Any]]) -> Dict[str, str]:
    """Who logged each row's visit, keyed by `intake_id`. Reads the row only.

    **It does not ask the CRM, and that is the point.** `image_intake.post_user`
    was empty on 832 of 1,025 rows -- the ingest paths that had a URL and nothing
    else -- and this helper used to recover them by link on every page load.
    That worked and cost 8 seconds a page: `selfieimage_s3` has no index, so it
    is a scan, and one unresolved row on a page was enough to pay for it.

    `scripts/backfill_intake_identity.py` now writes the field instead, which is
    where a fact belongs. 1,008 of the 1,025 rows carry it. The 17 that do not
    are links `dealerhistory` has no row for; re-running the script is what fills
    any that arrive later, and a row it cannot place shows a dash, which is the
    truthful answer for a photograph uploaded as a file.
    """
    found: Dict[str, str] = {}
    for row in rows:
        intake_id = str(row.get("intake_id") or "")
        user = str(row.get("post_user") or "").strip()
        if intake_id and user:
            found[intake_id] = user
    return found


def places_for(rows: List[Dict[str, Any]], key: str = "dealer_id") -> Dict[str, str]:
    """Where each row's account is REGISTERED, keyed by number.

    `dealerhistory` carries the handset fix taken when the photograph was filed;
    this is the other thing, the address on `dealer_master`. They answer
    different questions and the difference is the point: the visit fix says where
    the phone was, the registered address says where the account claims to be.

    For an IHB OWNER -- the only account kind this service now reads, see
    `MASTER_PROFILE_COLUMNS` -- the registered position is the house being built,
    which is the closest thing either database has to a site address.

    Area, city and pin, in that order, and NOT `location` or `street1`. Measured
    over all 352,240 IHB OWNER accounts:

        pin_no    316,251   89.8%
        area      262,955   74.7%
        city       63,147   17.9%
        location      968    0.3%

    So `location` -- the field whose name promises exactly what is wanted here --
    is filled on three accounts in a thousand and cannot be the answer. `city` is
    kept despite 17.9% because it costs nothing when blank and disambiguates an
    area name when it is there. In practice this line is usually "AREA 846001",
    and for the one account in ten with no area at all it is a bare pin code.

    Never raises. An account with no address at all is absent rather than present
    as an empty string, so the screen draws nothing instead of a blank label.
    """
    try:
        profiles = _directory().dealers(
            [row.get(key) for row in rows if row.get(key)]
        )
    except Exception as exc:  # noqa: BLE001 -- a label must not fail a list
        logger.debug("Could not read the dealer addresses: %s", exc)
        return {}

    places: Dict[str, str] = {}
    for number, profile in profiles.items():
        parts = [
            str(getattr(profile, name, "") or "").strip()
            for name in ("area", "city", "pin_no")
        ]
        line = ", ".join(part for part in parts[:2] if part)
        if parts[2]:
            line = f"{line} {parts[2]}".strip()
        if line:
            places[number] = line
    return places


def _states_of(dealer_ids: List[str]) -> Dict[str, int]:
    """`{dealer number: state_id}` for the accounts given. Empty on any failure."""
    ids = [str(one).strip() for one in dealer_ids if str(one or "").strip()]
    if not ids:
        return {}
    try:
        profiles = _directory().dealers(ids)
    except Exception as exc:  # noqa: BLE001 -- a filter must not 500
        logger.warning("Could not read the dealers' states: %s", exc)
        return {}
    return {
        number: int(profile.state_id)
        for number, profile in profiles.items()
        if profile.state_id not in (None, 0)
    }


def states_present(dealer_ids: List[str]) -> List[Dict[str, Any]]:
    """Which states the given accounts are in, commonest first.

    What the dropdown is built from -- **the states actually represented**, not
    all thirty-six. A list offering Kerala when nothing in the table is in Kerala
    is a list of mostly dead ends, and the count beside each one is what says
    whether picking it is worth the click.
    """
    states = _states_of(dealer_ids)
    counts: Dict[int, int] = {}
    for state_id in states.values():
        counts[state_id] = counts.get(state_id, 0) + 1
    return [
        {"state_id": state_id, "label": state_name(state_id), "dealers": count}
        for state_id, count in sorted(
            counts.items(), key=lambda pair: (-pair[1], state_name(pair[0]))
        )
    ]


def dealers_in_states(dealer_ids: List[str], state_ids: List[int]) -> List[str]:
    """Those of `dealer_ids` registered in any of `state_ids`.

    An empty answer is a real one: it means none of these accounts is in the
    states asked for, and the caller must narrow to nothing rather than fall back
    to everything -- the same rule `resolve` follows for a name that matches no
    account.
    """
    wanted = {int(one) for one in state_ids}
    if not wanted:
        return []
    return sorted(
        number for number, state_id in _states_of(dealer_ids).items() if state_id in wanted
    )
