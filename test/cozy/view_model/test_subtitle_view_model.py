from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import inject
import pytest

from cozy.media.player import Player
from cozy.settings import ApplicationSettings


@pytest.fixture
def player():
    player = MagicMock(spec=Player)
    player.loaded_chapter = None
    player.position = 0
    return player


@pytest.fixture
def app_settings():
    settings = MagicMock(spec=ApplicationSettings)
    settings.show_subtitles = True
    return settings


@pytest.fixture(autouse=True)
def setup_inject(player, app_settings):
    inject.clear_and_configure(
        lambda binder: binder.bind_to_constructor(Player, lambda: player).bind_to_constructor(
            ApplicationSettings, lambda: app_settings
        )
    )

    yield
    inject.clear()


@pytest.fixture(autouse=True)
def disable_glib_timer(mocker):
    mocker.patch("cozy.view_model.subtitle_view_model.GLib.timeout_add", return_value=1)
    mocker.patch("cozy.view_model.subtitle_view_model.GLib.source_remove")


def _create_subtitle_file(tmp_path: Path) -> Path:
    subtitle = tmp_path / "chapter.srt"
    subtitle.write_text("1\n00:00:01,000 --> 00:00:03,000\nHello subtitle\n", encoding="utf-8")
    return subtitle


def test_no_subtitle_is_shown_without_loaded_chapter():
    from cozy.view_model.subtitle_view_model import SubtitleViewModel

    view_model = SubtitleViewModel()

    assert view_model.available is False
    assert view_model.text == ""


def test_subtitle_is_shown_at_current_position(tmp_path: Path, player: MagicMock):
    from cozy.view_model.subtitle_view_model import SubtitleViewModel

    subtitle = _create_subtitle_file(tmp_path)
    player.loaded_chapter = SimpleNamespace(file=str(tmp_path / "chapter.mp3"))

    view_model = SubtitleViewModel()
    player.position = 2_000_000_000
    view_model.refresh()

    assert view_model.available is True
    assert view_model.subtitle_path == subtitle
    assert view_model.text == "Hello subtitle"

    player.position = 500_000_000
    view_model.refresh()
    assert view_model.text == ""

    player.position = 3_000_000_000
    view_model.refresh()
    assert view_model.text == ""


def test_disabling_subtitles_hides_current_text(tmp_path: Path, player: MagicMock):
    from cozy.view_model.subtitle_view_model import SubtitleViewModel

    _create_subtitle_file(tmp_path)
    player.loaded_chapter = SimpleNamespace(file=str(tmp_path / "chapter.mp3"))
    player.position = 2_000_000_000

    view_model = SubtitleViewModel()
    assert view_model.text == "Hello subtitle"

    view_model.enabled = False

    assert view_model.enabled is False
    assert view_model.text == ""


def test_stop_event_clears_subtitles(tmp_path: Path, player: MagicMock):
    from cozy.view_model.subtitle_view_model import SubtitleViewModel

    _create_subtitle_file(tmp_path)
    player.loaded_chapter = SimpleNamespace(file=str(tmp_path / "chapter.mp3"))
    player.position = 2_000_000_000

    view_model = SubtitleViewModel()
    view_model._on_player_event("stop", None)

    assert view_model.available is False
    assert view_model.text == ""
