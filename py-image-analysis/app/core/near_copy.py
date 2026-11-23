"""Is this photograph an edited copy of that one? Answered from the pixels, locally.

`image_id` is a hash of the bytes, and it was the only identity this service had.
Change one pixel and it is a different photograph -- so a picture recoloured,
brightened, straightened, cropped, stickered, screenshotted or turned before it
was filed a second time came through as new. Layer three did not rescue it: the
judge reads the two questionnaires, not the pictures, and an edit moves 3 to 28
of the 55 readings, often the people count, which the prompt treats as proof of a
different photograph. Measured 2026-09-25: 0 of 24 recoloured copies of real
visit photographs were called the same photograph.

**Two parts, because finding and deciding are different jobs.**

  * `fingerprint` -- a 63-bit perceptual hash and a greyscale thumbnail. The
    hashes are written for every photograph at ingest; the thumbnail is not
    kept, and is rebuilt from the photograph when a line-up needs it. The hash is the low frequencies of the
    brightness, so colour does not reach it; searched in all eight turns and
    flips it finds a recoloured or turned copy anywhere in the corpus in one scan
    of the stored hashes. It is only a finder: a straighten, a crop or a
    screenshot frame moves it past any usable bar.
  * `match` -- decides, on the two thumbnails.

**What `match` asks is "does the WHOLE picture line up", not "do some points".**
Keypoints alone were tried first and failed in exactly the way this corpus
invites: two different photographs of one Shyam Steel banner lined up on 70
points, because a flat printed thing lines up between any two photographs of it,
and dealer photographs are full of banners. So:

  1. ORB keypoints, and one RANSAC fit of a *similarity* -- turn, zoom, shift --
     tried as filed and mirrored. An edit is exactly a similarity; allowing a
     full homography let unrelated pairs fit 65 points of noise, where the
     similarity never fit more than 10 across 3,000 of them.
  2. The candidate brought into the upload's frame by that fit, both at one
     resolution, and the edge maps of the two compared over the whole overlap
     (normalised cross-correlation of gradient magnitude, which colour, a
     brightness curve and even inversion leave alone). A copy agrees everywhere
     it overlaps; two photographs of one banner agree on the banner and nowhere
     else; a second photograph from the same spot is spoiled by parallax.
  3. With enough points for the reading to be stable, the perspective part of a
     homography over the same matches -- 0 for an edit, which cannot bend a
     photograph, and non-zero for a camera that moved.

Measured on real visit photographs, 40 photographs x 10 edits: 95% of copies
agreed at 0.70 or more (median 0.95). Two real back-to-back shots of one site
by two field users -- which Gemini, shown both pictures, called "the same
photograph" -- agreed 0.556 and 0.644, and one also read perspective 0.22. The
banner pair agreed 0.17. No unrelated pair of 3,000 reached the point bar.

So `match` answers one of three things:

    same_frame   one exposure, edited -- decided as identity, like a byte-identical file
    same_view    lines up, but not all of it -- a second photograph of the same view
    None         nothing lines up

Nothing here spends and nothing here raises for a bad image: an unreadable
photograph has no print and a pair that cannot be matched reads None. OpenCV is
imported on first use and `available()` says whether it is installed, so an
install without it loses this check and nothing else.
"""
from __future__ import annotations

import io
import logging
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

__all__ = [
    "SAME_FRAME",
    "SAME_VIEW",
    "FrameMatch",
    "Print",
    "available",
    "dihedral_hashes",
    "fingerprint",
    "hamming",
    "match",
    "match_many",
]

# Stable strings: written onto candidates and switched on by the judge.
SAME_FRAME = "same_frame"
SAME_VIEW = "same_view"

# ORB's ceiling on keypoints per image; the bars were measured at 1,500.
_FEATURES = 1500
# Lowe's ratio: a match is kept only when it is clearly better than the runner-up.
_RATIO = 0.8
# RANSAC's reprojection tolerance, in thumbnail pixels.
_REPROJECT_PX = 3.0
# A fit that zooms further than this is not an edit anybody makes; it is noise
# that happened to line up, and on real pairs it was only ever noise.
_SCALE_RANGE = (0.25, 4.0)
# Below this share of the frame the two barely overlap, and an agreement taken
# over a sliver says nothing.
_MIN_OVERLAP = 0.2
# The perspective reading needs this many points to be stable. Under it, a
# homography over a few dozen matches bends freely and reads large for copies.
_PERSPECTIVE_POINTS = 100
# JPEG quality of the stored thumbnail. Grey, so about a third of a colour copy.
_THUMB_QUALITY = 85

