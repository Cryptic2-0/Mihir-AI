"""Unit tests for upload validation and metadata sanitisation."""
import pytest

from app.core.uploads import UploadValidationError, sanitize_metadata, validate_image
from tests.conftest import make_image


def test_validate_image_returns_dimensions():
    assert validate_image(make_image(120, 80)) == (120, 80)


def test_validate_image_accepts_jpeg():
    assert validate_image(make_image(40, 40, fmt="JPEG")) == (40, 40)


def test_validate_image_rejects_non_image():
    with pytest.raises(UploadValidationError, match="not a readable image"):
        validate_image(b"just some bytes")


@pytest.mark.parametrize("width,height", [(3001, 10), (10, 3001), (4000, 4000)])
def test_validate_image_rejects_oversized(width, height):
    with pytest.raises(UploadValidationError, match="exceeds the maximum"):
        validate_image(make_image(width, height))


def test_sanitize_metadata_passes_scalars_through():
    assert sanitize_metadata({"s": "x", "i": 1, "f": 1.5, "b": True}) == {
        "s": "x", "i": 1, "f": 1.5, "b": True,
    }


def test_sanitize_metadata_encodes_containers():
    result = sanitize_metadata({"list": [1, 2], "dict": {"b": 2, "a": 1}})
    assert result["list"] == "[1,2]"
    # Keys are sorted so the encoding is stable and filterable by exact match.
    assert result["dict"] == '{"a":1,"b":2}'


def test_sanitize_metadata_drops_none():
    assert sanitize_metadata({"keep": 1, "drop": None}) == {"keep": 1}


def test_sanitize_metadata_stringifies_keys():
    assert sanitize_metadata({1: "a"}) == {"1": "a"}
