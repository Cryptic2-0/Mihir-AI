"""An edited copy of a photograph, told apart by its pixels -- and what must NOT be.

The assertions that matter, in the order they were learned on real photographs:

  * a recoloured, turned, flipped, straightened, cropped, stickered or
    screenshotted copy is `same_frame`, whatever its bytes;
  * two different photographs that share one flat printed thing -- a banner --
    are NOT, however many points the banner lines up on. That was the first
    design's false positive, on a real Shyam Steel banner;
  * a second photograph from where the camera stood, with near things shifted
    against far ones, is NOT either -- which a model shown both pictures got wrong;
  * the hash finds a recoloured or turned copy and keeps unrelated photographs out;
  * a pixel copy is decided without a model and is not spared for being the same
    dealer's, because it is not a finding that two photographs look alike.

Synthetic scenes with fixed seeds, so nothing here downloads, calls or flakes.
"""
import io
import math

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageEnhance, ImageOps

from app.config import Settings
from app.core import near_copy
from app.core.candidates import Candidate, CandidateSet, gather
from app.core.judgement import _note_pixels, build_brief, by_identity
from app.core.near_copy import SAME_FRAME, dihedral_hashes, fingerprint, hamming, match

pytestmark = pytest.mark.skipif(not near_copy.available(), reason="OpenCV is not installed")


# --- scenes ------------------------------------------------------------------------


def scene(seed: int, width: int = 520, height: int = 390) -> Image.Image:
    """Blocks, lines and grain: enough corners for ORB, nothing a real photo lacks."""
    rng = np.random.default_rng(seed)
    image = Image.new("RGB", (width, height), tuple(int(v) for v in rng.integers(70, 190, 3)))
    draw = ImageDraw.Draw(image)
    for _ in range(70):
        x, y = int(rng.integers(0, width)), int(rng.integers(0, height))
        w, h = int(rng.integers(12, 110)), int(rng.integers(12, 80))
        draw.rectangle((x, y, x + w, y + h), fill=tuple(int(v) for v in rng.integers(0, 255, 3)))
    for _ in range(35):
        points = [tuple(int(v) for v in rng.integers(0, max(width, height), 2)) for _ in range(2)]
        draw.line(points, fill=tuple(int(v) for v in rng.integers(0, 255, 3)), width=int(rng.integers(1, 5)))
    grain = rng.normal(0, 6, (height, width, 3))
    return Image.fromarray(np.clip(np.asarray(image, dtype=np.float32) + grain, 0, 255).astype(np.uint8))


def jpeg(image: Image.Image, quality: int = 88) -> bytes:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, "JPEG", quality=quality)
    return buffer.getvalue()


