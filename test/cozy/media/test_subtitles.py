from pathlib import Path

from cozy.media.subtitles import (
    SubtitleCue,
    SubtitleTrack,
    find_subtitle_file,
    load_subtitle_track,
    parse_srt,
)

SIMPLE_SRT = """1
00:00:01,000 --> 00:00:03,500
Hello, world!

2
00:00:04,000 --> 00:00:06,000
This is a subtitle.
"""


def test_parse_srt_returns_cues():
    cues = parse_srt(SIMPLE_SRT)

    assert cues == [
        SubtitleCue(start=1_000_000_000, end=3_500_000_000, text="Hello, world!"),
        SubtitleCue(start=4_000_000_000, end=6_000_000_000, text="This is a subtitle."),
    ]


def test_parse_srt_supports_multiline_text_and_markup():
    content = """1
00:00:01,000 --> 00:00:04,000
<i>First line</i>
Second &amp; last line
"""

    cues = parse_srt(content)

    assert len(cues) == 1
    assert cues[0].text == "First line\nSecond & last line"


def test_parse_srt_supports_missing_blank_lines_and_missing_hours():
    content = """1
00:01,000 --> 00:02,000
First
2
00:03.500 --> 00:05.000
Second
"""

    cues = parse_srt(content)

    assert [cue.text for cue in cues] == ["First", "Second"]
    assert cues[0].start == 1_000_000_000
    assert cues[1].start == 3_500_000_000


def test_parse_srt_ignores_invalid_cues():
    content = """1
not a timestamp
This text should be ignored

2
00:00:10,000 --> 00:00:09,000
Backwards

3
00:00:11,000 --> 00:00:12,000
"""

    assert parse_srt(content) == []


def test_subtitle_track_returns_text_at_position():
    track = SubtitleTrack(parse_srt(SIMPLE_SRT))

    assert track.text_at(0) is None
    assert track.text_at(999_999_999) is None
    assert track.text_at(1_000_000_000) == "Hello, world!"
    assert track.text_at(3_499_999_999) == "Hello, world!"
    assert track.text_at(3_500_000_000) is None
    assert track.text_at(5_000_000_000) == "This is a subtitle."


def test_subtitle_track_prefers_latest_overlapping_cue():
    track = SubtitleTrack(
        [
            SubtitleCue(start=0, end=5_000_000_000, text="Old"),
            SubtitleCue(start=2_000_000_000, end=4_000_000_000, text="New"),
        ]
    )

    assert track.text_at(1_000_000_000) == "Old"
    assert track.text_at(3_000_000_000) == "New"
    assert track.text_at(4_500_000_000) == "Old"


def test_load_subtitle_track_decodes_utf8_bom(tmp_path: Path):
    subtitle = tmp_path / "chapter.srt"
    subtitle.write_text(SIMPLE_SRT, encoding="utf-8-sig")

    track = load_subtitle_track(subtitle)

    assert len(track.cues) == 2
    assert track.path == subtitle


def test_load_subtitle_track_decodes_utf16(tmp_path: Path):
    subtitle = tmp_path / "chapter.srt"
    subtitle.write_text(SIMPLE_SRT, encoding="utf-16")

    track = load_subtitle_track(subtitle)

    assert len(track.cues) == 2
    assert track.cues[0].text == "Hello, world!"


def test_load_subtitle_track_decodes_cp1252(tmp_path: Path):
    subtitle = tmp_path / "chapter.srt"
    subtitle.write_bytes("1\n00:00:01,000 --> 00:00:02,000\nGrüße\n".encode("cp1252"))

    track = load_subtitle_track(subtitle)

    assert track.cues[0].text == "Grüße"


def test_find_subtitle_file_exact_match(tmp_path: Path):
    audio = tmp_path / "chapter.mp3"
    audio.touch()
    subtitle = tmp_path / "chapter.srt"
    subtitle.touch()

    assert find_subtitle_file(audio) == subtitle


def test_find_subtitle_file_with_audio_extension_in_name(tmp_path: Path):
    audio = tmp_path / "chapter.mp3"
    audio.touch()
    subtitle = tmp_path / "chapter.mp3.srt"
    subtitle.touch()

    assert find_subtitle_file(audio) == subtitle


def test_find_subtitle_file_prefers_preferred_language(tmp_path: Path):
    audio = tmp_path / "chapter.mp3"
    audio.touch()
    (tmp_path / "chapter.en.srt").touch()
    german = tmp_path / "chapter.de.srt"
    german.touch()

    assert find_subtitle_file(audio, preferred_languages=["de-DE", "de"]) == german


def test_find_subtitle_file_prefers_exact_match_over_language_match(tmp_path: Path):
    audio = tmp_path / "chapter.mp3"
    audio.touch()
    exact = tmp_path / "chapter.srt"
    exact.touch()
    (tmp_path / "chapter.en.srt").touch()

    assert find_subtitle_file(audio, preferred_languages=["en"]) == exact


def test_find_subtitle_file_searches_subtitle_folder(tmp_path: Path):
    audio = tmp_path / "chapter.mp3"
    audio.touch()
    subtitle_dir = tmp_path / "subtitles"
    subtitle_dir.mkdir()
    subtitle = subtitle_dir / "chapter.srt"
    subtitle.touch()

    assert find_subtitle_file(audio) == subtitle


def test_find_subtitle_file_ignores_subtitles_of_other_audio_files(tmp_path: Path):
    audio = tmp_path / "chapter.mp3"
    audio.touch()
    (tmp_path / "chapter.1.srt").touch()
    (tmp_path / "other.srt").touch()

    assert find_subtitle_file(audio) is None


def test_find_subtitle_file_returns_none_when_directory_does_not_exist(tmp_path: Path):
    assert find_subtitle_file(tmp_path / "missing" / "chapter.mp3") is None
