import logging
from threading import Thread
from typing import Callable, Optional

import inject
import requests
from gi.repository import GLib

from cozy.architecture.event_sender import EventSender
from cozy.architecture.observable import Observable
from cozy.control import secrets
from cozy.control.offline_cache import OfflineCache
from cozy.db.abs_server import AudiobookshelfBook, AudiobookshelfServer
from cozy.media.player import Player
from cozy.model.library import Library
from cozy.server.abs_importer import AbsImporter
from cozy.server.audiobookshelf_client import AudiobookshelfClient, AudiobookshelfError
from cozy.view_model.library_view_model import LibraryViewModel

log = logging.getLogger("abs_view_model")

PLAY_CHECK_TIMEOUT = 1.5


class AbsViewModel(Observable, EventSender):
    _library: Library = inject.attr(Library)
    _library_view_model: LibraryViewModel = inject.attr(LibraryViewModel)
    _offline_cache: OfflineCache = inject.attr(OfflineCache)
    _player: Player = inject.attr(Player)

    def __init__(self) -> None:
        super().__init__()
        super(Observable, self).__init__()

        self._progress_sync_running = False
        self._play_check_running = False

    @property
    def servers(self) -> list[AudiobookshelfServer]:
        return list(AudiobookshelfServer.select())

    def add_server(
        self,
        name: str,
        url: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        token: Optional[str] = None,
    ) -> Optional[str]:
        client = AudiobookshelfClient(url, token=token, username=username, password=password)
        server = AudiobookshelfServer(name=name, url=url)

        try:
            real_token = client.authorize()
            library_id = self._default_book_library(client)
        except (AudiobookshelfError, KeyError, requests.RequestException) as e:
            log.error("Could not add server %s: %s", url, e)
            return str(e)

        server.save()
        secrets.store_server_token(server.id, real_token)
        server.username = username
        server.library_id = library_id
        server.save()

        self._notify("servers")
        return None

    def sync(self, server: AudiobookshelfServer, force: bool = False) -> None:
        Thread(target=self._sync_background, args=(server.id, force), name="AbsSyncThread").start()

    def remove(self, server: AudiobookshelfServer) -> None:
        for mapping in AudiobookshelfBook.select().where(AudiobookshelfBook.server == server.id):
            book = next((b for b in self._library.books if b.id == mapping.book_id), None)
            if book is not None:
                book.remove(delete_db_objects=True)
            mapping.delete_instance()

        secrets.clear_server_token(server.id)
        server.delete_instance()

        self._notify("servers")

    def _sync_background(self, server_id: int, force: bool = False) -> None:
        server = AudiobookshelfServer.get_or_none(server_id)
        if server is None:
            return

        token = secrets.get_server_token(server.id)
        client = AudiobookshelfClient(server.url, token=token)

        def report_progress(value: float) -> None:
            self.emit_event_main_thread("sync-progress", value)

        try:
            result = AbsImporter(client, server).sync(
                progress_callback=report_progress, force=force
            )
        except (AudiobookshelfError, requests.RequestException) as e:
            log.error("Sync failed for server %s: %s", server.url, e)
            self.emit_event_main_thread("sync-failed", str(e))
            return

        self._apply_offline_cache_changes(result)
        self.emit_event_main_thread("sync-finished", (server, result, force))
        GLib.idle_add(self._library_view_model.refresh_books)

    def sync_progress(self) -> None:
        if self._progress_sync_running or not self.servers:
            return

        self._progress_sync_running = True
        Thread(target=self._sync_progress_background, name="AbsProgressThread").start()

    def sync_progress_then(self, callback: Callable[[], None]) -> None:
        if not self.servers or self._play_check_running:
            callback()
            return

        self._play_check_running = True
        Thread(
            target=self._sync_progress_before_playback,
            args=(callback,),
            name="AbsPlayCheckThread",
            daemon=True,
        ).start()

    def _sync_progress_before_playback(self, callback: Callable[[], None]) -> None:
        updated_book_ids = self._fetch_progress(timeout=PLAY_CHECK_TIMEOUT, attempts=1)
        GLib.idle_add(self._start_playback, callback, updated_book_ids)

    def _sync_progress_background(self) -> None:
        updated_book_ids = self._fetch_progress()
        GLib.idle_add(self._apply_progress_sync, updated_book_ids)

    def _fetch_progress(self, **kwargs) -> list[int]:
        updated_book_ids: list[int] = []

        for server in self.servers:
            token = secrets.get_server_token(server.id)
            client = AudiobookshelfClient(server.url, token=token)

            try:
                updated_book_ids.extend(AbsImporter(client, server).sync_progress(**kwargs))
            except (AudiobookshelfError, requests.RequestException) as e:
                log.warning("Could not read the playback progress from %s: %s", server.url, e)

        return updated_book_ids

    def _start_playback(self, callback: Callable[[], None], updated_book_ids: list[int]) -> bool:
        self._play_check_running = False
        self._apply_progress_changes(updated_book_ids)
        callback()
        return False

    def _apply_progress_sync(self, updated_book_ids: list[int]) -> bool:
        self._progress_sync_running = False
        self._apply_progress_changes(updated_book_ids)
        return False

    def _apply_progress_changes(self, updated_book_ids: list[int]) -> None:
        if not updated_book_ids:
            return

        log.info("Updated the playback position of %d books", len(updated_book_ids))
        self._library_view_model.refresh_books()
        self._player.refresh_book_position()

    def _apply_offline_cache_changes(self, result) -> None:
        self._offline_cache.forget_cached_files(result.removed_cached_files)

        for book_id in result.changed_books:
            book = next((book for book in self._library.books if book.id == book_id), None)
            if book is None or not book.offline:
                continue

            book.downloaded = False
            self._offline_cache.add(book)

    @staticmethod
    def _default_book_library(client: AudiobookshelfClient) -> str:
        libraries = client.get_libraries()
        book_libraries = [library for library in libraries if library.get("mediaType") == "book"]
        default = book_libraries or libraries
        return default[0]["id"] if default else ""
