"""API v1 router aggregation."""
from fastapi import APIRouter

from app.api.v1 import main_api
from app.api.v1.endpoints import (
    area, auto, brands, compare, decoy, fraud, history, images, intake, lookalikes, match,
    pipeline, progress, queues, review, rules, scenes, search, stage_detection, takeoff,
    verdict_rules, workflow,
)

api_router = APIRouter()

# The intake check: gate 2, the front door. One small model call decides whether
# a photograph is legible, of construction, not a selfie, and shows the work --
# and sends it back to be taken again if not.
#
# **It is no longer the first thing that happens, and the comment that used to
# stand here said it was.** These ROUTES still embed nothing and index nothing:
# a caller with bytes and a question gets a verdict for $0.000776 and leaves
# nothing behind, which is what they are for. But on the INGEST path
# `INGEST_PROBE_BEFORE_GATE` now runs the free local look, then the embed and the
# fifty-eight-field probe, and asks this question last -- so a refused photograph
# arrives at the door already described, and a refusal costs the full $0.002828
# rather than a third of a cent.
#
# That is the trade the reorder makes on purpose: a challenge becomes a flag flip
# rather than a re-ingest, and every refusal carries the questionnaire a rule
# re-fit needs. See app/config.py, and the laundering guard in
# app/services/embedding_service.py, which is what stops the vector a refused
# photograph now carries from reading as proof it got past this door.
api_router.include_router(intake.router, prefix="/intake")

# The two main APIs: /main/ingest and /main/match. Both take image URLs -- not
# uploads -- and between them they are the whole service. Everything below is
# the earlier, finer-grained surface, kept while callers migrate; those routes
# still take an upload, for a caller that holds bytes rather than a link.
api_router.include_router(main_api.router, prefix="/main")

# API 1 -- ingest images into the vector database.
api_router.include_router(images.router, prefix="/images")
# API 2 -- find the most similar stored image.
api_router.include_router(match.router, prefix="/match")
# API 3 -- staged fraud check for a visit selfie.
api_router.include_router(fraud.router, prefix="/fraud")
# The area search: a dealer number and a radius rather than a photograph. It is
# the one route that asks the corpus a question about a *place*, and the one
# that answers without embedding anything -- every vector it compares is already
# stored, read back out of the local mirror.
api_router.include_router(area.router, prefix="/area")
# Side by side, saved. The one route that scores two photographs against *each
# other* rather than against a corpus -- which is the question that screen was
# built to answer and could not, because every number on it was a similarity to
# a third picture. The verdicts are kept, and the Verdict screen reads them back.
api_router.include_router(compare.router, prefix="/compare")
# Gate 4 -- head office. The last gate before a photograph becomes a permanent
# floor reading, and the only surface in this service where a person overrules
# the machine. Two quite different things arrive on it: a fraud finding, which
# accuses a named field executive of filing somebody else's photograph, and a
# released challenge, which is a field executive accusing the door of being
# wrong about theirs. It is its own surface rather than another route on
# /compare because it is keyed on the PHOTOGRAPH and /compare's approvals are
# keyed on the pair -- and a photograph that reaches head office because it was
# challenged may have no pair at all, a dealer with no neighbours producing no
# comparison and so no id to approve. `image_approvals` keeps existing and keeps
# its own meaning; these routes read and write `image_reviews`.
api_router.include_router(review.router, prefix="/review")
# The auto watcher: the same pipeline as /compare, run on every new upload
# without anybody asking for it. The only routes here that start something that
# outlives the request -- and the only ones that spend money with nobody
# watching, which is why they are started by hand and never at boot.
api_router.include_router(auto.router, prefix="/auto")
# The step queues: switch, cap, spend and depth per step, the jobs, and requeue.
api_router.include_router(queues.router, prefix="/queues")
# The decoy visit table. The watcher above can only be shown working when an
# upload arrives, and uploads arrive when a field user logs a visit -- which this
# service cannot make happen, holding SELECT on somebody else's table. These
# routes file a row into a table it does own, shaped like `dealerhistory`'s, and
# the watcher can be pointed at it. Only the poll is decoyed: everything the
# pipeline reads after that still comes from the real table.
api_router.include_router(decoy.router, prefix="/decoy")
# Construction progress: one account's sites, the stage each is at, and the
# timeline behind it. The only routes here that answer a question about *time*
# rather than about one photograph -- and they answer it from readings already
# paid for, so nothing is embedded and nothing is probed.
api_router.include_router(progress.router, prefix="/progress")
# Per-floor stage detection: resolve and persist multi-storey construction
# stages for uploads that passed the verdict stage, joined with CRM floor estimates.
api_router.include_router(stage_detection.router, prefix="/progress")
# The rule engine: the construction-stage definitions, editable without a deploy.
# Its own prefix rather than under /progress -- it writes CONFIGURATION, and every
# other route in this service writes a record. See app/api/v1/endpoints/rules.py.
api_router.include_router(rules.router, prefix="/rules")
# The verdict rules: what decides fraud, versioned and tried before going live.
# See app/api/v1/endpoints/verdict_rules.py and app/core/verdict_rules.py.
api_router.include_router(verdict_rules.router, prefix="/rules/verdict")
# One person's or one dealer's filing history. Read-only, and the only screen
# that asks "what has THIS field employee been filing" rather than "what is in
# this photograph". Both subjects are looked up on an indexed column -- see
# app/api/v1/endpoints/history.py for why nothing here is keyed by a URL.
api_router.include_router(history.router, prefix="/history")
# The CRMIT Fraud panel: every pair of stored photographs 90% or more alike, and
# what was found about each side -- see app/core/lookalikes.py.
api_router.include_router(lookalikes.router, prefix="/lookalikes")
# One photograph's four stages, joined server-side. The screen used to do this
# join in the browser and kept mixing rows from different photographs into one
# plausible run -- see app/core/workflow_build.py.
api_router.include_router(workflow.router, prefix="/workflow")
# The cursor across all six gates, and the funnel over it. /workflow answers
# "what happened to THIS photograph"; this answers "where is everything, and
# which gate has stopped" -- nine counts over the whole table, in one statement,
# which is the only view here that points at a stalled stage rather than at a
# bad photograph. It is its own surface because it is not about a photograph at
# all: it reads one derived row per image and writes nothing, every gate having
# marked its own. And it is not a convenience -- with INGEST_PROBE_BEFORE_GATE
# on, a refused photograph HAS a vector, so the vector store can no longer be
# asked whether an image is past the door, and `state` is what answers instead.
api_router.include_router(pipeline.router, prefix="/pipeline")
# Brand recognition, counted. `brands_visible` has been on every ingested image
# from the start; these are the routes that turn four spellings of one steel
# brand into one number, and report the tail they could not place.
api_router.include_router(brands.router, prefix="/brands")
# Quantity take-off. The only route that reads a *drawing* rather than a
# photograph, and the only one never reached by ingestion -- a census of all
# 2,083 scene rows found zero construction drawings, so there is nothing to gate
# it on and it is invoked by hand. Off unless TAKEOFF_ENABLED is set.
api_router.include_router(takeoff.router, prefix="/takeoff")
# Supporting: multi-result search and index stats.
api_router.include_router(search.router, prefix="/search")
# The readable copy of the scene answers, joined to the vectors by image_id.
api_router.include_router(scenes.router, prefix="/scenes")
api_router.include_router(images.stats_router)
