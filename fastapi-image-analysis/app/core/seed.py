"""Seeds a bundled sample image so the database is never empty on first boot."""
import logging
from pathlib import Path

from app.services.embedding_service import EmbeddingService

logger = logging.getLogger(__name__)

SAMPLE_IMAGE_ID = "sample-default"
SAMPLE_PATH = Path(__file__).resolve().parent.parent / "assets" / "sample.png"
SAMPLE_METADATA = {
    "source": "bundled-sample",
    "description": "Default seed image: concentric blue rings around an orange disc",
}


async def seed_sample_image(service: EmbeddingService) -> bool:
    """Ingest the bundled sample if it is not already indexed.

    Returns True when a new vector was written. Never raises: a seeding
    failure (no credentials, provider outage) must not stop the app booting.
    """
    try:
        if await service.exists(SAMPLE_IMAGE_ID):
            logger.info("Sample image '%s' already indexed; skipping seed", SAMPLE_IMAGE_ID)
            return False

        if not SAMPLE_PATH.exists():
            logger.warning("Sample image missing at %s; skipping seed", SAMPLE_PATH)
            return False

        result = await service.ingest_image(
            image_bytes=SAMPLE_PATH.read_bytes(),
            mime_type="image/png",
            image_id=SAMPLE_IMAGE_ID,
            metadata=dict(SAMPLE_METADATA),
        )
        if result.status == "success":
            logger.info("Seeded sample image '%s' (%d dims)", SAMPLE_IMAGE_ID, result.dimensions or 0)
            return True

        logger.warning("Could not seed sample image: %s", result.message)
        return False
    except Exception:
        logger.exception("Sample image seeding failed; continuing startup")
        return False
