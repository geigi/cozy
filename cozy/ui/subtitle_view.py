import inject
from gi.repository import Gtk

from cozy.view_model.subtitle_view_model import SubtitleViewModel


@Gtk.Template.from_resource("/com/github/geigi/cozy/ui/subtitle_view.ui")
class SubtitleView(Gtk.Revealer):
    __gtype_name__ = "SubtitleView"

    subtitle_label: Gtk.Label = Gtk.Template.Child()

    _view_model: SubtitleViewModel = inject.attr(SubtitleViewModel)

    def __init__(self, main_window_builder: Gtk.Builder):
        super().__init__()

        subtitle_container: Gtk.Box = main_window_builder.get_object("subtitle_container")
        subtitle_container.append(self)

        self._view_model.bind_to("text", self._on_text_changed)
        self._on_text_changed()

    def _on_text_changed(self):
        text = self._view_model.text
        self.subtitle_label.set_text(text)
        self.set_reveal_child(bool(text))
