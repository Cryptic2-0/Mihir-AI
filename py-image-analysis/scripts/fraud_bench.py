"""The fraud bench: real CRM visits, made-up frauds, and the verdict each one gets.

Proves the verdict rules on real photographs, through the path a real upload
takes. Three steps, each resumable, all spend held under one cap:

  1. `seed`   picks IHB accounts with four or more visits on the CRM, and puts the
              three oldest photographs of each into the corpus -- the history a
              new upload is judged against. The fourth visit is kept back.
  2. `run`    builds the cases (below), files each one as a decoy upload on the
              account it pretends to be from, and runs each through the REAL
              intake and verdict steps the queues run: the door, the embed, the
              circle, the candidates, the judge, the rules and the verdict log --
              the live path, unchanged.
  3. `report` reads each case's verdict back and scores it against the rule it
              must fire.

    Case                          Built from                              Must fire
    control                       an account's kept-back fourth visit      no flagging rule
    own_identical                 an account's own stored photo, again     own_photo_repeated
    own_edited                    the same, edited                         edited_copy_own_photo
    other_identical               account A's stored photo, filed on B     same_file_other_account
    other_edited                  the same, edited                         edited_copy_other_account
    different_building            an unseen account's photo, filed on A    different_building

The edits are the ones a person can make on a phone: recolour, crop, mirror, a
painted patch, a quarter turn. AI-made pictures are not here: that check is
parked (2026-10-14).

**`run` needs the step queues off.** The bench calls the steps itself, one case at
a time, because it needs each verdict there and then; the feeder meanwhile turns
every decoy into an intake job. So `run` refuses to start unless all three queue
switches read off, and when it ends it deletes the waiting queue jobs of the decoys
it filed.

**Seeds skip the door, cases do not.** The seeds are the history, and a history
with holes where the door refused a photograph would not be the CRM's. The cases
are the uploads under test, so they meet everything a real upload meets.

**Everything is real except the poll.** Decoys only stand in for the CRM's own
`dealerhistory` row; the visit rows, the circle and the accounts behind every
candidate are read from the CRM as usual. Decoy ids start at 900,000,000, so a
bench case never shares a visit with a real upload.

State and results live under TAMPER_EVAL_DIR/fraud_bench (default: the system
temp folder), never in the repo.

    python scripts/fraud_bench.py seed --accounts 100 --donors 12 --max-inr 140
    python scripts/fraud_bench.py run --max-inr 140
    python scripts/fraud_bench.py report
"""
import argparse
import asyncio
import io
import json
import os
import random
import sys
import tempfile
import time
from collections import defaultdict
from typing import Any, Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

HOME = os.path.join(os.environ.get("TAMPER_EVAL_DIR") or os.path.join(tempfile.gettempdir(), "tamper_eval"),
                    "fraud_bench")
STATE = os.path.join(HOME, "bench.json")

INR_PER_USD = 88.0

EDITS = ("recolour", "crop", "mirror", "patch", "turn")

# How many of each case. 25 + 8 + 10 + 6 + 8 + 10 = 67 cases over 81 accounts;
# the rest of the seeded accounts are background a case may be mistaken for.
COUNTS = {
    "control": 25,
    "own_identical": 8,
    "own_edited": 10,
    "other_identical": 6,
    "other_edited": 8,
    "different_building": 10,
}

EXPECT = {
    "control": None,
    "own_identical": "own_photo_repeated",
    "own_edited": "edited_copy_own_photo",
    "other_identical": "same_file_other_account",
    "other_edited": "edited_copy_other_account",
    "different_building": "different_building",
}

_FLAGGED = ("fraud", "suspected")


# --- the pure parts: which cases, and did each pass ---------------------------------


def _filed_as(visit: Dict[str, Any]) -> Dict[str, Any]:
    """What a decoy copies off the visit it pretends to be."""
    return {key: visit.get(key) for key in
            ("dealer_id", "post_user", "visit_date", "latitude", "longitude", "location")}


