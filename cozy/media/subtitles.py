import html
import logging
import os
import re
from bisect import bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("subtitles")

SUBTITLE_EXTENSION = ".srt"

_TIMESTAMP_RE = re.compile(
    r"^(?:(?P<hours>\d{1,3}):)?(?P<minutes>\d{1,2}):(?P<seconds>\d{1,2})"
    r"(?:[,.](?P<fraction>\d{1,6}))?$"
)
_HTML_TAG_RE = re.compile(r"<[^>]*>")
_ASS_TAG_RE = re.compile(r"\{\\[^}]*\}")
_LANGUAGE_TAG_RE = re.compile(r"^[a-z]{2,3}(?:[-_][a-z0-9]{2,8})*$", re.IGNORECASE)
_SUBTITLE_FOLDER_NAMES = ("subtitles", "subs")


@dataclass(frozen=True)
class SubtitleCue:
    """A single subtitle entry with nanosecond based timestamps."""

    start: int
    end: int
    text: str

    def contains(self, position: int) -> bool:
        return self.start <= position < self.end


class SubtitleTrack:
    """A parsed subtitle file which can be queried by playback position."""

    def __init__(self, cues: Sequence[SubtitleCue], path: Path | None = None):
        self.path = path
        self.cues = tuple(sorted(cues, key=lambda cue: cue.start))
        self._starts = [cue.start for cue in self.cues]

    def text_at(self, position: int) -> str | None:
        """Return the subtitle text for the given position in nanoseconds."""
        if not self.cues or position < 0:
            return None

        index = bisect_right(self._starts, position) - 1

        while index >= 0:
            cue = self.cues[index]

            if cue.contains(position):
                return cue.text

            index -= 1

        return None

    @property
    def is_empty(self) -> bool:
        return not self.cues