def straighten(image: Image.Image, degrees: float) -> Image.Image:
    """A phone editor's straighten slider: rotate, then zoom until no corner shows."""
    w, h = image.size
    t = math.radians(abs(degrees))
    s = min(w / (w * math.cos(t) + h * math.sin(t)), h / (w * math.sin(t) + h * math.cos(t)))
    turned = image.rotate(degrees, resample=Image.BICUBIC)
    cw, ch = int(w * s), int(h * s)
    return turned.crop(((w - cw) // 2, (h - ch) // 2, (w + cw) // 2, (h + ch) // 2)).resize((w, h))


def sepia(image: Image.Image) -> Image.Image:
    a = np.asarray(image, dtype=np.float32)
    m = np.array([[0.393, 0.769, 0.189], [0.349, 0.686, 0.168], [0.272, 0.534, 0.131]])
    return Image.fromarray(np.clip(a @ m.T, 0, 255).astype(np.uint8))


def screenshot(image: Image.Image) -> Image.Image:
    """The photograph shown in a phone's gallery and screenshotted."""
    canvas = Image.new("RGB", (720, 1560), (0, 0, 0))
    scaled = image.resize((720, int(image.height * 720 / image.width)))
    canvas.paste(scaled, (0, (1560 - scaled.height) // 2))
    ImageDraw.Draw(canvas).rectangle((0, 0, 720, 60), fill=(30, 30, 30))
    return canvas


def sticker(image: Image.Image) -> Image.Image:
    image = image.copy()
    w, h = image.size
    ImageDraw.Draw(image).rectangle((int(w * .65), int(h * .06), int(w * .93), int(h * .26)), fill=(250, 210, 40))
    return image


def hue(image: Image.Image, degrees: int) -> Image.Image:
    hsv = np.array(image.convert("HSV"), dtype=np.int16)
    hsv[..., 0] = (hsv[..., 0] + round(degrees / 360 * 255)) % 256
    return Image.fromarray(hsv.astype(np.uint8), "HSV").convert("RGB")


def printed(image: Image.Image):
    return fingerprint(jpeg(image))


EDITS = {
    "greyscale, turned 90": lambda im: ImageOps.grayscale(im).convert("RGB").transpose(Image.ROTATE_90),
    "sepia, mirrored": lambda im: ImageOps.mirror(sepia(im)),
    "brightened, turned 180": lambda im: ImageEnhance.Brightness(im).enhance(1.3).transpose(Image.ROTATE_180),
    "saturated, straightened 10": lambda im: straighten(ImageEnhance.Color(im).enhance(1.8), 10),
    "cropped 15%, turned 270": lambda im: im.crop((39, 29, 481, 361)).transpose(Image.ROTATE_270),
    "sticker": sticker,
    "screenshot": screenshot,
    "hue turned 60": lambda im: hue(im, 60),
    # Two edits this does not catch, and says so in docs/near_copy.md. A
    # photographic negative: ORB's descriptors are brightness comparisons and
    # inversion flips every one. And a hue swap so strong it reorders the
    # brightness of saturated colours -- 180 degrees on these synthetic blocks,
    # which are far more saturated than any site photograph.
}


# --- the module --------------------------------------------------------------------


@pytest.mark.parametrize("edit", list(EDITS))
def test_an_edited_copy_is_the_same_frame(edit):
    original = scene(1)
    found = match(printed(EDITS[edit](original)), printed(original))
    assert found.verdict == SAME_FRAME, found
    assert found.points >= 20 and found.agreement >= 0.70


def test_two_photographs_sharing_one_banner_are_not_one_photograph():
    """The first design's false positive, on a real Shyam Steel banner.

    A flat printed thing lines up between any two photographs of it, so the
    points alone said "same photograph". The whole picture does not agree.
    """
    banner = scene(99, 240, 110)
    first, second = scene(2), scene(3)
    first.paste(banner, (40, 230))
    second.paste(banner.resize((300, 138)), (180, 30))
    found = match(printed(second), printed(first))
    assert found.points >= 20, "the banner should line up -- that is the trap"
    assert found.verdict != SAME_FRAME, found


def test_a_second_photograph_from_the_same_spot_is_not_one_photograph():
    """Near things shift against far ones when the camera moves; an edit cannot do that."""
    background, foreground = scene(4, 600, 420), scene(5, 250, 300)

    def view(shift_far: int, shift_near: int) -> Image.Image:
        frame = background.crop((40 + shift_far, 20, 560 + shift_far, 410))
        frame.paste(foreground, (120 + shift_near, 60))
        return frame

    found = match(printed(view(0, 0)), printed(view(10, 70)))
    assert found.verdict != SAME_FRAME, found


def test_unrelated_photographs_do_not_line_up():
    found = match(printed(scene(6)), printed(scene(7)))
    assert found.verdict is None
    assert found.points < 20


def test_the_hash_finds_a_recoloured_or_turned_copy_and_nothing_else():
    original = printed(scene(8))
    grey_turned = printed(ImageOps.grayscale(scene(8)).convert("RGB").transpose(Image.ROTATE_90))
    assert hamming(original.phash, dihedral_hashes(original.thumb)[0]) == 0
    assert min(hamming(original.phash, one) for one in dihedral_hashes(grey_turned.thumb)) <= 6
    other = printed(scene(9))
    assert min(hamming(original.phash, one) for one in dihedral_hashes(other.thumb)) > 10


def test_nothing_raises_on_a_photograph_that_is_not_one():
    assert fingerprint(b"not an image") is None
    good = printed(scene(10))
    broken = near_copy.Print(phash=0, thumb=b"garbage", width=1, height=1)
    assert match(good, broken).verdict is None
    assert match(broken, good).verdict is None


# --- the table ---------------------------------------------------------------------


def test_the_print_table_round_trips_and_searches_by_hamming_distance(record_tables):
    """The SQL half of the hash search: bit_count of an XOR, in every turn and flip.

    Skips with no record database, like every store test.
    """
    from app.core.print_record import TABLE, PrintRecordStore

    store = PrintRecordStore(record_tables)
    store.db.execute(f"DELETE FROM {TABLE}")  # `.db` creates the table on first use
    original = printed(scene(17))
    store.put("img_original", "s3://original.jpg", original)
    store.put("img_other", "s3://other.jpg", printed(scene(18)))

    got = store.get_many(["img_original", "img_absent"])
    assert set(got) == {"img_original"}
    assert got["img_original"].phash == original.phash
    assert got["img_original"].thumb == b"" and not got["img_original"].has_pixels
    assert got["img_original"].crops == original.crops
    assert store.missing(["img_original", "img_absent"]) == ["img_absent"]

    turned = printed(ImageOps.grayscale(scene(17)).convert("RGB").transpose(Image.ROTATE_90))
    hits = store.near(dihedral_hashes(turned.thumb), max_bits=10, exclude="img_upload", limit=5)
    assert [hit[0] for hit in hits] == ["img_original"]
    assert hits[0][1] == "s3://original.jpg"
    assert store.near(dihedral_hashes(turned.thumb), max_bits=10, exclude="img_original") == []
    record_tables.execute(f"DELETE FROM {TABLE}")


# --- gathering ---------------------------------------------------------------------


class FakePrints:
    """`image_prints`, answering from a dict, with the SQL Hamming search in Python."""

    def __init__(self, prints=None, links=None):
        self.prints = dict(prints or {})
        self.links = dict(links or {})
        self.put_calls = []

    def get_many(self, image_ids):
        return {one: self.prints[one] for one in image_ids if one in self.prints}

    def put(self, image_id, source_url, found):
        self.put_calls.append(image_id)
        self.prints[image_id] = found

    def near(self, hashes, *, max_bits, exclude=None, limit=5):
        scored = sorted(
            (min(hamming(found.phash, one) for one in hashes), image_id)
            for image_id, found in self.prints.items() if image_id != exclude
        )
        return [(image_id, self.links.get(image_id, ""), bits) for bits, image_id in scored if bits <= max_bits][:limit]


class Visits:
    def __init__(self, rows=(), details=None):
        self.rows, self.details = list(rows), dict(details or {})

    def site_visits(self, dealer_id, limit=0, **kwargs):
        return list(self.rows)

    def details_for_urls(self, urls):
        return {url: self.details[url] for url in urls if url in self.details}


class Urls:
    def __init__(self, mapping):
        self.mapping = dict(mapping)

    def image_ids_for_urls(self, urls):
        return {url: self.mapping[url] for url in urls if url in self.mapping}


class Vectors:
    def get_vector(self, doc_id):
        return None

    def get_vectors(self, doc_ids):
        return {}

    def search(self, *args, **kwargs):
        return []


class Scenes:
    def get_many(self, image_ids):
        return {one: {"primary_subject": "construction_site"} for one in image_ids}


def near_settings(**overrides):
    base = {
        "candidate_same_dealer": 10, "candidate_nearest_date": 10, "candidate_nearest_place": 10,
        "candidate_nearest_match": 5, "candidate_max": 25, "account_type_id": 0,
        "near_copy_enabled": True, "near_copy_fetch_max": 0,
    }
    base.update(overrides)
    return Settings(**base)


def visit(url, dealer="D1"):
    from app.core.visit_db import VisitDetail

    return VisitDetail(source_url=url, visit_date="2026-08-18", latitude=22.57, longitude=88.36,
                       dealer_id=dealer, post_user="U1")


def test_the_dealers_own_edited_photograph_is_found_by_its_pixels():
    """The case the same-dealer rule made invisible: last visit's photograph, recoloured."""
    earlier = scene(11)
    prints = FakePrints({
        "img_upload": printed(ImageOps.grayscale(earlier).convert("RGB").transpose(Image.ROTATE_90)),
        "img_earlier": printed(earlier),
        "img_other": printed(scene(12)),
    })
    found = gather(
        "s3://upload.jpg", "img_upload", dealer_id="D1", visit_date="2026-09-08", post_user="U1",
        settings=near_settings(),
        visit_db=Visits([visit("s3://earlier.jpg"), visit("s3://other.jpg")]),
        url_store=Urls({"s3://earlier.jpg": "img_earlier", "s3://other.jpg": "img_other"}),
        vector_store=Vectors(), scene_store=Scenes(), print_store=prints,
    )
    by_id = {one.image_id: one for one in found.candidates}
    assert by_id["img_earlier"].same_frame
    assert by_id["img_earlier"].frame_points >= 20
    assert by_id["img_other"].near_copy is None
    assert [one.image_id for one in found.copies] == ["img_earlier"]


def test_a_hash_hit_is_only_a_proposal():
    """What the hash finds and the pixels do not bear out never reaches the model."""
    upload = scene(13)
    copy = printed(sepia(upload))
    prints = FakePrints(
        {"img_upload": printed(upload), "img_copy": copy},
        links={"img_copy": "s3://copy.jpg"},
    )
    found = gather(
        "s3://upload.jpg", "img_upload", dealer_id="D9", visit_date="2026-09-08",
        settings=near_settings(),
        visit_db=Visits([], {"s3://copy.jpg": visit("s3://copy.jpg", dealer="D2")}),
        url_store=Urls({}), vector_store=Vectors(), scene_store=Scenes(), print_store=prints,
    )
    assert [one.image_id for one in found.candidates] == ["img_copy"]
    assert found.candidates[0].buckets == ["near_copy"]
    assert found.candidates[0].same_frame

    # The same search, but the "copy" is a different photograph that the hash
    # happened to put near: it is dropped, not sent to the model.
    impostor = near_copy.Print(phash=prints.prints["img_upload"].phash, thumb=printed(scene(14)).thumb, width=520, height=390)
    prints.prints["img_copy"] = impostor
    found = gather(
        "s3://upload.jpg", "img_upload", dealer_id="D9", visit_date="2026-09-08",
        settings=near_settings(),
        visit_db=Visits([], {"s3://copy.jpg": visit("s3://copy.jpg", dealer="D2")}),
        url_store=Urls({}), vector_store=Vectors(), scene_store=Scenes(), print_store=prints,
    )
    assert found.candidates == []


def test_a_candidate_without_a_print_is_said_to_be_unchecked():
    prints = FakePrints({"img_upload": printed(scene(15))})
    found = gather(
        "s3://upload.jpg", "img_upload", dealer_id="D1", visit_date="2026-09-08",
        settings=near_settings(near_copy_fetch_max=0),
        visit_db=Visits([visit("s3://earlier.jpg")]),
        url_store=Urls({"s3://earlier.jpg": "img_earlier"}),
        vector_store=Vectors(), scene_store=Scenes(), print_store=prints,
    )
    assert found.candidates[0].near_copy is None
    assert found.candidates[0].frame_points is None
    assert any("not checked for an edited copy" in gap for gap in found.gaps)


def test_a_hand_picked_pair_gets_the_check_too():
    """`/compare` never calls `gather`; the Side by side screen still gets the pixels."""
    from app.core.candidates import frame_check

    left = scene(16)
    prints = FakePrints({"img_left": printed(left), "img_right": printed(straighten(left, 6))})
    upload = Candidate(index=0, source_url="s3://left.jpg", image_id="img_left")
    right = Candidate(index=1, source_url="s3://right.jpg", image_id="img_right", buckets=["nearest_match"])
    gaps = []
    kept = frame_check(upload, [right], near_settings(), gaps, print_store=prints)
    assert kept == [right] and right.same_frame
    assert gaps == []


# --- prints on file are hashes only: the pixels are downloaded ---------------------


class HashOnlyPrints(FakePrints):
    """`image_prints` as it is now: every print read back carries no thumbnail."""

    def get_many(self, image_ids):
        import dataclasses

        return {one: dataclasses.replace(found, thumb=b"") for one, found in super().get_many(image_ids).items()}


def fake_fetch(monkeypatch, served):
    """Serve these links' bytes in place of S3; any other link fails like a 404."""
    from app.core import image_fetch

    calls = []

    async def fetch(url):
        calls.append(url)
        if url not in served:
            raise image_fetch.ImageFetchError(f"Could not download the image: 404 for {url}")
        return served[url], "image/jpeg"

    monkeypatch.setattr(image_fetch, "fetch_image", fetch)
    return calls


def _turned_copy(earlier):
    return ImageOps.grayscale(earlier).convert("RGB").transpose(Image.ROTATE_90)


def _gather_one(prints, fetch_max=31, link="s3://upload.jpg"):
    return gather(
        link, "img_upload", dealer_id="D1", visit_date="2026-09-08", post_user="U1",
        settings=near_settings(near_copy_fetch_max=fetch_max),
        visit_db=Visits([visit("s3://earlier.jpg")]),
        url_store=Urls({"s3://earlier.jpg": "img_earlier"}),
        vector_store=Vectors(), scene_store=Scenes(), print_store=prints,
    )


def _copy_gaps(found):
    return [gap for gap in found.gaps if "edited copy" in gap]


def test_a_hash_only_print_is_downloaded_and_lined_up(monkeypatch):
    earlier = scene(11)
    upload = _turned_copy(earlier)
    prints = HashOnlyPrints({"img_upload": printed(upload), "img_earlier": printed(earlier)})
    fake_fetch(monkeypatch, {"s3://upload.jpg": jpeg(upload), "s3://earlier.jpg": jpeg(earlier)})
    found = _gather_one(prints)
    assert found.candidates[0].same_frame
    assert prints.put_calls == []  # rows already on file are not written again
    assert _copy_gaps(found) == []


def test_a_candidate_that_will_not_download_is_said_to_be_unchecked(monkeypatch):
    earlier = scene(11)
    upload = _turned_copy(earlier)
    prints = HashOnlyPrints({"img_upload": printed(upload), "img_earlier": printed(earlier)})
    fake_fetch(monkeypatch, {"s3://upload.jpg": jpeg(upload)})
    found = _gather_one(prints)
    assert found.candidates[0].near_copy is None
    assert any("could not be downloaded, so they were not checked for an edited copy" in gap
               for gap in found.gaps)


def test_a_candidate_past_the_fetch_budget_is_said_to_be_unchecked(monkeypatch):
    earlier = scene(11)
    upload = _turned_copy(earlier)
    prints = HashOnlyPrints({"img_upload": printed(upload), "img_earlier": printed(earlier)})
    fake_fetch(monkeypatch, {"s3://upload.jpg": jpeg(upload), "s3://earlier.jpg": jpeg(earlier)})
    found = _gather_one(prints, fetch_max=1)  # the upload spends it
    assert found.candidates[0].near_copy is None
    assert any("past NEAR_COPY_FETCH_MAX, so they were not checked for an edited copy" in gap
               for gap in found.gaps)


def test_an_upload_that_will_not_download_checks_nothing(monkeypatch):
    earlier = scene(11)
    upload = _turned_copy(earlier)
    prints = HashOnlyPrints({"img_upload": printed(upload), "img_earlier": printed(earlier)})
    fetched = fake_fetch(monkeypatch, {"s3://earlier.jpg": jpeg(earlier)})
    found = _gather_one(prints)
    assert all(one.near_copy is None for one in found.candidates)
    assert any("the upload could not be downloaded" in gap for gap in found.gaps)
    assert fetched == ["s3://upload.jpg"]  # nothing else is downloaded for a check that cannot run


def test_a_photo_with_no_print_on_file_is_printed_once(monkeypatch):
    earlier = scene(11)
    upload = _turned_copy(earlier)
    prints = HashOnlyPrints({"img_upload": printed(upload)})
    fake_fetch(monkeypatch, {"s3://upload.jpg": jpeg(upload), "s3://earlier.jpg": jpeg(earlier)})
    found = _gather_one(prints)
    assert found.candidates[0].same_frame
    assert prints.put_calls == ["img_earlier"]


def test_a_hand_picked_pair_downloads_both_photos(monkeypatch):
    from app.core.candidates import frame_check

    left = scene(16)
    right_image = straighten(left, 6)
    prints = HashOnlyPrints({"img_left": printed(left), "img_right": printed(right_image)})
    fake_fetch(monkeypatch, {"s3://left.jpg": jpeg(left), "s3://right.jpg": jpeg(right_image)})
    upload = Candidate(index=0, source_url="s3://left.jpg", image_id="img_left")
    right = Candidate(index=1, source_url="s3://right.jpg", image_id="img_right", buckets=["nearest_match"])
    gaps = []
    kept = frame_check(upload, [right], near_settings(near_copy_fetch_max=31), gaps, print_store=prints)
    assert kept == [right] and right.same_frame
    assert gaps == []


class _KeptOriginals:
    """`image_intake_photos` reduced to the one read the line-up makes."""

    def __init__(self, originals):
        self.originals = dict(originals)

    def original_for_image(self, image_id):
        return self.originals.get(image_id)


def test_an_upload_with_no_link_is_lined_up_from_its_kept_original(monkeypatch):
    """A released challenge is queued with no link; its original is the only copy."""
    from app.core import intake_photo

    earlier = scene(11)
    upload = _turned_copy(earlier)
    prints = HashOnlyPrints({"img_upload": printed(upload), "img_earlier": printed(earlier)})
    fetched = fake_fetch(monkeypatch, {"s3://earlier.jpg": jpeg(earlier)})
    monkeypatch.setattr(intake_photo, "get_intake_photo_store",
                        lambda: _KeptOriginals({"img_upload": jpeg(upload)}))
    found = _gather_one(prints, link="")
    assert found.candidates[0].same_frame
    assert fetched == ["s3://earlier.jpg"]
    assert _copy_gaps(found) == []


def test_an_upload_with_no_link_and_no_kept_original_says_so(monkeypatch):
    from app.core import intake_photo

    earlier = scene(11)
    prints = HashOnlyPrints({"img_upload": printed(_turned_copy(earlier)), "img_earlier": printed(earlier)})
    fetched = fake_fetch(monkeypatch, {"s3://earlier.jpg": jpeg(earlier)})
    monkeypatch.setattr(intake_photo, "get_intake_photo_store", lambda: _KeptOriginals({}))
    found = _gather_one(prints, link="")
    assert all(one.near_copy is None for one in found.candidates)
    assert any("the upload has no link and no kept original" in gap for gap in found.gaps)
    assert fetched == []


def test_the_kept_original_is_found_by_its_image_id(record_tables):
    from app.core.intake_photo import TABLE as PHOTO_TABLE, IntakePhotoStore

    store = IntakePhotoStore(record_tables)
    store.db.execute(f"DELETE FROM {PHOTO_TABLE} WHERE intake_id IN ('i-kept', 'i-thumb')")
    original = jpeg(scene(25))
    assert store.put("i-kept", original, image_id="img_kept", mime_type="image/jpeg")
    assert store.put("i-thumb", jpeg(scene(26)), image_id="img_thumb_only", keep_original=False)
    assert store.original_for_image("img_kept") == original
    assert store.original_for_image("img_thumb_only") is None
    assert store.original_for_image("img_absent") is None
    record_tables.execute(f"DELETE FROM {PHOTO_TABLE} WHERE intake_id IN ('i-kept', 'i-thumb')")


def test_a_hash_hit_that_will_not_download_is_said_to_be_left_out(monkeypatch):
    """The one photograph the hash search found must not vanish without a word."""
    upload = scene(13)
    prints = HashOnlyPrints({"img_upload": printed(upload), "img_copy": printed(sepia(upload))},
                            links={"img_copy": "s3://copy.jpg"})
    fake_fetch(monkeypatch, {"s3://upload.jpg": jpeg(upload)})
    found = gather(
        "s3://upload.jpg", "img_upload", dealer_id="D9", visit_date="2026-09-08",
        settings=near_settings(near_copy_fetch_max=31),
        visit_db=Visits([], {"s3://copy.jpg": visit("s3://copy.jpg", dealer="D2")}),
        url_store=Urls({}), vector_store=Vectors(), scene_store=Scenes(), print_store=prints,
    )
    assert found.candidates == []
    assert any("proposed by the hash search" in gap and "not checked for an edited copy" in gap
               for gap in found.gaps)


def test_downloads_stop_after_three_failures_in_a_row(monkeypatch):
    """A degraded S3 must not hold one verdict past the queue's stale window."""
    upload = _turned_copy(scene(11))
    links = [f"s3://v{n}.jpg" for n in range(6)]
    prints = HashOnlyPrints({"img_upload": printed(upload)})
    fetched = fake_fetch(monkeypatch, {"s3://upload.jpg": jpeg(upload)})
    found = gather(
        "s3://upload.jpg", "img_upload", dealer_id="D1", visit_date="2026-09-08", post_user="U1",
        settings=near_settings(near_copy_fetch_max=31),
        visit_db=Visits([visit(link) for link in links]),
        url_store=Urls({link: f"img_v{n}" for n, link in enumerate(links)}),
        vector_store=Vectors(), scene_store=Scenes(), print_store=prints,
    )
    assert len(fetched) == 1 + 3
    assert any("were not tried after 3 downloads in a row failed, so they were not checked for an "
               "edited copy" in gap for gap in found.gaps)


# --- the verdict -------------------------------------------------------------------


def candidate(index, **fields):
    base = dict(index=index, source_url=f"s3://{index}.jpg", image_id=f"img_{index}",
                visit_date="2026-08-18", dealer_id="D1", post_user="U1", days_apart=21,
                distance_m=6.0, same_dealer=True, same_user=True, fields={"primary_subject": "construction_site"})
    base.update(fields)
    return Candidate(**base)


def brief_of(*candidates):
    upload = Candidate(index=0, source_url="s3://upload.jpg", image_id="img_upload",
                       visit_date="2026-09-08", dealer_id="D1", post_user="U1",
                       fields={"primary_subject": "construction_site"})
    return build_brief(CandidateSet(upload=upload, candidates=list(candidates)), near_settings())


def test_a_pixel_copy_is_decided_without_a_model_and_not_spared_for_the_same_dealer():
    copy = candidate(1, near_copy="same_frame", frame_points=412, frame_agreement=0.93)
    judged = by_identity(brief_of(copy))
    assert judged is not None and judged.by_identity and judged.by_pixels
    assert judged.pair == "same_photo"
    assert judged.get("fraud_kind") == "reused_photograph"
    # The same dealer, and still a finding -- `suspected`, as the byte-identical
    # same-dealer file is, not spared as a look-alike.
    assert judged.get("fraud") == "suspected"
    assert judged.flagged
    assert "edited" in judged.get("pair_reason")
    assert judged.to_dict()["by_pixels"] is True


def test_a_pixel_copy_on_another_account_is_fraud():
    copy = candidate(1, near_copy="same_frame", frame_points=300, frame_agreement=0.9,
                     same_dealer=False, same_user=False, dealer_id="D2", distance_m=38000.0)
    judged = by_identity(brief_of(copy))
    assert judged.get("fraud") == "fraud"
    assert judged.get("fraud_confidence") == pytest.approx(0.95)


def test_the_byte_identical_file_is_named_before_a_pixel_copy_of_equal_weight():
    judged = by_identity(brief_of(
        candidate(1, near_copy="same_frame", frame_points=300, frame_agreement=0.9),
        candidate(2, same_image=True),
    ))
    assert judged.candidate == 2
    assert not judged.by_pixels


def test_a_second_photograph_of_the_same_view_is_left_to_the_model():
    view = candidate(1, near_copy="same_view", frame_points=299, frame_agreement=0.56)
    brief = brief_of(view)
    assert by_identity(brief) is None
    notes = _note_pixels({"pair": "same_photo", "fraud_kind": "reused_photograph"}, view, brief)
    assert notes and "second photograph of the same view" in notes[0]
    # And nothing is said when the model made no claim of one photograph.
    assert _note_pixels({"pair": "same_place", "fraud_kind": "none"}, view, brief) == []


# --- the parts of a photograph, for a cropped copy --------------------------------


def _cropped(image, left, top, right, bottom):
    w, h = image.size
    return jpeg(image.crop((int(w * left), int(h * top), int(w * (1 - right)), int(h * (1 - bottom)))))


def test_a_print_carries_the_hashes_of_its_parts():
    printed_ = near_copy.fingerprint(jpeg(scene(21)))
    assert len(printed_.crops) == 18


def test_a_fresh_print_has_pixels():
    assert near_copy.fingerprint(jpeg(scene(24))).has_pixels


@pytest.mark.parametrize("box", [(.15, .15, .15, .15), (.20, 0, 0, 0), (0, 0, 0, .30)])
def test_a_crop_matches_the_part_it_was_cut_to(box):
    original = scene(22)
    stored = near_copy.fingerprint(jpeg(original))
    upload = near_copy.fingerprint(_cropped(original, *box))
    turns = near_copy.dihedral_hashes(upload.thumb)
    whole = min(near_copy.hamming(one, stored.phash) for one in turns)
    part = min(near_copy.hamming(one, crop) for one in turns for crop in stored.crops)
    assert part <= 10 and part < whole


class _Sql:
    def __init__(self):
        self.calls = []

    def select(self, sql, params=()):
        self.calls.append((sql, list(params)))
        return []

    def execute(self, sql, params=()):
        self.calls.append((sql, list(params)))
        return 1


def test_the_search_reads_the_parts_as_well_as_the_whole():
    from app.core.print_record import PrintRecordStore

    db = _Sql()
    PrintRecordStore(db).near([1, 2, 3], max_bits=10, exclude="img_x", limit=5)
    sql, params = db.calls[0]
    assert "unnest(crop_hashes)" in sql
    # The eight-or-so upload hashes twice: once for the whole, once for the parts.
    assert params[:6] == [1, 2, 3, 1, 2, 3] and params[6:] == ["img_x", 10, 5]


def test_a_print_is_written_with_its_parts():
    from app.core.print_record import PrintRecordStore

    db = _Sql()
    printed_ = near_copy.fingerprint(jpeg(scene(23)))
    PrintRecordStore(db).put("img_a", "s3://a.jpg", printed_)
    sql, params = db.calls[0]
    assert "crop_hashes" in sql and params[-1] == list(printed_.crops)
    assert "thumb" not in sql and len(params) == 6
