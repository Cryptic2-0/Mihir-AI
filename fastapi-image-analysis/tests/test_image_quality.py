"""Tests for the free local look taken before the paid vision call.

The gate is switched off for the rest of the suite (see tests/conftest.py) --
every fixture image there is a flat rectangle, which is exactly what it refuses.
These tests turn it on.
"""
import io

import pytest
from PIL import Image

from app.config import get_settings
from app.core.image_quality import QualityCheck, inspect_image
from tests.conftest import ingest, make_image


def gate(**overrides):
    """Settings with the gate on, and nothing else changed."""
    return get_settings().model_copy(update={"quality_gate_enabled": True, **overrides})


# --- images with a known measurement ----------------------------------------


def checkerboard(width: int = 256, height: int = 256, square: int = 1, fmt: str = "PNG") -> bytes:
    """Maximum edge detail: every pixel the opposite of its neighbours.

    Stands in for a sharp photograph. A real one measures in the hundreds; this
    measures in the millions, and what matters for a threshold test is which
    side of 20 it lands on.
    """
    image = Image.new("L", (width, height))
    image.putdata([
        0 if ((x // square) + (y // square)) % 2 else 255
        for y in range(height)
        for x in range(width)
    ])
    buf = io.BytesIO()
    image.save(buf, format=fmt)
    return buf.getvalue()


def flat(width: int = 256, height: int = 256, level: int = 128) -> bytes:
    """No edge detail anywhere: a blurred photograph taken to its limit."""
    buf = io.BytesIO()
    Image.new("L", (width, height), level).save(buf, format="PNG")
    return buf.getvalue()


def patch_on(background: int, width: int = 256, height: int = 256, patch: int = 40) -> bytes:
    """A flat frame with one small area of detail in the corner.

    The point of the shape: it clears the blur floor comfortably, so a rejection
    can only have come from the exposure rules.
    """
    image = Image.new("L", (width, height), background)
    detail = Image.open(io.BytesIO(checkerboard(patch, patch))).convert("L")
    image.paste(detail, (0, 0))
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


# --- the measurement itself -------------------------------------------------


def test_a_sharp_image_passes():
    check = inspect_image(checkerboard(), settings=gate())

    assert check.status == "pass"
    assert check.usable is True
    assert check.reason is None
    assert check.blur > 20
    assert (check.width, check.height) == (256, 256)


def test_a_flat_image_is_refused_for_having_no_detail():
    check = inspect_image(flat(), settings=gate())

    assert check.status == "reject"
    assert check.usable is False
    assert check.blur == 0.0
    assert "blur score" in check.reason


def test_the_blur_floor_is_the_setting_not_a_constant():
    """A threshold of zero passes the image the default refuses."""
    image = flat()

    assert inspect_image(image, settings=gate()).status == "reject"
    assert inspect_image(image, settings=gate(quality_gate_min_blur=0.0)).status == "pass"


def test_a_dark_frame_is_refused_even_when_it_has_detail():
    check = inspect_image(patch_on(0), settings=gate())

    assert check.status == "reject"
    # Not the blur rule: the corner patch is well over the floor.
    assert check.blur > 20
    assert check.dark_fraction > 0.85
    assert "level 16" in check.reason


def test_a_blown_out_frame_is_refused():
    check = inspect_image(patch_on(255), settings=gate())

    assert check.status == "reject"
    assert check.blur > 20
    assert check.bright_fraction > 0.90
    assert "level 240" in check.reason


def test_a_thumbnail_is_refused_on_its_dimensions():
    check = inspect_image(checkerboard(64, 64), settings=gate())

    assert check.status == "reject"
    assert "64x64" in check.reason
    assert "96px floor" in check.reason


def test_the_dimensions_reported_are_the_originals_not_the_working_copy():
    """The check measures a 512-pixel copy; the record is of the file submitted."""
    check = inspect_image(checkerboard(1200, 900), settings=gate())

    assert (check.width, check.height) == (1200, 900)


def test_a_jpeg_is_measured_too():
    """The JPEG path decodes at reduced scale via `draft`, which is a different
    code path from PNG and has to produce a usable number on the same image."""
    check = inspect_image(checkerboard(600, 600, square=8, fmt="JPEG"), settings=gate())

    assert check.status == "pass"
    assert check.blur > 20


# --- the two ways it declines to decide -------------------------------------


def test_bytes_that_cannot_be_decoded_are_passed_not_refused():
    """Pillow reads fewer formats than Gemini does. An image thrown away here to
    save $0.0026 is the expensive mistake, so the gate abstains."""
    check = inspect_image(b"not-an-image-at-all", settings=gate())

    assert check.status == "undecodable"
    assert check.usable is True
    assert check.blur is None
    assert check.reason


def test_empty_bytes_are_an_abstention_too():
    check = inspect_image(b"", settings=gate())

    assert check.status == "undecodable"
    assert check.usable is True


def test_the_gate_can_be_switched_off_entirely():
    check = inspect_image(flat(), settings=get_settings().model_copy(
        update={"quality_gate_enabled": False}
    ))

    assert check.status == "off"
    assert check.usable is True
    assert check.blur is None


def test_nothing_it_is_handed_can_make_it_raise():
    for payload in (b"", b"\x00", b"\xff\xd8\xff", make_image()[:20], bytes(range(256))):
        assert isinstance(inspect_image(payload, settings=gate()), QualityCheck)


# --- what it records --------------------------------------------------------


def test_a_pass_records_its_numbers_too():
    """The thresholds are only re-fittable if the measurements behind the images
    that went through were kept, not just the ones that were stopped."""
    data = inspect_image(checkerboard(), settings=gate()).to_metadata()

    assert data["quality_status"] == "pass"
    assert data["quality_blur"] > 20
    assert data["quality_pixels"] == "256x256"
    assert "quality_reason" not in data


def test_a_refusal_records_why():
    data = inspect_image(flat(), settings=gate()).to_metadata()

    assert data["quality_status"] == "reject"
    assert "blur score" in data["quality_reason"]
    assert data["quality_blur"] == 0.0


# --- what it does to an ingest ----------------------------------------------


@pytest.fixture
def gated(service, monkeypatch):
    """The service fixture, with the gate switched on for this test only."""
    monkeypatch.setattr(service, "settings", gate())
    return service


def test_an_unreadable_image_is_never_sent_to_the_vision_model(client, gated, fake_vision):
    result = ingest(client, flat())

    assert fake_vision.calls == []
    assert result["status"] == "success"
    assert result["scene"]["status"] == "skipped"
    assert "blur score" in result["scene"]["message"]


def test_a_skipped_probe_costs_nothing_but_the_embedding(client, gated):
    result = ingest(client, flat())

    usage = result["usage"]
    assert usage["vision_input_tokens"] == 0
    assert usage["vision_output_tokens"] == 0
    assert usage["vision_thought_tokens"] == 0
    # The embedding still ran: it is $0.000116, and it is what duplicate
    # detection reads.
    assert usage["image_embed_tokens"] == 258


def test_the_image_is_still_embedded_indexed_and_searchable(client, gated, fake_store, fake_gemini):
    result = ingest(client, flat())

    assert len(fake_gemini.image_calls) == 1
    assert result["dimensions"] == 8
    assert fake_store.exists(result["image_id"])


def test_the_vector_carries_the_gate_s_finding(client, gated, fake_store):
    result = ingest(client, flat())

    metadata = fake_store.get(result["image_id"])
    assert metadata["scene_status"] == "skipped"
    assert metadata["quality_status"] == "reject"
    assert metadata["quality_blur"] == 0.0
    assert "blur score" in metadata["quality_reason"]


def test_a_readable_image_is_probed_as_before(client, gated, fake_vision, fake_store):
    result = ingest(client, checkerboard())

    assert len(fake_vision.calls) == 1
    assert result["scene"]["status"] == "success"
    metadata = fake_store.get(result["image_id"])
    assert metadata["quality_status"] == "pass"


def test_an_undecodable_upload_is_still_probed(client, gated, fake_vision):
    """The gate abstaining must not turn into the gate refusing.

    A truncated PNG is how this arrives in practice: the upload check reads the
    header only, so the file gets in, and the gate is the first thing that tries
    to decode the pixels and cannot.
    """
    result = ingest(client, checkerboard()[:200])

    assert len(fake_vision.calls) == 1
    assert result["scene"]["status"] == "success"


def test_a_skip_is_not_reported_as_an_error(client, gated):
    """"error" means answers are missing that should be there and something
    should go and fetch them. A skip means they were never worth buying."""
    result = ingest(client, flat())

    assert result["scene"]["status"] != "error"
    assert result["scene"]["recorded"] is False


# --- and to a match ---------------------------------------------------------


@pytest.mark.asyncio
async def test_the_match_upload_is_gated_too(gated, fake_vision):
    """This probe runs on every /match, so an unreadable upload would otherwise
    be paid for once per check."""
    report, usage = await gated.analyse(flat(), "image/png")

    assert fake_vision.calls == []
    assert report is None
    assert usage.total_tokens == 0


@pytest.mark.asyncio
async def test_a_readable_match_upload_is_still_read(gated, fake_vision):
    report, usage = await gated.analyse(checkerboard(), "image/png")

    assert len(fake_vision.calls) == 1
    assert report is not None
    assert usage.vision_input_tokens == 803