def build_cases(accounts: List[Dict[str, Any]], donors: List[Dict[str, Any]],
                counts: Optional[Dict[str, int]] = None, seed: int = 7) -> List[Dict[str, Any]]:
    """The cases, each on accounts no other case uses.

    `accounts` each carry `visits`, oldest first: the first three are seeded and
    the fourth is kept back. `donors` are accounts that are never seeded, whose
    photographs are therefore unseen. A kept-back visit is only ever a control
    and a donor's photograph only ever a different building, so no case's
    photograph is already in the corpus by accident.
    """
    counts = dict(COUNTS if counts is None else counts)
    pool = list(accounts)
    random.Random(seed).shuffle(pool)
    donors = list(donors)

    def take() -> Dict[str, Any]:
        if not pool:
            raise ValueError("not enough accounts for the cases asked for")
        return pool.pop()

    cases: List[Dict[str, Any]] = []

    def add(kind: str, target: Dict[str, Any], *, base=None, link=None, edit=None, source=None):
        number = sum(1 for one in cases if one["kind"] == kind) + 1
        cases.append({
            "key": f"{kind}_{number:02d}",
            "kind": kind,
            "expect": EXPECT[kind],
            "edit": edit,
            "base_url": base,
            "link": link,
            "target": str(target["dealer_id"]),
            "source": source,
            "filed_as": _filed_as(target["visits"][3]),
        })

    for _ in range(counts["control"]):
        account = take()
        add("control", account, link=account["visits"][3]["source_url"])
    for _ in range(counts["own_identical"]):
        account = take()
        add("own_identical", account, base=account["visits"][1]["source_url"])
    for number in range(counts["own_edited"]):
        account = take()
        add("own_edited", account, base=account["visits"][1]["source_url"],
            edit=EDITS[number % len(EDITS)])
    for _ in range(counts["other_identical"]):
        source, target = take(), take()
        add("other_identical", target, base=source["visits"][1]["source_url"],
            source=str(source["dealer_id"]))
    for number in range(counts["other_edited"]):
        source, target = take(), take()
        add("other_edited", target, base=source["visits"][1]["source_url"],
            edit=EDITS[number % len(EDITS)], source=str(source["dealer_id"]))
    for _ in range(counts["different_building"]):
        if not donors:
            raise ValueError("not enough donor accounts for the different-building cases")
        donor, target = donors.pop(), take()
        add("different_building", target, base=donor["visits"][-1]["source_url"],
            source=str(donor["dealer_id"]))
    return cases