_DCT: Optional[np.ndarray] = None


@dataclass(frozen=True)
class Print:
    """One photograph for this check: its hashes, and its thumbnail while it is in hand.

    `fingerprint` fills every field. A print read back from `image_prints` has
    the hashes only -- `thumb` is b"" -- because the table no longer keeps the
    picture: the line-up downloads the photograph again from its link, which
    rebuilds the same thumbnail byte for byte (598 of 598, stage, 2026-11-23).
    """

    phash: int
    thumb: bytes
    width: int
    height: int
    # The hashes of parts of the photograph -- see `crop_hashes`. Empty for a
    # print written before they existed; the search then reads the whole only.
    crops: Tuple[int, ...] = ()

    @property
    def has_pixels(self) -> bool:
        """Whether this print carries a thumbnail `match` can line up."""
        return bool(self.thumb)


@dataclass(frozen=True)
class FrameMatch:
    """How two prints line up, and the three numbers the answer was read off.

    `points` -- RANSAC inliers of the similarity fit. `agreement` -- edge
    correlation over the overlap, -1 to 1. `perspective` -- the homography's
    perspective part scaled by the diagonal, only when `points` is large enough
    for it to mean anything. None where a step did not run.
    """

    verdict: Optional[str] = None
    points: int = 0
    agreement: Optional[float] = None
    perspective: Optional[float] = None

    @property
    def same_frame(self) -> bool:
        return self.verdict == SAME_FRAME


def available() -> bool:
    """Whether OpenCV is installed, so `match` can run at all."""
    try:
        import cv2  # noqa: F401
    except Exception:
        return False
    return True


# --- the print ---------------------------------------------------------------------


def _dct_matrix() -> np.ndarray:
    global _DCT
    if _DCT is None:
        k = np.arange(32)
        matrix = np.cos(np.pi * (2 * k[None, :] + 1) * k[:, None] / 64)
        matrix[0] /= np.sqrt(2)
        _DCT = matrix
    return _DCT


def _phash(grey: Image.Image) -> int:
    """63 bits: the 8x8 lowest DCT frequencies of a 32x32 grey, DC dropped.

    Brightness only, so a colour edit does not reach it. The DC term is the
    overall brightness, which a brightness edit moves on its own.
    """
    small = np.asarray(grey.resize((32, 32), Image.LANCZOS), dtype=np.float64)
    matrix = _dct_matrix()
    low = (matrix @ small @ matrix.T)[:8, :8].flatten()[1:]
    value = 0
    for bit in low > np.median(low):
        value = (value << 1) | int(bit)
    return value


def fingerprint(image_bytes: bytes, max_px: int = 640) -> Optional[Print]:
    """The print of one photograph, or None when it cannot be decoded.

    Taken off the photograph as filed, not the upright copy the models saw: both
    halves of this check are indifferent to a quarter turn, and a print that
    depended on the upright step would change whenever that step's answer did.
    """
    try:
        with Image.open(io.BytesIO(image_bytes)) as opened:
            grey = ImageOps.exif_transpose(opened).convert("L")
    except Exception as exc:  # noqa: BLE001 -- an unreadable photograph has no print
        logger.debug("No print for an unreadable image: %s", exc)
        return None
    if grey.width < 16 or grey.height < 16:
        return None
    grey.thumbnail((max_px, max_px), Image.LANCZOS)
    buffer = io.BytesIO()
    grey.save(buffer, "JPEG", quality=_THUMB_QUALITY)
    encoded = buffer.getvalue()
    # The hash of the stored thumbnail as decoded, so the stored hash and the
    # eight `dihedral_hashes` of an upload are taken off the same kind of picture.
    with Image.open(io.BytesIO(encoded)) as stored:
        decoded = stored.convert("L")
        phash = _phash(decoded)
        crops = tuple(crop_hashes(decoded))
    return Print(phash=phash, thumb=encoded, width=grey.width, height=grey.height, crops=crops)


