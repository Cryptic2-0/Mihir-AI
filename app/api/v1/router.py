"""API v1 router aggregation."""
from fastapi import APIRouter

from app.api.v1 import main_api
from app.api.v1.endpoints import fraud, images, match, scenes, search

api_router = APIRouter()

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
# Supporting: multi-result search and index stats.
api_router.include_router(search.router, prefix="/search")
# The readable copy of the scene answers, joined to the vectors by image_id.
api_router.include_router(scenes.router, prefix="/scenes")
api_router.include_router(images.stats_router)
