import logging
import time
from threading import Event, Thread
from typing import Callable, Final

import inject
from gi.repository import Adw, Gio, GLib, GObject, Gtk

from cozy.control.artwork_cache import ArtworkCache
from cozy.media.player import Player
from cozy.model.book import Book
from cozy.model.chapter import Chapter
from cozy.report import reporter
from cozy.ui.chapter_element import ChapterElement
from cozy.ui.toaster import ToastNotifier
from cozy.view_model.abs_view_model import AbsViewModel
from cozy.view_model.book_detail_view_model import BookDetailViewModel

log = logging.getLogger(__name__)

ALBUM_ART_SIZE: Final[int] = 256


def call_in_main_thread(*args) -> None:
    # TODO: move this elsewhere, it might come useful
    GLib.MainContext.default().invoke_full(GLib.PRIORITY_DEFAULT_IDLE, *args)


class ChaptersListBox(Adw.PreferencesGroup):
    def __init__(self, title: str):
        super().__init__()
        self.set_title(title)

    def add_chapter(self, chapter: Chapter, callback: Callable[[None], None]):
        chapter_element = ChapterElement(chapter)
        chapter_element.connect("play-pause-clicked", callback)
        self.add(chapter_element)
        return chapter_element


@Gtk.Template.from_resource("/com/github/geigi/cozy/ui/book_detail.ui")
class BookDetailView(Adw.NavigationPage):
    __gtype_name__ = "BookDetail"

    play_button: Gtk.Button = Gtk.Template.Child()
    play_icon: Adw.ButtonContent = Gtk.Template.Child()

    book_label: Gtk.Label = Gtk.Template.Child()
    author_label: Gtk.Label = Gtk.Template.Child()
    total_label: Gtk.Label = Gtk.Template.Child()
    progress_label: Gtk.Label = Gtk.Template.Child()

    book_progress_bar: Gtk.ProgressBar = Gtk.Template.Child()

    download_box: Gtk.Box = Gtk.Template.Child()
    download_progress_bar: Gtk.ProgressBar = Gtk.Template.Child()
    download_progress_label: Gtk.Label = Gtk.Template.Child()

    content_switcher: Gtk.StackSwitcher = Gtk.Template.Child()
    content_stack: Gtk.Stack = Gtk.Template.Child()
    details_list: Gtk.ListBox = Gtk.Template.Child()
    status_row: Adw.ActionRow = Gtk.Template.Child()
    series_row: Adw.ActionRow = Gtk.Template.Child()
    publisher_row: Adw.ActionRow = Gtk.Template.Child()
    published_year_row: Adw.ActionRow = Gtk.Template.Child()
    language_row: Adw.ActionRow = Gtk.Template.Child()
    asin_row: Adw.ActionRow = Gtk.Template.Child()
    description_label: Gtk.Label = Gtk.Template.Child()

    album_art: Gtk.Picture = Gtk.Template.Child()
    album_art_container: Gtk.Stack = Gtk.Template.Child()
    fallback_icon: Gtk.Image = Gtk.Template.Child()

    unavailable_banner: Adw.Banner = Gtk.Template.Child()

    chapters_stack: Gtk.Stack = Gtk.Template.Child()
    chapter_list_container: Gtk.Box = Gtk.Template.Child()

    menu_section: Gio.MenuModel = Gtk.Template.Child()

    book_title = GObject.Property(type=str)

    _view_model: BookDetailViewModel = inject.attr(BookDetailViewModel)
    _player: Player = inject.attr(Player)
    _abs_view_model: AbsViewModel = inject.attr(AbsViewModel)
    _artwork_cache: ArtworkCache = inject.attr(ArtworkCache)
    _toaster: ToastNotifier = inject.attr(ToastNotifier)

    _current_selected_chapter: ChapterElement | None = None
    _download_toast_shown: bool = False

    def __init__(self):
        super().__init__()

        self._chapters_event = Event()
        self._chapters_thread: Thread | None = None
        self._chapters_job_locked = False

        self._chapter_listboxes: list[ChaptersListBox] = []
        self._chapter_elements: list[ChapterElement] = []
        self._extra_metadata_rows: list[Adw.ActionRow] = []

        self._connect_view_model()
        self._connect_widgets()

        menu_action_group = Gio.SimpleActionGroup()
        self.insert_action_group("book_overview", menu_action_group)

        self.available_offline_action = Gio.SimpleAction.new_stateful(
            "download", None, GLib.Variant.new_boolean(False)
        )
        self.available_offline_action.connect("change-state", self._download_switch_changed)
        menu_action_group.add_action(self.available_offline_action)

    def _connect_view_model(self):
        self._view_model.bind_to("book", self._on_book_changed)
        self._view_model.bind_to("playing", self._on_play_changed)
        self._view_model.bind_to("is_book_available", self._on_book_available_changed)
        self._view_model.bind_to("downloaded", self._on_downloaded_changed)
        self._view_model.bind_to("download_progress", self._on_download_progress_changed)
        self._view_model.add_listener(self._on_view_model_event)
        self._view_model.bind_to("current_chapter", self._on_current_chapter_changed)
        self._view_model.bind_to("length", self._on_length_changed)
        self._view_model.bind_to("progress", self._on_progress_changed)
        self._view_model.bind_to("playback_speed", self._on_progress_changed)
        self._view_model.bind_to("lock_ui", self._on_lock_ui_changed)

    def _connect_widgets(self):
        self.play_button.connect("clicked", self._play_book_clicked)
        self.connect("showing", self._refresh_page)

    def _refresh_page(self, *_):
        # should probably combine with _on_book_changed later
        self._on_progress_changed()

    def _on_book_changed(self):
        book = self._view_model.book

        if not book:
            message = "ViewModel book was None."
            log.warning(message)
            reporter.warning("BookDetailView", message)
            return

        self._chapters_event.clear()

        self.chapters_stack.set_visible_child_name("chapters_loader")
        self._display_chapters(book)

        self._current_selected_chapter = None
        self._download_toast_shown = False

        self.total_label.set_text(_("Loading…"))
        self.unavailable_banner.set_revealed(False)

        self.book_title = book.name
        self.author_label.set_text(book.author)

        self._set_cover_image(book)
        self._on_progress_changed()
        self._display_external_section()
        self._display_details(book)
        self._setup_menu(book)
        self._reset_content_tabs(book)

    def _reset_content_tabs(self, book: Book):
        self.content_stack.set_visible_child_name("details" if book.has_details else "chapters")

    def _display_details(self, book: Book):
        self.content_switcher.set_visible(book.has_details)

        if not book.has_details:
            return

        self.status_row.set_subtitle(book.status_text)
        self.status_row.set_visible(True)

        rows = (
            (self.series_row, book.series_text),
            (self.publisher_row, book.publisher),
            (self.published_year_row, str(book.published_year or "")),
            (self.language_row, book.language),
            (self.asin_row, book.asin),
        )

        for row, value in rows:
            row.set_subtitle(value)
            row.set_visible(bool(value))

        self._display_extra_metadata(book)
        self.details_list.set_visible(True)
        self.description_label.set_label(book.description)
        self.description_label.set_visible(bool(book.description))

    def _display_extra_metadata(self, book: Book):
        for row in self._extra_metadata_rows:
            self.details_list.remove(row)

        self._extra_metadata_rows = []
        last_row = self.asin_row

        for label, value in book.extra_metadata:
            row = Adw.ActionRow(title=label, subtitle=value)
            self.details_list.append(row)
            self._extra_metadata_rows.append(row)
            last_row = row

        if self._extra_metadata_rows:
            self.details_list.remove(last_row)
            self.details_list.append(last_row)

    def _setup_menu(self, book):
        self.menu_section.remove_all()

        if self._view_model.is_book_remote:
            return

        open_in_files_item = Gio.MenuItem.new(_("Open in Files"))
        remove_item = Gio.MenuItem.new(_("Remove from Library"))

        open_in_files_item.set_action_and_target_value(
            "app.jump_to_book_folder", GLib.Variant.new_int16(book.id)
        )
        remove_item.set_action_and_target_value("app.remove_book", GLib.Variant.new_int16(book.id))

        self.menu_section.append_item(open_in_files_item)
        self.menu_section.append_item(remove_item)

    def _on_play_changed(self):
        playing = self._view_model.playing

        if playing:
            self.play_icon.set_icon_name("media-playback-pause-symbolic")
            self.play_icon.set_label(_("Pause"))
        else:
            self.play_icon.set_icon_name("media-playback-start-symbolic")
            if not self._view_model.progress_percent:
                self.play_icon.set_label(_("Start"))
            else:
                self.play_icon.set_label(_("Resume"))

        if self._current_selected_chapter:
            self._current_selected_chapter.set_playing(playing)
        else:
            log.error("_current_selected_chapter is null. Skipping...")
            reporter.error(
                "book_detail_view",
                "_current_selected_chapter was NULL. No play/pause chapter icon was changed",
            )

    def _on_book_available_changed(self):
        self.unavailable_banner.set_revealed(not self._view_model.is_book_available)

    def _on_current_chapter_changed(self):
        if self._current_selected_chapter:
            self._current_selected_chapter.deselect()
            self._current_selected_chapter.set_playing(False)

        current_chapter = self._view_model.current_chapter

        for child in self._chapter_elements:
            if child.chapter == current_chapter:
                self._current_selected_chapter = child
                child.select()
                child.set_playing(self._view_model.playing)
                break

    def _on_length_changed(self):
        self.total_label.set_text(self._view_model.total_text)

    def _on_progress_changed(self):
        self.progress_label.set_text(self._view_model.progress_text)
        self.book_progress_bar.set_fraction(self._view_model.progress_percent)

    def _on_lock_ui_changed(self):
        self.available_offline_action.set_enabled(not self._view_model.lock_ui)

    def _on_chapters_displayed(self):
        self.total_label.set_text(self._view_model.total_text)
        self.total_label.set_visible(True)
        self._on_download_progress_changed()

        self._on_current_chapter_changed()
        self._on_play_changed()
        self._on_book_available_changed()

        self.chapters_stack.set_visible_child_name("chapters_wrapper")

    def _display_chapters(self, book):
        self._chapters_event.clear()

        # The job might be running on another thread. Attempt to cancel it first, wait a while and trigger the new one.
        self._interrupt_chapters_jobs()
        time.sleep(0.05)

        # This is done on a the UI thread to prevent chapters from the previous
        # book flashing before the new chapters are ready
        self._clear_chapters()
        self._chapters_job_locked = False
        self._chapters_thread = Thread(
            target=self._render_chapters, args=[book, self._on_chapters_displayed]
        )
        self._chapters_thread.start()

    def _clear_chapters(self) -> None:
        for listbox in self._chapter_listboxes:
            call_in_main_thread(self.chapter_list_container.remove, listbox)

        self._chapter_elements.clear()
        self._chapter_listboxes.clear()

    def _render_chapters(self, book: Book, callback: Callable) -> None:
        if book.id != self._view_model.book.id:
            return

        multiple_disks = self._view_model.disk_count > 1
        disk_number = -1

        if not multiple_disks:
            call_in_main_thread(self._add_section, _("Chapters"))

        for chapter in book.chapters:
            if self._chapters_job_locked:
                # Rendering was cancelled
                return self._clear_chapters()

            if multiple_disks and disk_number != chapter.disk:
                disk_number = chapter.disk
                section_title = _("Disc {disk_number}").format(disk_number=disk_number)
                call_in_main_thread(self._add_section, section_title)

            call_in_main_thread(self._add_chapter, chapter)

            # TODO We need a timeout value
            # Wait until the chapter is displayed
            self._chapters_event.wait()
            self._chapters_event.clear()

        call_in_main_thread(callback)

    def _add_section(self, title: str) -> ChaptersListBox:
        listbox = ChaptersListBox(title)
        self.chapter_list_container.append(listbox)
        self._chapter_listboxes.append(listbox)

    def _add_chapter(self, chapter: Chapter):
        current_listbox = self._chapter_listboxes[-1]
        element = current_listbox.add_chapter(chapter, self._play_chapter_clicked)
        self._chapter_elements.append(element)
        self._chapters_event.set()

    def _display_external_section(self):
        external = self._view_model.is_book_external or self._view_model.is_book_remote
        self.available_offline_action.set_enabled(external)

        if external:
            self.available_offline_action.handler_block_by_func(self._download_switch_changed)
            self.available_offline_action.set_state(
                GLib.Variant.new_boolean(self._view_model.book.offline)
            )
            self.available_offline_action.handler_unblock_by_func(self._download_switch_changed)

    def _set_cover_image(self, book: Book):

        paintable = self._artwork_cache.get_cover_paintable(
            book, self.get_scale_factor(), ALBUM_ART_SIZE
        )

        if paintable:
            self.album_art.set_paintable(paintable)
            self.album_art.set_overflow(True)
            self.album_art_container.set_visible_child(self.album_art)
        else:
            self.album_art_container.set_visible_child(self.fallback_icon)

    def _interrupt_chapters_jobs(self):
        self._chapters_job_locked = True

        if self._chapters_thread:
            self._chapters_thread.join(timeout=0.2)

    def _on_view_model_event(self, event: str, message) -> None:
        if event == "insufficient-space" and isinstance(message, str):
            self._toaster.show(message)

    def _on_downloaded_changed(self):
        book = self._view_model.book

        if self._download_toast_shown or not book or not book.offline or not book.downloaded:
            return

        self._download_toast_shown = True
        self._toaster.show(_("{book_title} is now available offline").format(book_title=book.name))

    def _on_download_progress_changed(self):
        progress = self._view_model.download_progress

        if progress is None:
            self.download_box.set_visible(False)
            return

        self.download_progress_bar.set_fraction(progress)
        self.download_progress_label.set_text(self._view_model.download_progress_text)
        self.download_box.set_visible(True)

    def _download_switch_changed(self, action, value):
        action.set_state(value)
        self._download_toast_shown = False
        self._view_model.download_book(value.get_boolean())

    def _play_chapter_clicked(self, _, chapter: Chapter):
        self._view_model.play_chapter(chapter)

    def _play_book_clicked(self, _):
        if self._player.playing:
            self._view_model.play_book()
            return

        self._abs_view_model.sync_progress_then(self._view_model.play_book)
