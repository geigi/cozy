from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

import inject
import pytest
from PIL import Image

from cozy.control.artwork_cache import ArtworkCache
from cozy.media.importer import Importer
from cozy.settings import ApplicationSettings


@pytest.fixture
def cache():
    settings = Mock(prefer_external_cover=True)
    inject.clear_and_configure(
        lambda binder: binder.bind(Importer, Mock()).bind(ApplicationSettings, settings)
    )
    yield ArtworkCache()
    inject.clear()


@pytest.fixture
def book(tmp_path):
    return SimpleNamespace(name="Book", chapters=[SimpleNamespace(file=tmp_path / "book.mp3")], cover=None)


def test_corrupt_cover_is_skipped(cache, book, tmp_path):
    (tmp_path / "cover.jpg").write_bytes(b"not an image")

    assert cache._load_cover_image(book) is None


def test_truncated_cover_falls_back_to_embedded_art(cache, book, tmp_path):
    cover = tmp_path / "cover.jpg"
    Image.new("RGB", (64, 64)).save(cover)
    # Keep the JPEG header intact so the error occurs when Pillow decodes the pixels.
    cover.write_bytes(cover.read_bytes()[:-10])
    embedded = BytesIO()
    Image.new("RGB", (16, 16)).save(embedded, format="PNG")
    book.cover = embedded.getvalue()

    image = cache._load_cover_image(book)

    assert image.size == (16, 16)


def test_valid_external_cover_can_be_resized(cache, book, tmp_path):
    Image.new("RGB", (64, 64)).save(tmp_path / "cover.png")

    image = cache._load_cover_image(book)
    image.thumbnail((32, 32))

    assert image.size == (32, 32)

def test_truncated_embedded_art_falls_back_to_external_cover(cache, book, tmp_path):
    cache._app_settings.prefer_external_cover = False
    embedded = BytesIO()
    Image.new("RGB", (64, 64)).save(embedded, format="JPEG")
    book.cover = embedded.getvalue()[:-10]
    Image.new("RGB", (16, 16)).save(tmp_path / "cover.png")

    with patch("cozy.control.artwork_cache.reporter.warning"):
        image = cache._load_cover_image(book)

    assert image.size == (16, 16)

def test_invalid_cover_does_not_hide_another_external_cover(cache, book, tmp_path):
    broken = tmp_path / "cover.jpg"
    broken.write_bytes(b"not an image")
    valid = tmp_path / "cover.png"
    Image.new("RGB", (16, 16)).save(valid)

    with patch("cozy.control.artwork_cache.Path.glob", return_value=[broken, valid]):
        image = cache._load_cover_image(book)

    assert image.size == (16, 16)