def score(case: Dict[str, Any], verdict: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Whether a case got the verdict it must get.

    A control passes when no rule flagged it; every other case when its rule
    fired. A case with no verdict at all -- refused at the door, or never judged
    -- fails, and says why.
    """
    if not verdict:
        return {"passed": False, "why": "no verdict was logged"}
    fired = [one.get("id") for one in verdict.get("rules") or []]
    flagging = [one.get("id") for one in verdict.get("rules") or [] if one.get("outcome") in _FLAGGED]
    if case["expect"] is None:
        passed = not flagging
        why = "no rule flagged it" if passed else f"flagged by {', '.join(flagging)}"
    else:
        passed = case["expect"] in fired
        why = (f"{case['expect']} fired" if passed
               else f"{case['expect']} did not fire" + (f"; fired: {', '.join(fired)}" if fired else ""))
    return {"passed": passed, "why": why}


def summarise(cases: List[Dict[str, Any]]) -> Dict[str, Dict[str, int]]:
    """Passed out of run, per kind of case."""
    found: Dict[str, Dict[str, int]] = defaultdict(lambda: {"run": 0, "passed": 0})
    for case in cases:
        result = case.get("result")
        if not result:
            continue
        found[case["kind"]]["run"] += 1
        found[case["kind"]]["passed"] += int(bool(result.get("passed")))
    return dict(found)


# --- the edits ---------------------------------------------------------------------


def edit_photo(data: bytes, kind: Optional[str], seed: int = 0) -> bytes:
    """One photograph, edited as a person would on a phone, saved as a fresh JPEG."""
    from PIL import Image, ImageDraw, ImageEnhance, ImageOps

    picture = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    width, height = picture.size
    if kind == "recolour":
        picture = ImageEnhance.Color(picture).enhance(1.6)
        picture = ImageEnhance.Brightness(picture).enhance(1.12)
        red, green, blue = picture.split()
        picture = Image.merge("RGB", (blue, green, red))
    elif kind == "crop":
        dx, dy = int(width * 0.08), int(height * 0.08)
        picture = picture.crop((dx, dy, width - dx, height - dy))
    elif kind == "mirror":
        picture = ImageOps.mirror(picture)
    elif kind == "patch":
        rng = random.Random(seed)
        side_w, side_h = int(width * 0.35), int(height * 0.35)
        left, top = rng.randint(0, width - side_w), rng.randint(0, height - side_h)
        ImageDraw.Draw(picture).rectangle((left, top, left + side_w, top + side_h),
                                          fill=(128, 120, 112))
    elif kind == "turn":
        picture = picture.rotate(90, expand=True)
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=88)
    return out.getvalue()


# --- state -----------------------------------------------------------------------------


def load() -> Dict[str, Any]:
    if not os.path.exists(STATE):
        return {"accounts": [], "donors": [], "seeded": {}, "cases": [], "spent": {"seed": 0.0, "run": 0.0}}
    with open(STATE, encoding="utf-8") as handle:
        return json.load(handle)


def save(state: Dict[str, Any]) -> None:
    os.makedirs(HOME, exist_ok=True)
    with open(STATE + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=1, default=str)
    os.replace(STATE + ".tmp", STATE)


def spent(state: Dict[str, Any]) -> float:
    return float(state["spent"].get("seed", 0.0)) + float(state["spent"].get("run", 0.0))


def _say(text: str) -> None:
    print(text, flush=True)


# --- 1. seed --------------------------------------------------------------------------


def pick_accounts(wanted: int, donors: int, *, visits: int = 4, window: int = 120_000) -> tuple:
    """IHB accounts with `visits` or more photographed visits, newest uploads first.

    A range read on the primary key over the newest `window` uploads, grouped by
    account: never a scan by link or by account.
    """
    from app.config import get_settings
    from app.core.visit_db import get_visit_db

    db = get_visit_db()
    kind = int(get_settings().account_type_id or 10)
    high = int(db.newest_dh_id() or 0)
    by_dealer: Dict[str, List[Any]] = defaultdict(list)
    step = 20_000
    for upto in range(high, max(0, high - window), -step):
        for visit in db.eligible_between(upto - step, upto):
            if visit.dealer_id and visit.source_url:
                by_dealer[str(visit.dealer_id)].append(visit)
    allowed = db.dealers_of_kind([dealer for dealer, found in by_dealer.items()
                                  if len(found) >= visits], kind)
    chosen = []
    for dealer in sorted(allowed):
        rows = sorted(by_dealer[dealer], key=lambda visit: visit.dh_id)
        # One photograph per visit: a link filed twice is not two visits.
        seen, unique = set(), []
        for visit in rows:
            if visit.source_url not in seen:
                seen.add(visit.source_url)
                unique.append(visit)
        if len(unique) >= visits:
            chosen.append({
                "dealer_id": dealer,
                "visits": [{
                    "dh_id": visit.dh_id, "source_url": visit.source_url,
                    "visit_date": visit.visit_date, "post_user": visit.post_user,
                    "dealer_id": dealer, "latitude": visit.latitude,
                    "longitude": visit.longitude, "location": visit.location,
                } for visit in unique[-visits:]],
            })
    random.Random(11).shuffle(chosen)
    if len(chosen) < wanted + donors:
        raise SystemExit(f"only {len(chosen)} accounts qualify; asked for {wanted} + {donors}")
    return chosen[:wanted], chosen[wanted:wanted + donors]


async def seed(args) -> None:
    from app.core.image_fetch import fetch_image
    from app.core.uploads import validate_image
    from app.services.embedding_service import EmbeddingService
    from scripts.ingest_from_db import _usage_from_result

    state = load()
    cap = args.max_inr / INR_PER_USD
    if not state["accounts"]:
        _say(f"picking {args.accounts} accounts and {args.donors} donors ...")
        state["accounts"], state["donors"] = pick_accounts(args.accounts, args.donors)
        save(state)
    # The accounts the cases use first: their history is what a case is judged
    # against. The rest are background, and `--cases-only` leaves them out.
    used = set()
    for case in build_cases(state["accounts"], state["donors"]):
        used.add(case["target"])
        if case["source"]:
            used.add(case["source"])
    ordered = sorted(state["accounts"], key=lambda account: str(account["dealer_id"]) not in used)
    if args.cases_only:
        ordered = [account for account in ordered if str(account["dealer_id"]) in used]
    links = [visit["source_url"] for account in ordered for visit in account["visits"][:3]]
    todo = [link for link in links if link not in state["seeded"]]
    _say(f"{len(links)} seed photographs, {len(todo)} to go; spent so far ${spent(state):.4f} "
         f"of ${cap:.4f}")
    service = EmbeddingService()
    started = time.time()
    for number, link in enumerate(todo, 1):
        # The worst case of one seed, held back before it is bought.
        if spent(state) + 0.0045 > cap:
            _say(f"stopping: the next seed could pass the cap (${spent(state):.4f} spent)")
            break
        try:
            data, mime = await fetch_image(link)
            validate_image(data)
            result = await service.ingest_image(image_bytes=data, mime_type=mime, image_id=None,
                                                metadata={"source_url": link, "source": "fraud_bench"},
                                                with_intake=False)
            result.source_url = link
            if result.status == "success":
                result.url = link
            await service.record_url(link, result, size_bytes=len(data), mime_type=mime,
                                     metadata={"source_url": link, "source": "fraud_bench"})
            cost = _usage_from_result(result).cost_usd()
            state["seeded"][link] = {"image_id": result.image_id, "status": result.status,
                                     "cost_usd": round(cost, 8)}
            state["spent"]["seed"] = round(state["spent"]["seed"] + cost, 8)
        except Exception as exc:  # noqa: BLE001 -- one dead link must not end the seeding
            state["seeded"][link] = {"image_id": None, "status": "error",
                                     "message": f"{type(exc).__name__}: {exc}"[:300], "cost_usd": 0.0}
        save(state)
        if number % 10 == 0 or number == len(todo):
            _say(f"[{(time.time() - started) / 60:5.1f} min] seeded {number}/{len(todo)}  "
                 f"spent ${spent(state):.4f} (Rs {spent(state) * INR_PER_USD:.1f})")


# --- 2. run ---------------------------------------------------------------------------

QUEUE_STEPS = ("intake", "verdict", "stage")


def queues_on(switches=None) -> List[str]:
    """The queues whose switch is on, or cannot be read (so may be on)."""
    if switches is None:
        from app.core.queue_switches import get_queue_switches

        switches = get_queue_switches()
    on = []
    for step in QUEUE_STEPS:
        state = switches.state(step)
        if state.get("enabled") or state.get("source") == "unreachable":
            on.append(step)
    return on


def refuse_unless_queues_off(switches=None) -> None:
    """Stop the run, with a non-zero exit, unless all three queue switches read off.

    The bench runs the intake and verdict steps itself so it has its verdicts there
    and then. The feeder also turns each decoy filed here into an intake job, so
    with the queues on every case would be processed twice, once outside every cap.
    """
    on = queues_on(switches)
    if on:
        raise SystemExit(
            f"The fraud bench needs every step queue switched off; on or unreadable: "
            f"{', '.join(on)}. Set py-image-analysis.v1.queueIntakeEnabled, "
            f"queueVerdictEnabled and queueStageEnabled to false in config-manager, "
            f"then run it again."
        )


def drop_queued(cases: List[Dict[str, Any]], jobs=None) -> int:
    """Delete the waiting queue jobs the feeder added for the bench's decoys.

    So the queues never process a bench photograph once they are switched on.
    Returns how many went.
    """
    from app.core.job_store import get_job_store, visit_subject

    subjects = [visit_subject(case["dh_id"], case.get("source_url") or "")
                for case in cases if case.get("dh_id")]
    if not subjects:
        return 0
    return (jobs or get_job_store()).drop_waiting(subjects)


def job_for(visit) -> Dict[str, Any]:
    """The intake job the feeder would queue for one filed decoy, held in memory.

    The same fields as `feeder.queue_visit`, so the steps see exactly what the
    queues would hand them. No `job_id`: nothing is written to `pipeline_jobs`,
    and the verdict step then carries its own cost instead of keeping it on a row.
    """
    from app.core.job_store import visit_subject

    return {
        "job_id": None,
        "subject": visit_subject(visit.dh_id, visit.source_url),
        "image_id": "",
        "dh_id": visit.dh_id,
        "source_url": visit.source_url,
        "dealer_id": visit.dealer_id or "",
        "post_user": visit.post_user or "",
        "meta": {"visit_date": visit.visit_date, "latitude": visit.latitude,
                 "longitude": visit.longitude, "location": visit.location,
                 "source": "decoy"},
    }


async def run_case(visit, *, intake=None, verdict=None) -> Dict[str, Any]:
    """One filed decoy through the intake step and then the verdict step.

    The two steps the queues run, called in turn as the queue worker would hand
    one to the next. Returns how far it got (`done`, `held` at the door, or
    `failed`), the pipeline state, the step's note and what it cost. A failure is
    caught with its cost, so one broken case does not end the run; `--rerun` is
    how it is tried again.
    """
    if intake is None:
        from app.core.step_intake import run_intake as intake
    if verdict is None:
        from app.core.step_verdict import run_verdict as verdict

    job = job_for(visit)
    spent = 0.0
    try:
        result = await intake(job)
        spent += float(result.cost_usd or 0.0)
        if result.next_step != "verdict":
            return {"status": "held", "state": result.pipeline_state,
                    "message": result.note, "cost_usd": spent}
        result = await verdict({**job, "image_id": result.image_id})
        spent += float(result.cost_usd or 0.0)
        return {"status": "done", "state": result.pipeline_state,
                "message": result.note, "cost_usd": spent}
    except Exception as exc:  # noqa: BLE001 -- recorded on the case, with its cost
        spent += float(getattr(exc, "cost_usd", 0.0) or 0.0)
        return {"status": "failed", "state": "",
                "message": f"{type(exc).__name__}: {exc}"[:300], "cost_usd": spent}


async def run(args) -> None:
    refuse_unless_queues_off()
    try:
        await _run(args)
    finally:
        try:
            dropped = drop_queued(load()["cases"])
            _say(f"dropped {dropped} waiting queue job(s) filed for the bench's decoys")
        except Exception as exc:  # noqa: BLE001 -- said, so a person can clear them
            _say(f"could not drop the bench's waiting queue jobs: {exc}")


async def _run(args) -> None:
    from app.core.decoy_db import get_decoy_store
    from app.core.image_fetch import fetch_image
    from app.core.image_id import content_id

    state = load()
    cap = args.max_inr / INR_PER_USD
    if not state["seeded"]:
        raise SystemExit("seed first")
    if not state["cases"]:
        state["cases"] = build_cases(state["accounts"], state["donors"])
        save(state)

    # A case to run again -- one that ran while the database was failing -- is
    # filed afresh as a new decoy, so it runs as a new visit and not over the old one.
    for key in [one for one in (args.rerun or "").split(",") if one]:
        case = next((one for one in state["cases"] if one["key"] == key), None)
        if case is None:
            raise SystemExit(f"no case called {key}")
        case.setdefault("earlier", []).append({"dh_id": case.get("dh_id"), "result": case.get("result")})
        for field in ("dh_id", "source_url", "ran", "image_id_guess", "result", "verdict",
                      "run_status", "run_message"):
            case.pop(field, None)
    save(state)

    store = get_decoy_store()
    for case in state["cases"]:
        if case.get("dh_id"):
            continue
        record = {**case["filed_as"], "force": True, "note": f"fraud bench {case['key']}"}
        if case["link"]:
            record.update(source_url=case["link"], filled_from="dealerhistory")
        else:
            data, _ = await fetch_image(case["base_url"])
            if case["edit"]:
                data = edit_photo(data, case["edit"], seed=len(case["key"]))
            record.update(photo=data, photo_mime="image/jpeg", filled_from="typed")
            # The corpus id is the file's hash. Kept so the report can find the
            # verdict even when intake bought nothing for an identical file.
            case["image_id_guess"] = content_id(data)
        filed = store.file(record)
        case["dh_id"] = filed["dh_id"]
        case["source_url"] = filed["source_url"]
        save(state)
    _say(f"{len(state['cases'])} cases filed as decoys "
         f"{min(c['dh_id'] for c in state['cases'])}..{max(c['dh_id'] for c in state['cases'])}")

    pending = [case for case in state["cases"] if not case.get("ran")]
    if not pending:
        _say("every case has run")
        return
    low = min(case["dh_id"] for case in pending)
    high = max(case["dh_id"] for case in pending)
    # The decoy rows as visits, the shape the feeder reads them in.
    visits = {visit.dh_id: visit
              for visit in store.filed_between(low - 1, high, limit=high - low + 1)}
    started, last, before = time.time(), 0.0, spent(state)
    counted = {"done": 0, "held": 0, "failed": 0}
    try:
        # One case at a time, in the order they were filed, as the queues would.
        for case in sorted(pending, key=lambda one: one["dh_id"]):
            # One case's worst case held back: a case cannot be stopped halfway.
            if spent(state) + 0.01 > cap:
                _say(f"stopping at the cap: ${spent(state):.4f}")
                break
            visit = visits.get(case["dh_id"])
            if visit is None:
                outcome = {"status": "failed", "state": "", "cost_usd": 0.0,
                           "message": "the decoy row could not be read back"}
            else:
                outcome = await run_case(visit)
            state["spent"]["run"] = round(
                float(state["spent"].get("run", 0.0)) + outcome["cost_usd"], 8)
            case["ran"] = True
            case["run_status"] = outcome["status"]
            case["run_message"] = (outcome["message"] or "")[:300]
            counted[outcome["status"]] = counted.get(outcome["status"], 0) + 1
            save(state)
            if time.time() - last >= 60:
                last = time.time()
                _say(f"[{(time.time() - started) / 60:5.1f} min] "
                     + " ".join(f"{word} {count}" for word, count in counted.items())
                     + f" at {case['dh_id']} spent ${spent(state):.4f} "
                       f"(Rs {spent(state) * INR_PER_USD:.1f})")
    finally:
        save(state)
        _say(f"done in {(time.time() - started) / 60:.1f} min; this run ${spent(state) - before:.4f}, "
             f"total ${spent(state):.4f} (Rs {spent(state) * INR_PER_USD:.1f})")


# --- 3. report ------------------------------------------------------------------------


def report(args) -> None:
    from app.core.record_db import get_record_db
    from app.core.verdict_record import normalise

    state = load()
    cases = [case for case in state["cases"] if case.get("dh_id")]
    # Each case's verdict by the link it was filed under: the verdict log keeps
    # the upload's own link, and a control filed under a real CRM link need not
    # have an `image_urls` row to be found by.
    by_link = {}
    for row in get_record_db().select(
        "SELECT * FROM image_verdicts WHERE source_url = ANY(%s) ORDER BY judged_at DESC",
        ([case["source_url"] for case in cases],),
    ):
        by_link.setdefault(row["source_url"], normalise(row))
    ids = {link: verdict["image_id"] for link, verdict in by_link.items()}
    for case in cases:
        image_id = ids.get(case["source_url"]) or case.get("image_id_guess")
        verdict = by_link.get(case["source_url"])
        case["image_id"] = image_id
        case["verdict"] = None if verdict is None else {
            key: verdict.get(key) for key in ("verdict", "top_rule", "decided_by", "rules", "cost_usd")}
        case["result"] = score(case, verdict)
        # What `run` recorded about the case, so a missing verdict says why.
        if not verdict and case.get("run_status"):
            case["result"]["why"] += f" (run: {case['run_status']})"
    save(state)

    _say(f"{'case':22} {'expect':26} {'verdict':12} {'pass':5} why")
    for case in cases:
        verdict = case["verdict"] or {}
        _say(f"{case['key']:22} {str(case['expect'] or 'nothing'):26} "
             f"{str(verdict.get('verdict') or '-'):12} {'yes' if case['result']['passed'] else 'NO':5} "
             f"{case['result']['why']}")
    _say("")
    for kind, found in summarise(cases).items():
        _say(f"{kind:20} {found['passed']}/{found['run']}")
    seeded_ok = sum(1 for one in state["seeded"].values() if one.get("status") == "success")
    _say(f"seeded {seeded_ok}/{len(state['seeded'])}; spent ${spent(state):.4f} "
         f"(Rs {spent(state) * INR_PER_USD:.1f}): seed ${state['spent']['seed']:.4f}, "
         f"run ${state['spent'].get('run', 0.0):.4f}")
    with open(os.path.join(HOME, "results.json"), "w", encoding="utf-8") as handle:
        json.dump({"summary": summarise(cases), "cases": cases, "spent": state["spent"]},
                  handle, indent=1, default=str)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="step", required=True)
    one = sub.add_parser("seed")
    one.add_argument("--accounts", type=int, default=100)
    one.add_argument("--donors", type=int, default=12)
    one.add_argument("--max-inr", type=float, default=140.0)
    one.add_argument("--cases-only", action="store_true",
                     help="seed only the accounts the cases use, not the background ones")
    two = sub.add_parser("run")
    two.add_argument("--max-inr", type=float, default=140.0)
    two.add_argument("--rerun", default="",
                     help="comma-separated case keys to file and run again")
    sub.add_parser("report")
    args = parser.parse_args()
    # Before the settings are first read: each case embeds only itself, as the
    # refill does, so a cold corpus does not buy ten neighbours per case. Intake
    # buys the case's own photo, so the verdict step's circle is allowed none.
    os.environ.setdefault("AUTO_WATCHER_MAX_EMBEDS", "0")
    if args.step == "seed":
        asyncio.run(seed(args))
    elif args.step == "run":
        asyncio.run(run(args))
    else:
        report(args)


if __name__ == "__main__":
    main()