# --- the parts of a photograph, for a cropped copy ----------------------------
#
# The whole-picture hash moves when a copy is cropped: 8% off every side found
# 13 of 120 real visit photos, 15% found none, 20% off one side found 2. So the
# corpus also keeps the hashes of the parts a crop would leave -- the centre,
# each edge, each corner -- and an upload cropped down to one of them matches
# that part. Measured 2026-10-14 on 120 real photos, against the eight turns and
# flips of the edited copy at NEAR_COPY_HASH_BITS = 10:
#
#     centred crops 8% and 15%       13 and 0  ->  119 and 120 of 120
#     one side, 5% to 30%            2 to 110  ->  106 to 120
#     a corner (10%+10%, 20%+15%)    4 and 1   ->  84 and 91
#     unrelated photos matched       0 of 5,000 both ways
#
# A hash only proposes; the pixel line-up decides, so a false proposal costs one
# free comparison and nothing else.

# The share of the thumbnail KEPT by each part.
CROP_CENTRES: Tuple[float, ...] = (0.84, 0.70)
CROP_EDGES: Tuple[float, ...] = (0.90, 0.80, 0.70)
CROP_CORNERS: Tuple[float, ...] = (0.85,)


def crop_hashes(grey: Image.Image) -> List[int]:
    """The hashes of the centre, edge and corner parts of a grey thumbnail. 18 of them."""
    w, h = grey.size
    boxes = []
    for keep in CROP_CENTRES:
        dx, dy = int(w * (1 - keep) / 2), int(h * (1 - keep) / 2)
        boxes.append((dx, dy, w - dx, h - dy))
    for keep in CROP_EDGES:
        cut_w, cut_h = int(w * (1 - keep)), int(h * (1 - keep))
        boxes += [(cut_w, 0, w, h), (0, 0, w - cut_w, h), (0, cut_h, w, h), (0, 0, w, h - cut_h)]
    for keep in CROP_CORNERS:
        cut_w, cut_h = int(w * (1 - keep)), int(h * (1 - keep))
        boxes += [(cut_w, cut_h, w, h), (0, cut_h, w - cut_w, h),
                  (cut_w, 0, w, h - cut_h), (0, 0, w - cut_w, h - cut_h)]
    return [_phash(grey.crop(box)) for box in boxes]


def dihedral_hashes(thumb: bytes) -> List[int]:
    """The hash of a thumbnail in all eight turns and flips, for the corpus search.

    The first is the thumbnail as filed, which is exactly `Print.phash`.
    """
    with Image.open(io.BytesIO(thumb)) as opened:
        grey = opened.convert("L")
    out: List[int] = []
    for base in (grey, ImageOps.mirror(grey)):
        for turn in (None, Image.ROTATE_90, Image.ROTATE_180, Image.ROTATE_270):
            out.append(_phash(base if turn is None else base.transpose(turn)))
    return out


def hamming(left: int, right: int) -> int:
    return int(left ^ right).bit_count()


# --- the match ---------------------------------------------------------------------


def match(upload: Print, candidate: Print, **bars) -> FrameMatch:
    """How the upload lines up with one candidate. Never raises."""
    return match_many(upload, {"one": candidate}, **bars).get("one", FrameMatch())


def match_many(
    upload: Print,
    candidates: Dict[str, Print],
    *,
    min_points: int = 20,
    min_agreement: float = 0.70,
    max_perspective: float = 0.15,
    view_agreement: float = 0.40,
) -> Dict[str, FrameMatch]:
    """How the upload lines up with each candidate, keyed as `candidates` is.

    The upload's keypoints are found once, as filed and mirrored -- ORB survives
    rotation and zoom but not a flip. Never raises: a candidate that cannot be
    matched reads `FrameMatch()`, and so does everything without OpenCV.
    """
    out = {key: FrameMatch() for key in candidates}
    try:
        import cv2
    except Exception:
        return out
    try:
        grey = _decode(cv2, upload.thumb)
        if grey is None:
            return out
        orb = cv2.ORB_create(nfeatures=_FEATURES)
        queries = []
        for query in (grey, np.ascontiguousarray(grey[:, ::-1])):
            points, desc = orb.detectAndCompute(query, None)
            if desc is not None and len(points) >= 8:
                queries.append((query, np.float32([p.pt for p in points]), desc))
        if not queries:
            return out
        matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Frame match could not start: %s", exc)
        return out

    bars = (int(min_points), float(min_agreement), float(max_perspective), float(view_agreement))
    for key, candidate in candidates.items():
        try:
            out[key] = _one(cv2, orb, matcher, queries, candidate, bars)
        except Exception as exc:  # noqa: BLE001 -- a pair that cannot be matched reads "nothing"
            logger.debug("Frame match failed for %s: %s", key, exc)
    return out


