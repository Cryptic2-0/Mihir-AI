"""API v1 router aggregation."""
from fastapi import APIRouter

from app.api.v1 import main_api
from app.api.v1.endpoints import (
    area, auto, brands, compare, decoy, fraud, images, intake, match, progress,
    scenes, search, takeoff,
)

api_router = APIRouter()

# The intake check: the front door of the second pipeline, and the only route
# here that runs BEFORE an image is worth storing. One small model call decides
# whether a photograph is legible, of construction, not a selfie, and shows the
# whole building -- and sends it back to be taken again if not. It embeds
# nothing, indexes nothing and writes no row, which is what makes a refusal
# cost $0.0003 and leave nothing behind.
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
# The auto watcher: the same pipeline as /compare, run on every new upload
# without anybody asking for it. The only routes here that start something that
# outlives the request -- and the only ones that spend money with nobody
# watching, which is why they are started by hand and never at boot.
api_router.include_router(auto.router, prefix="/auto")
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
