import logging
from pathlib import Path

import inject
from gi.repository import GLib

from cozy.architecture.event_sender import EventSender
from cozy.architecture.observable import Observable
from cozy.media.player import Player
from cozy.media.subtitles import SubtitleTrack, find_subtitle_file, load_subtitle_track
from cozy.settings import ApplicationSettings

log = logging.getLogger("subtitle_view_model")

SUBTITLE_UPDATE_INTERVAL_MS = 200
SUBTITLE_CACHE_SIZE = 16


class SubtitleViewModel(Observable, EventSender):
    _player: Player = inject.attr(Player)
    _app_settings: ApplicationSettings = inject.attr(ApplicationSettings)

    def __init__(self):
        super().__init__()
        super(Observable, self).__init__()

        self._track: SubtitleTrack | None = None
        self._track_path: Path | None = None
        self._audio_path: Path | None = None
        self._text: str = ""
        self._timer_id: int | None = None
        self._cache: dict[Path, tuple[int, SubtitleTrack]] = {}

        self._player.add_listener(self._on_player_event)
        self._app_settings.add_listener(self._on_app_settings_changed)

        self._load_subtitles_for_current_chapter()

    @property
    def enabled(self) -> bool:
        return self._app_settings.show_subtitles

    @enabled.setter
    def enabled(self, new_value: bool):
        self._app_settings.show_subtitles = new_value
        self._update_text()
        self._notify("enabled")

    @property
    def available(self) -> bool:
        return self._track is not None and not self._track.is_empty

    @property
    def subtitle_path(self) -> Path | None:
        return self._track_path

    @property
    def text(self) -> str:
        return self._text

    def refresh(self):
        """Recalculate the visible subtitle from the current playback position."""
        self._update_text()

    def _on_player_event(self, event: str, _):
        if event == "chapter-changed":
            self._load_subtitles_for_current_chapter()
        elif event == "play":
            self._start_timer()
            self._update_text()
        elif event == "pause":
            self._update_text()
        elif event == "stop":
            self._clear_subtitles()

    def _on_app_settings_changed(self, event: str, _):
        if event != "show-subtitles":
            return

        self._update_text()
        self._notify("enabled")

    def _load_subtitles_for_current_chapter(self):
        chapter = self._player.loaded_chapter

        if chapter is None or not chapter.file:
            self._clear_subtitles()
            return

        audio_path = Path(chapter.file)

        if audio_path == self._audio_path:
            self._start_timer()
            self._update_text()
            return

        self._audio_path = audio_path
        self._track = None
        self._track_path = None

        subtitle_path = find_subtitle_file(audio_path)

        if subtitle_path is None:
            log.debug("No subtitle file found for %s", audio_path)
        else:
            try:
                self._track = self._load_track(subtitle_path)
                self._track_path = subtitle_path
                log.info("Loaded subtitles from %s", subtitle_path)
            except OSError as error:
                log.warning("Could not read subtitle file %s: %s", subtitle_path, error)
            except Exception as error:  # noqa: BLE001
                log.warning("Could not parse subtitle file %s: %s", subtitle_path, error)

        self._notify("available")
        self._start_timer()
        self._update_text()

    def _load_track(self, path: Path) -> SubtitleTrack:
        try:
            modified = path.stat().st_mtime_ns
        except OSError:
            modified = 0

        cached = self._cache.get(path)

        if cached is not None and cached[0] == modified:
            return cached[1]

        track = load_subtitle_track(path)

        if len(self._cache) >= SUBTITLE_CACHE_SIZE:
            self._cache.pop(next(iter(self._cache)))

        self._cache[path] = (modified, track)

        return track

    def _start_timer(self):
        if self._timer_id is not None or self._player.loaded_chapter is None:
            return

        self._timer_id = GLib.timeout_add(SUBTITLE_UPDATE_INTERVAL_MS, self._on_timer)

    def _stop_timer(self):
        if self._timer_id is None:
            return

        GLib.source_remove(self._timer_id)
        self._timer_id = None

    def _on_timer(self) -> bool:
        if self._player.loaded_chapter is None:
            self._timer_id = None
            return GLib.SOURCE_REMOVE

        self._update_text()

        return GLib.SOURCE_CONTINUE

    def _clear_subtitles(self):
        self._stop_timer()

        self._audio_path = None
        self._track = None
        self._track_path = None

        self._notify("available")
        self._set_text("")

    def _update_text(self):
        if not self.enabled or self._track is None:
            self._set_text("")
            return

        text = self._track.text_at(self._player.position) or ""
        self._set_text(text)

    def _set_text(self, text: str):
        if text == self._text:
            return

        self._text = text
        self._notify("text")
