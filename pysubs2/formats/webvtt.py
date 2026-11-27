# mypy: disable-error-code="override"

import re
import warnings
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, TextIO, Unpack

from ..ssaevent import SSAEvent
from ..ssastyle import SSAStyle
from ..time import make_time
from .subrip import SubripFormat

if TYPE_CHECKING:
    from ..ssafile import SSAFile

#: WebVTT timestamp, eg. "00:01:02.500" or "01:02.500" (capture groups used by timestamp_to_ms)
_TIMESTAMP = r"(\d{0,4}:)?(\d{2}):(\d{2})\.(\d{2,3})"

#: Cue timing line, ie. two timestamps joined by "-->", optionally followed by cue settings
CUE_TIMING = re.compile(rf"^\s*{_TIMESTAMP}\s+-->\s+{_TIMESTAMP}(?:\s+(.*?))?\s*$")

#: First line of a non-cue block (comment, style or region definition)
NON_CUE_BLOCK = re.compile(r"^(NOTE|STYLE|REGION)(\s|$)")


class WebVTTFormat(SubripFormat):
    """
    Web Video Text Tracks (WebVTT) subtitle format implementation

    Cue identifiers and cue settings (``line``, ``position``, ``size``, ``align``
    and ``vertical``) are preserved in :attr:`SSAEvent.vtt_id` and
    :attr:`SSAEvent.vtt_settings` and written back on output. ``NOTE`` (comment),
    ``STYLE`` and ``REGION`` blocks are skipped on input - comments never become
    part of subtitle text.

    Reading is block-based (blocks are separated by blank lines), so cue
    identifiers and comments cannot leak into neighbouring cues. Malformed
    blocks, unknown/duplicate/invalid cue settings and cues with end time
    before start time are skipped with a :exc:`RuntimeWarning`.
    """
    TIMESTAMP = re.compile(_TIMESTAMP)

    #: Cue settings understood by this implementation, in canonical output order
    KNOWN_SETTINGS = ("vertical", "line", "position", "size", "align")

    # "middle" is the pre-2016 spelling of "center", still common in the wild (eg. YouTube)
    _ALIGN_VALUES = frozenset({"start", "center", "middle", "end", "left", "right"})
    _VERTICAL_VALUES = frozenset({"rl", "lr"})
    _LINE_NUMBER = re.compile(r"-?\d+$")
    _PERCENTAGE = re.compile(r"(\d+(?:\.\d+)?)%$")
    _POSITION_VALUE = re.compile(r"(\d+(?:\.\d+)?)%(?:,(?:line-left|line-right|center|auto))?$")

    class ReaderArgs(SubripFormat.ReaderArgs):
        pass

    class WriterArgs(SubripFormat.WriterArgs):
        pass

    @staticmethod
    def ms_to_timestamp(ms: int) -> str:
        result = SubripFormat.ms_to_timestamp(ms)
        return result.replace(',', '.')

    @staticmethod
    def timestamp_to_ms(groups: Sequence[str]) -> int:
        _h, _m, _s, _ms = groups
        if not _h:
            h = 0
        else:
            h = int(_h.strip(":"))
        m, s, ms = map(int, (_m, _s, _ms))
        return make_time(h=h, m=m, s=s, ms=ms)

    @classmethod
    def guess_format(cls, text: str) -> str | None:
        """See :meth:`pysubs2.formats.FormatBase.guess_format()`"""
        if text.lstrip().startswith("WEBVTT"):
            return "vtt"
        else:
            return None

    @classmethod
    def from_file(cls, subs: "SSAFile", fp: TextIO, format_: str, **kwargs: Unpack[ReaderArgs]) -> None:
        """
        See :meth:`pysubs2.formats.SubripFormat.from_file()`, the same tag-related
        options are supported by VTT as well.

        Cue identifiers and cue settings are stored in :attr:`SSAEvent.vtt_id`
        and :attr:`SSAEvent.vtt_settings`. ``NOTE``/``STYLE``/``REGION`` blocks
        are skipped. Unknown, duplicate or invalid cue settings are ignored
        (with a warning); malformed blocks are skipped (with a warning).
        """
        keep_html_tags: bool = kwargs.get("keep_html_tags", False)
        keep_unknown_html_tags: bool = kwargs.get("keep_unknown_html_tags", False)

        lines = fp.read().splitlines()

        # Skip the WEBVTT header: the signature line plus any header metadata
        # up to the first blank line (eg. X-TIMESTAMP-MAP used by HLS).
        pos = 0
        if lines and lines[0].lstrip("\ufeff").lstrip().startswith("WEBVTT"):
            pos = 1
            while pos < len(lines) and lines[pos].strip() and not CUE_TIMING.match(lines[pos]):
                pos += 1

        # Split the rest of the file into blocks separated by blank lines.
        blocks: list[list[str]] = []
        block: list[str] = []
        for line in lines[pos:]:
            if line.strip():
                block.append(line)
            elif block:
                blocks.append(block)
                block = []
        if block:
            blocks.append(block)

        for block_lines in blocks:
            event = cls._parse_cue_block(block_lines, keep_html_tags, keep_unknown_html_tags)
            if event is not None:
                subs.append(event)

    @classmethod
    def _parse_cue_block(cls, block: list[str], keep_html_tags: bool,
                         keep_unknown_html_tags: bool) -> SSAEvent | None:
        """Parse one WebVTT block to SSAEvent, or return None if it is not a (valid) cue."""
        first = block[0]

        if NON_CUE_BLOCK.match(first):
            # NOTE (comment), STYLE or REGION block - must not become subtitle text
            return None

        if "-->" in first:
            cue_id = ""
            timing_line = first
            payload = block[1:]
        elif len(block) > 1 and "-->" in block[1]:
            cue_id = first.strip()
            timing_line = block[1]
            payload = block[2:]
        else:
            warnings.warn(f"Skipping malformed WebVTT block: {first!r}", RuntimeWarning)
            return None

        m = CUE_TIMING.match(timing_line)
        if m is None:
            warnings.warn(f"Skipping WebVTT cue with malformed timing line: {timing_line!r}", RuntimeWarning)
            return None

        start = cls.timestamp_to_ms(m.group(1, 2, 3, 4))
        end = cls.timestamp_to_ms(m.group(5, 6, 7, 8))
        if end < start:
            warnings.warn(f"Skipping WebVTT cue with end before start: {timing_line!r}", RuntimeWarning)
            return None

        settings = cls._parse_cue_settings(m.group(9) or "")

        text = "\n".join(payload).strip()
        text = cls._html_tags_to_ssa(text, keep_html_tags, keep_unknown_html_tags)
        text = text.replace("\n", r"\N")

        return SSAEvent(start=start, end=end, text=text, vtt_id=cue_id, vtt_settings=settings)

    @classmethod
    def _parse_cue_settings(cls, settings_str: str) -> dict[str, str]:
        """Parse the cue settings part of a timing line, eg. "line:85% align:middle"."""
        settings: dict[str, str] = {}
        for token in settings_str.split():
            name, sep, value = token.partition(":")
            if not sep or not name or not value:
                warnings.warn(f"Ignoring malformed WebVTT cue setting {token!r}", RuntimeWarning)
                continue
            if name not in cls.KNOWN_SETTINGS:
                warnings.warn(f"Ignoring unknown WebVTT cue setting {token!r}", RuntimeWarning)
                continue
            if name in settings:
                warnings.warn(f"Ignoring duplicate WebVTT cue setting {token!r}", RuntimeWarning)
                continue
            if not cls._is_valid_setting(name, value):
                warnings.warn(f"Ignoring invalid WebVTT cue setting {token!r}", RuntimeWarning)
                continue
            settings[name] = value
        return settings

    @classmethod
    def _is_valid_setting(cls, name: str, value: str) -> bool:
        if name == "align":
            return value in cls._ALIGN_VALUES
        if name == "vertical":
            return value in cls._VERTICAL_VALUES
        if name == "line":
            # either a line number (optionally negative) or a percentage
            return bool(cls._LINE_NUMBER.match(value)) or cls._is_valid_percentage(value)
        if name == "size":
            return cls._is_valid_percentage(value)
        if name == "position":
            m = cls._POSITION_VALUE.match(value)
            return m is not None and float(m.group(1)) <= 100
        return False

    @classmethod
    def _is_valid_percentage(cls, value: str) -> bool:
        m = cls._PERCENTAGE.match(value)
        return m is not None and float(m.group(1)) <= 100

    @classmethod
    def _serialize_cue_settings(cls, settings: Mapping[str, str]) -> str:
        """Serialize cue settings dict to a string (canonical order, invalid values dropped)."""
        parts = []
        for name in cls.KNOWN_SETTINGS:
            if name in settings:
                value = settings[name]
                if cls._is_valid_setting(name, value):
                    parts.append(f"{name}:{value}")
                else:
                    warnings.warn(f"Ignoring invalid WebVTT cue setting {name}:{value!r}", RuntimeWarning)
        return " ".join(parts)

    @classmethod
    def to_file(cls, subs: "SSAFile", fp: TextIO, format_: str, **kwargs: Unpack[WriterArgs]) -> None:
        """
        See :meth:`pysubs2.formats.SubripFormat.to_file()`, the same styling
        options are supported by VTT as well.

        Cue identifiers and cue settings are written from :attr:`SSAEvent.vtt_id`
        and :attr:`SSAEvent.vtt_settings`; events without identifier get
        sequential numbers (like SubRip).
        """
        apply_styles: bool = kwargs.get("apply_styles", True)
        keep_ssa_tags: bool = kwargs.get("keep_ssa_tags", False)

        print("WEBVTT\n", file=fp)

        for lineno, line in enumerate(cls._get_visible_lines(subs), 1):
            start = cls.ms_to_timestamp(line.start)
            end = cls.ms_to_timestamp(line.end)
            settings = cls._serialize_cue_settings(line.vtt_settings)
            timing = f"{start} --> {end}"
            if settings:
                timing += f" {settings}"
            text = cls._prepare_output_text(
                line.text, subs.styles.get(line.style, SSAStyle.DEFAULT_STYLE), subs,
                apply_styles=apply_styles, keep_ssa_tags=keep_ssa_tags)

            print(line.vtt_id or lineno, file=fp)
            print(timing, file=fp)
            print(text, end="\n\n", file=fp)

    @classmethod
    def _get_visible_lines(cls, subs: "SSAFile") -> list[SSAEvent]:
        visible_lines = super()._get_visible_lines(subs)
        visible_lines.sort(key=lambda e: e.start)
        return visible_lines