def _decode(cv2, thumb: bytes):
    return cv2.imdecode(np.frombuffer(thumb, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)


def _one(cv2, orb, matcher, queries, candidate: Print, bars) -> FrameMatch:
    min_points, min_agreement, max_perspective, view_agreement = bars
    other = _decode(cv2, candidate.thumb)
    if other is None:
        return FrameMatch()
    other_points, other_desc = orb.detectAndCompute(other, None)
    if other_desc is None or len(other_points) < 8:
        return FrameMatch()
    other_xy = np.float32([p.pt for p in other_points])

    best = None
    for query, xy, desc in queries:
        good = [
            first
            for first, second in (
                pair for pair in matcher.knnMatch(desc, other_desc, k=2) if len(pair) == 2
            )
            if first.distance < _RATIO * second.distance
        ]
        if len(good) < 8:
            continue
        source = xy[[one.queryIdx for one in good]]
        target = other_xy[[one.trainIdx for one in good]]
        fit, mask = cv2.estimateAffinePartial2D(
            source, target, method=cv2.RANSAC, ransacReprojThreshold=_REPROJECT_PX
        )
        if fit is None or mask is None:
            continue
        scale = float(np.hypot(fit[0, 0], fit[0, 1]))
        if not _SCALE_RANGE[0] <= scale <= _SCALE_RANGE[1]:
            continue
        inliers = int(mask.sum())
        if best is None or inliers > best[0]:
            best = (inliers, query, fit, source, target)
    if best is None:
        return FrameMatch()

    inliers, query, fit, source, target = best
    if inliers < min_points:
        return FrameMatch(points=inliers)
    agreement = _agreement(cv2, query, other, fit)
    perspective = None
    if inliers >= _PERSPECTIVE_POINTS:
        perspective = _perspective(cv2, query, source, target)

    verdict = None
    if agreement >= min_agreement and (perspective or 0.0) <= max_perspective:
        verdict = SAME_FRAME
    elif agreement >= view_agreement:
        verdict = SAME_VIEW
    return FrameMatch(
        verdict=verdict,
        points=inliers,
        agreement=round(agreement, 4),
        perspective=None if perspective is None else round(perspective, 4),
    )


def _edges(cv2, grey):
    blurred = cv2.GaussianBlur(grey.astype(np.float32), (0, 0), 1.5)
    return cv2.magnitude(
        cv2.Sobel(blurred, cv2.CV_32F, 1, 0), cv2.Sobel(blurred, cv2.CV_32F, 0, 1)
    )


def _agreement(cv2, query, other, fit) -> float:
    """Edge correlation over the overlap, with the sharper image brought to the softer.

    `fit` maps query pixels onto `other`. Whichever of the two holds the content
    at more pixels is blurred to the other's scale and warped into its frame, so
    a screenshot's small photograph is compared with the original at the
    screenshot's resolution rather than against detail it never had.
    """
    scale = float(np.hypot(fit[0, 0], fit[0, 1]))  # `other` pixels per query pixel
    flags = cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP
    if scale >= 1.0:
        base, moving, into = query, other, fit
        sigma = 0.5 * scale
    else:
        base, moving, into = other, query, cv2.invertAffineTransform(fit)
        sigma = 0.5 / scale
    if sigma > 0.6:
        moving = cv2.GaussianBlur(moving, (0, 0), sigma)
    height, width = base.shape
    warped = cv2.warpAffine(moving, into, (width, height), flags=flags)
    valid = cv2.warpAffine(
        np.ones_like(moving, dtype=np.uint8), into, (width, height),
        flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP,
    )
    valid = cv2.erode(valid, np.ones((7, 7), np.uint8)) > 0
    if valid.mean() < _MIN_OVERLAP:
        return 0.0
    left, right = _edges(cv2, base)[valid], _edges(cv2, warped)[valid]
    left, right = left - left.mean(), right - right.mean()
    norm = float(np.sqrt((left * left).sum() * (right * right).sum()))
    return float((left * right).sum() / norm) if norm > 0 else 0.0


def _perspective(cv2, query, source, target) -> Optional[float]:
    homography, _mask = cv2.findHomography(source, target, cv2.RANSAC, _REPROJECT_PX)
    if homography is None or abs(homography[2, 2]) < 1e-12:
        return None
    homography = homography / homography[2, 2]
    return float(abs(homography[2, 0]) + abs(homography[2, 1])) * float(np.hypot(*query.shape[:2]))
