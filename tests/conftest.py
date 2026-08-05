"""Pytest fixtures.

The suite never touches the real Gemini API or Pinecone: the embedding
provider and the vector store are replaced with in-process fakes, and images
are written to a per-test temporary directory.
"""
import hashlib
import io
import os
from typing import Any, Dict, List, Optional, Tuple

import pytest
from fastapi.testclient import TestClient
from PIL import Image

os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key-not-real")
os.environ.setdefault("PINECONE_API_KEY", "test-pinecone-key-not-real")
os.environ["SEED_SAMPLE_IMAGE"] = "false"

from app.core.gemini_client import GeminiAPIError  # noqa: E402
from app.core.image_store import LocalImageStore  # noqa: E402
from app.core.match_record import MatchRecordStore  # noqa: E402
from app.core.scene_record import SceneRecordStore  # noqa: E402
from app.core.url_record import UrlRecordStore  # noqa: E402
from app.core.vector_store import VectorStore  # noqa: E402
from app.core.vision_client import SceneAnalysis  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services.embedding_service import EmbeddingService, get_embedding_service  # noqa: E402

EMBED_DIM = 8


def make_image(width: int = 64, height: int = 64, fmt: str = "PNG", colour=(70, 130, 180)) -> bytes:
    """Return encoded image bytes of the requested size."""
    buf = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buf, format=fmt)
    return buf.getvalue()


class FakeGeminiClient:
    """Deterministic stand-in for the Gemini embedding API.

    Embeddings are derived from a hash of the input, so identical input always
    yields an identical vector and different input yields a different one.
    """

    def __init__(self):
        self.image_calls: List[Tuple[bytes, str, str]] = []
        self.text_calls: List[Tuple[str, str]] = []
        self.fail_with: Optional[Exception] = None
        # Set alone to fail only the scene-description embed, leaving the image
        # embed working -- the case where the second call hits the daily cap.
        self.fail_text_with: Optional[Exception] = None

    @staticmethod
    def _vector(payload: bytes) -> List[float]:
        digest = hashlib.sha256(payload).digest()
        return [digest[i] / 255.0 for i in range(EMBED_DIM)]

    async def embed_image(self, image_bytes: bytes, mime_type: str = "image/jpeg", task_type: str = "RETRIEVAL_DOCUMENT") -> List[float]:
        if self.fail_with:
            raise self.fail_with
        self.image_calls.append((image_bytes, mime_type, task_type))
        return self._vector(image_bytes)

    async def embed_text(self, text: str, task_type: str = "RETRIEVAL_QUERY") -> List[float]:
        if self.fail_with or self.fail_text_with:
            raise self.fail_with or self.fail_text_with
        self.text_calls.append((text, task_type))
        return self._vector(text.encode())

    async def close(self):
        pass


class FakeVisionClient:
    """Stand-in for the generateContent scene probe.

    Answers are canned; what the tests care about is that the probe is called
    once per ingest and that a failure does not take the image down with it.
    """

    def __init__(self):
        self.calls: List[Tuple[bytes, str]] = []
        self.fail_with: Optional[Exception] = None
        self.scene = SceneAnalysis(
            people_count=2,
            scene="Building Construction",
            construction_state="Masonry",
            summary="Workers laying brick on an unfinished two-storey structure.",
            equipment=["concrete mixer"],
            materials=["bricks", "sand"],
            activity_level="Moderate",
            ppe_observed="Partially",
            model="fake-vision",
            total_tokens=910,
            prompt_tokens=803,
            output_tokens=107,
            thought_tokens=0,
        )

    async def analyse_image(self, image_bytes: bytes, mime_type: str = "image/jpeg") -> SceneAnalysis:
        if self.fail_with:
            raise self.fail_with
        self.calls.append((image_bytes, mime_type))
        return self.scene

    async def close(self):
        pass