def _decode_subtitle_bytes(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")

    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue

    return raw.decode("utf-8", errors="replace")


def _parse_timestamp(value: str) -> int | None:
    match = _TIMESTAMP_RE.match(value.strip())

    if not match:
        return None

    hours = int(match.group("hours") or 0)
    minutes = int(match.group("minutes"))
    seconds = int(match.group("seconds"))
    fraction = match.group("fraction") or ""

    fraction_ns = int(fraction) * 10 ** (9 - len(fraction)) if fraction else 0
    total_seconds = hours * 3600 + minutes * 60 + seconds

    return total_seconds * 1_000_000_000 + fraction_ns


def _parse_timing_line(line: str) -> tuple[int, int] | None:
    if "-->" not in line:
        return None

    start_value, end_value = line.split("-->", maxsplit=1)
    end_value = end_value.strip().split(maxsplit=1)[0] if end_value.strip() else ""
    start = _parse_timestamp(start_value)
    end = _parse_timestamp(end_value)

    if start is None or end is None:
        return None

    return start, end


def _clean_text(text: str) -> str:
    text = _HTML_TAG_RE.sub("", text)
    text = _ASS_TAG_RE.sub("", text)
    text = html.unescape(text)
    lines = (line.strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line).strip()


def parse_srt(content: str) -> list[SubtitleCue]:
    """Parse SubRip (SRT) content into a list of cues.

    The parser is tolerant of malformed files: missing indices, missing blank
    lines between cues, CRLF line endings and trailing position information
    are all handled.
    """
    if not content:
        return []

    lines = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cues: list[SubtitleCue] = []
    index = 0

    while index < len(lines):
        timing = _parse_timing_line(lines[index])

        if timing is None:
            index += 1
            continue

        start, end = timing
        index += 1
        text_lines: list[str] = []

        while index < len(lines):
            current_line = lines[index]

            if current_line.strip() == "":
                break

            if _parse_timing_line(current_line) is not None:
                break

            if current_line.strip().isdigit():
                next_index = index + 1

                while next_index < len(lines) and lines[next_index].strip() == "":
                    next_index += 1

                if next_index < len(lines) and _parse_timing_line(lines[next_index]) is not None:
                    break

            text_lines.append(current_line)
            index += 1

        text = _clean_text("\n".join(text_lines))

        if text and end > start:
            cues.append(SubtitleCue(start=start, end=end, text=text))

        while index < len(lines) and lines[index].strip() == "":
            index += 1

    return cues


def load_subtitle_track(path: str | Path) -> SubtitleTrack:
    """Read and parse an SRT file."""
    subtitle_path = Path(path)
    content = _decode_subtitle_bytes(subtitle_path.read_bytes())
    return SubtitleTrack(parse_srt(content), subtitle_path)


def _locale_language_tags() -> list[str]:
    tags: list[str] = []
    values: list[str] = []

    for variable in ("LANGUAGE", "LC_ALL", "LANG"):
        value = os.environ.get(variable)

        if not value:
            continue

        values.append(value)

        if variable == "LANGUAGE":
            break

    for value in values:
        for entry in value.split(":"):
            tag = entry.split(".")[0].split("@")[0].replace("_", "-").lower()

            if not tag or tag in ("c", "posix"):
                continue

            if tag not in tags:
                tags.append(tag)

            language = tag.split("-")[0]

            if language not in tags:
                tags.append(language)

    return tags


def _subtitle_directories(audio_directory: Path) -> list[Path]:
    directories = [audio_directory]

    for name in _SUBTITLE_FOLDER_NAMES:
        direct_path = audio_directory / name

        if direct_path.is_dir():
            directories.append(direct_path)
            continue

        # Case-insensitive lookup for the common folder names.
        try:
            for child in audio_directory.iterdir():
                if child.is_dir() and child.name.casefold() == name:
                    directories.append(child)
                    break
        except OSError:
            continue

    return directories


def _language_rank(tag: str, preferred_tags: Sequence[str]) -> int:
    normalized = tag.replace("_", "-").casefold()

    for rank, preferred in enumerate(preferred_tags):
        if normalized == preferred:
            return rank

    return len(preferred_tags) + 1000


def find_subtitle_file(
    audio_path: str | Path, preferred_languages: Iterable[str] | None = None
) -> Path | None:
    """Find a subtitle file belonging to an audio file.

    Files are matched by their basename, either directly (``chapter.srt``,
    ``chapter.mp3.srt``) or with a language suffix (``chapter.en.srt``). A
    ``subtitles`` or ``subs`` subdirectory is searched as well.
    """
    audio = Path(audio_path)

    if not audio.name:
        return None

    preferred_tags = [
        tag.replace("_", "-").casefold() for tag in (preferred_languages or _locale_language_tags())
    ]
    audio_stem = audio.stem.casefold()
    audio_name = audio.name.casefold()
    candidates: list[tuple[tuple, str, Path]] = []

    for directory_index, directory in enumerate(_subtitle_directories(audio.parent)):
        try:
            entries = list(directory.iterdir())
        except OSError:
            continue

        for entry in entries:
            if not entry.is_file() or entry.suffix.casefold() != SUBTITLE_EXTENSION:
                continue

            name = entry.name.casefold()
            match_rank: int | None = None
            language_rank = 0

            if name == f"{audio_stem}{SUBTITLE_EXTENSION}":
                match_rank = 0
            elif name == f"{audio_name}{SUBTITLE_EXTENSION}":
                match_rank = 1
            else:
                for prefix_rank, prefix in enumerate((f"{audio_stem}.", f"{audio_name}.")):
                    if not name.startswith(prefix):
                        continue

                    language_tag = name[len(prefix) : -len(SUBTITLE_EXTENSION)]

                    if not _LANGUAGE_TAG_RE.match(language_tag):
                        continue

                    match_rank = 2 + prefix_rank
                    language_rank = _language_rank(language_tag, preferred_tags)
                    break

            if match_rank is not None:
                candidates.append(((match_rank, language_rank, directory_index, name), name, entry))

    if not candidates:
        return None

    candidates.sort(key=lambda candidate: candidate[0])

    return candidates[0][2]
