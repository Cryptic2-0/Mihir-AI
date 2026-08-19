"""Unit tests for the on-disk image store and id safety rules."""
import pytest

from app.core.image_store import (
    InvalidImageIdError,
    LocalImageStore,
    content_id,
    extension_for,
    validate_image_id,
)
from tests.conftest import make_image


@pytest.mark.parametrize("good", ["a", "img-1", "IMG_2", "a" * 128, "0abc"])
def test_valid_ids_accepted(good):
    assert validate_image_id(good) == good


@pytest.mark.parametrize(
    "bad",
    [
        "", "..", "../x", "a/b", "a\\b", "a.b", "-leading", "_leading",
        "with space", "a" * 129, "a;b", "a*b", "a?b", "nul\x00byte",
    ],
)
def test_unsafe_ids_rejected(bad):
    """Ids become filenames -- dots, separators and traversal must all fail."""
    with pytest.raises(InvalidImageIdError):
        validate_image_id(bad)


def test_content_id_is_stable_and_distinct():
    a, b = make_image(colour=(1, 2, 3)), make_image(colour=(4, 5, 6))
    assert content_id(a) == content_id(a)
    assert content_id(a) != content_id(b)
    assert content_id(a).startswith("img-")


def test_extension_for_known_types():
    assert extension_for("image/jpeg") == ".jpg"
    assert extension_for("image/png") == ".png"
    assert extension_for("image/webp") == ".webp"


def test_save_and_read_back(tmp_path):
    store = LocalImageStore(root=str(tmp_path))
    data = make_image()
    filename = store.save("img-1", data, "image/png")

    assert filename == "img-1.png"
    assert store.exists("img-1")
    assert store.path_for("img-1").read_bytes() == data


def test_save_replaces_previous_format(tmp_path):
    """Re-saving as a different type must not leave the stale file behind."""
    store = LocalImageStore(root=str(tmp_path))
    store.save("img-1", make_image(fmt="PNG"), "image/png")
    store.save("img-1", make_image(fmt="JPEG"), "image/jpeg")

    files = sorted(p.name for p in tmp_path.iterdir())
    assert files == ["img-1.jpg"]


def test_missing_id_has_no_path(tmp_path):
    store = LocalImageStore(root=str(tmp_path))
    assert store.path_for("nope") is None
    assert store.exists("nope") is False


def test_delete(tmp_path):
    store = LocalImageStore(root=str(tmp_path))
    store.save("img-1", make_image(), "image/png")
    assert store.delete("img-1") is True
    assert store.delete("img-1") is False


def test_traversal_id_cannot_reach_outside_root(tmp_path):
    """A traversal attempt must not read or write beyond the storage root."""
    outside = tmp_path / "secret.txt"
    outside.write_text("classified")
    store = LocalImageStore(root=str(tmp_path / "images"))

    assert store.path_for("../secret") is None
    assert store.exists("../secret") is False
    with pytest.raises(InvalidImageIdError):
        store.save("../secret", b"overwritten", "image/png")

    assert outside.read_text() == "classified"


def test_ids_with_shared_prefix_do_not_collide(tmp_path):
    store = LocalImageStore(root=str(tmp_path))
    store.save("img", make_image(colour=(1, 1, 1)), "image/png")
    store.save("img-1", make_image(colour=(2, 2, 2)), "image/png")

    assert store.path_for("img").name == "img.png"
    assert store.path_for("img-1").name == "img-1.png"


def test_the_same_id_saved_concurrently_does_not_lose_a_copy(tmp_path):
    """Regression: an id is a content hash, so one photograph submitted twice in
    a batch is two threads writing one path at once.

    Opened in place that is a torn file on POSIX and a hard sharing violation on
    Windows -- `[WinError 32] the process cannot access the file because it is
    being used by another process` -- and the save that lost simply did not
    happen, while the caller was told it had.
    """
    import concurrent.futures

    store = LocalImageStore(root=str(tmp_path))
    data = make_image(colour=(60, 60, 60))

    def save(_index):
        return store.save("img-shared", data, "image/png")

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        names = list(pool.map(save, range(24)))

    assert names == ["img-shared.png"] * 24
    assert store.path_for("img-shared").read_bytes() == data
    # No half-written temporaries left behind, and nothing servable but the image.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["img-shared.png"]


def test_a_format_change_replaces_the_old_file(tmp_path):
    """The stale-extension sweep runs after the rename, so it must not eat the
    file it just wrote."""
    store = LocalImageStore(root=str(tmp_path))
    store.save("img-fmt", make_image(colour=(1, 1, 1), fmt="PNG"), "image/png")
    store.save("img-fmt", make_image(colour=(2, 2, 2), fmt="JPEG"), "image/jpeg")

    assert store.path_for("img-fmt").name == "img-fmt.jpg"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["img-fmt.jpg"]