class InMemoryVectorStore(VectorStore):
    """Minimal VectorStore implementation backed by a dict.

    Mirrors Pinecone's contract: cosine *similarity* (higher is better),
    metadata returned on query, and unknown-id deletes that do not raise.
    """

    def __init__(self):
        self.records: Dict[str, Tuple[List[float], Dict[str, Any]]] = {}

    @staticmethod
    def _cosine(a: List[float], b: List[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b))
        na = sum(x * x for x in a) ** 0.5
        nb = sum(y * y for y in b) ** 0.5
        if na == 0 or nb == 0:
            return 0.0
        return dot / (na * nb)

    def upsert(self, ids, embeddings, metadatas=None):
        metadatas = metadatas or [{} for _ in ids]
        for doc_id, embedding, metadata in zip(ids, embeddings, metadatas):
            self.records[doc_id] = (list(embedding), dict(metadata or {}))

    @staticmethod
    def _matches(metadata: Dict[str, Any], filter_metadata: Dict[str, Any]) -> bool:
        """Evaluate the subset of Pinecone's filter language the app uses.

        A bare value is an equality test; a dict is a set of operators, all of
        which must hold. The geo pre-filter depends on $gte/$lte, and the
        cross-user stage on $ne, so a fake that only did equality would let
        those stages pass untested.
        """
        for key, condition in filter_metadata.items():
            value = metadata.get(key)
            if not isinstance(condition, dict):
                if value != condition:
                    return False
                continue
            for operator, operand in condition.items():
                if operator == "$eq" and value != operand:
                    return False
                if operator == "$ne" and value == operand:
                    return False
                if operator in ("$gte", "$lte", "$gt", "$lt"):
                    if value is None:
                        return False
                    if operator == "$gte" and not value >= operand:
                        return False
                    if operator == "$lte" and not value <= operand:
                        return False
                    if operator == "$gt" and not value > operand:
                        return False
                    if operator == "$lt" and not value < operand:
                        return False
                if operator == "$in" and value not in operand:
                    return False
                if operator == "$nin" and value in operand:
                    return False
        return True

    def search(self, query_embedding, top_k=5, filter_metadata=None):
        scored = []
        for doc_id, (embedding, metadata) in self.records.items():
            if filter_metadata and not self._matches(metadata, filter_metadata):
                continue
            score = max(0.0, min(1.0, self._cosine(query_embedding, embedding)))
            scored.append((doc_id, score, metadata))
        scored.sort(key=lambda row: row[1], reverse=True)
        return scored[:top_k]

    def delete(self, ids):
        for doc_id in ids:
            self.records.pop(doc_id, None)

    def clear(self):
        self.records.clear()

    def get(self, doc_id):
        record = self.records.get(doc_id)
        return dict(record[1]) if record else None

    def exists(self, doc_id):
        return doc_id in self.records

    def count(self):
        return len(self.records)


@pytest.fixture(autouse=True)
def no_live_clients(monkeypatch):
    """Stop a service built without fakes from reaching the real APIs.

    The vision probe, the scene namespace and the CSV record store are all
    resolved lazily, so a fixture that forgets to inject them would otherwise
    make live calls -- or write into the real ./image_data -- and still pass,
    because those failures are swallowed by design.
    """

    def blocked(*_args, **_kwargs):
        raise AssertionError(
            "A test constructed a live Gemini/Pinecone client. Inject a fake instead."
        )

    monkeypatch.setattr("app.services.embedding_service.get_vision_client", blocked)
    monkeypatch.setattr("app.services.embedding_service.get_scene_vector_store", blocked)
    monkeypatch.setattr("app.services.embedding_service.get_scene_record_store", blocked)
    monkeypatch.setattr("app.services.embedding_service.get_url_record_store", blocked)
    monkeypatch.setattr("app.services.embedding_service.get_match_record_store", blocked)


@pytest.fixture
def fake_gemini():
    return FakeGeminiClient()


@pytest.fixture
def fake_store():
    return InMemoryVectorStore()


@pytest.fixture
def fake_scene_store():
    """The scene namespace. Separate object, mirroring the separate namespace."""
    return InMemoryVectorStore()


@pytest.fixture
def fake_vision():
    return FakeVisionClient()


@pytest.fixture
def image_store(tmp_path):
    return LocalImageStore(root=str(tmp_path / "images"))


@pytest.fixture
def scene_records(tmp_path):
    """The CSV record store, written into the test's own directory.

    A real store rather than a fake: the CSV round trip -- ints coming back as
    ints, lists surviving the join and split -- is exactly the part worth
    testing, and it costs a temp file.
    """
    return SceneRecordStore(str(tmp_path / "scenes.csv"))


@pytest.fixture
def url_records(tmp_path):
    """The URL log, written into the test's own directory.

    A real store, for the same reason as the scene one: what is worth testing
    is the file it produces -- the dialect MySQL has to read back -- and that
    only exists if something actually writes it.
    """
    return UrlRecordStore(str(tmp_path / "urls.csv"))


@pytest.fixture
def match_records(tmp_path):
    """The match log, written into the test's own directory.

    Real, for the same reason as the other two: the file it produces is the
    thing MySQL has to read back, and that only exists if something writes it.
    """
    return MatchRecordStore(str(tmp_path / "matches.csv"))


@pytest.fixture
def service(fake_gemini, fake_store, image_store, fake_vision, fake_scene_store, scene_records, url_records, match_records):
    return EmbeddingService(
        gemini_client=fake_gemini,
        vector_store=fake_store,
        image_store=image_store,
        vision_client=fake_vision,
        scene_store=fake_scene_store,
        record_store=scene_records,
        url_store=url_records,
        match_store=match_records,
    )


@pytest.fixture
def client(service):
    """TestClient wired to the fakes."""
    app = create_app()
    app.dependency_overrides[get_embedding_service] = lambda: service
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def gemini_error():
    return GeminiAPIError("Gemini API returned 503 for model 'fake'", status_code=503)


def ingest(client, image_bytes, image_id=None, metadata=None):
    """Helper: push an image through API 1 and return the parsed result."""
    import json

    data = {}
    if image_id is not None:
        data["image_id"] = image_id
    if metadata is not None:
        data["metadata"] = json.dumps(metadata)
    response = client.post(
        "/api/v1/images",
        data=data,
        files={"file": ("upload.png", image_bytes, "image/png")},
    )
    assert response.status_code == 200, response.text
    return response.json()["results"][0]
