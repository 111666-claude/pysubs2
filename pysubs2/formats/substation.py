# mypy: disable-error-code="override"

import dataclasses
import logging
import re
import warnings
from typing import TYPE_CHECKING, Any, NotRequired, TextIO, TypedDict, Unpack

from ..common import SSA_ALIGNMENT, Alignment, Color
from ..ssaevent import SSAEvent
from ..ssastyle import SSAStyle
from ..time import TIMESTAMP, TIMESTAMP_SHORT, make_time, ms_to_times, timestamp_to_ms
from ..warnings import SubtitleAttributeWarning, TimestampOverflow, TimestampUnderflow
from .base import FormatBase

if TYPE_CHECKING:
    from ..ssafile import SSAFile


logger = logging.getLogger(__name__)


def ass_to_ssa_alignment(i: int) -> int:
    warnings.warn("ass_to_ssa_alignment function is deprecated, please use the Alignment enum", DeprecationWarning)
    return SSA_ALIGNMENT[i-1]

def ssa_to_ass_alignment(i: int) -> int:
    warnings.warn("ssa_to_ass_alignment function is deprecated, please use the Alignment enum", DeprecationWarning)
    return SSA_ALIGNMENT.index(i) + 1

SECTION_HEADING = re.compile(
    r"^.{,3}"  # allow 3 chars at start of line for BOM
    r"\["  # open square bracket
    r"[^]]*[a-z][^]]*"  # inside square brackets, at least one lowercase letter (this guards vs. uuencoded font data)
    r"]"  # close square bracket
)

ATTACHMENT_FILE_HEADING = re.compile(r"(fontname|filename):\s+(?P<name>\S+)")

STYLE_FORMAT_LINE = {
    "ass": "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic,"
           " Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment,"
           " MarginL, MarginR, MarginV, Encoding",
    "ssa": "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, TertiaryColour, BackColour, Bold, Italic,"
           " BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, AlphaLevel, Encoding"
}

STYLE_FIELDS = {
    "ass": ["fontname", "fontsize", "primarycolor", "secondarycolor", "outlinecolor", "backcolor", "bold", "italic",
            "underline", "strikeout", "scalex", "scaley", "spacing", "angle", "borderstyle", "outline", "shadow",
            "alignment", "marginl", "marginr", "marginv", "encoding"],
    "ssa": ["fontname", "fontsize", "primarycolor", "secondarycolor", "tertiarycolor", "backcolor", "bold", "italic",
            "borderstyle", "outline", "shadow", "alignment", "marginl", "marginr", "marginv", "alphalevel", "encoding"]
}

EVENT_FORMAT_LINE = {
    "ass": "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    "ssa": "Format: Marked, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"
}

EVENT_FIELDS = {
    "ass": ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"],
    "ssa": ["marked", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"]
}

#: Default field order for Style ``Format:`` lines, including the leading
#: ``Name`` field (which is the key in :attr:`SSAFile.styles`, not an
#: :class:`SSAStyle` attribute).
DEFAULT_STYLE_FORMAT_FIELDS = {
    "ass": ["name", *STYLE_FIELDS["ass"]],
    "ssa": ["name", *STYLE_FIELDS["ssa"]],
}

#: Spelling differences between Format line field names (normalized to
#: lowercase with whitespace removed) and pysubs2 attribute names.
FORMAT_FIELD_ALIASES = {
    # ASS/SSA Format lines use British "Colour", pysubs2 uses "color"
    "primarycolour": "primarycolor",
    "secondarycolour": "secondarycolor",
    "tertiarycolour": "tertiarycolor",
    "outlinecolour": "outlinecolor",
    "backcolour": "backcolor",
    # some files write "Actor" instead of "Name" in Events Format lines
    "actor": "name",
}

#: Matches a ``Format:`` line, allowing whitespace before the colon and
#: lowercase spelling.
FORMAT_LINE_RE = re.compile(r"^format\s*:", re.IGNORECASE)

#: SSAEvent attributes that may be set from an Events Format line.
EVENT_FORMAT_ATTRIBUTES = frozenset(
    field.name for field in dataclasses.fields(SSAEvent) if field.name != "type"
)

#: SSAStyle attributes that may be set from a Styles Format line.
#: ``drawing`` is not a SubStation Style field.
STYLE_FORMAT_ATTRIBUTES = frozenset(
    field.name for field in dataclasses.fields(SSAStyle) if field.name != "drawing"
)


def normalize_format_field(raw_name: str) -> str:
    """
    Normalize a field name from a SubStation ``Format:`` line to the
    corresponding pysubs2 attribute name.

    Whitespace is removed and the name is lowercased; known spelling
    differences (``PrimaryColour`` -> ``primarycolor``,
    ``Actor`` -> ``name``, ...) are aliased.
    """
    name = re.sub(r"\s+", "", raw_name).lower()
    return FORMAT_FIELD_ALIASES.get(name, name)


def parse_format_fields(format_line: str) -> list[str]:
    """
    Parse a SubStation ``Format:`` line (either the full line or the part
    after the colon) into normalized pysubs2 field names in declared order.

    The Style ``Name`` field is returned as ``"name"``; when parsing a
    Style line, this value is the style dictionary key.
    """
    body = format_line
    if ":" in body:
        body = body.split(":", 1)[1]

    fields: list[str] = []
    for raw_field in body.split(","):
        # Keep empty names as positional placeholders: they still consume
        # a column in data lines, they just cannot be mapped to an attribute.
        fields.append(normalize_format_field(raw_field))
    return fields


def split_format_payload(payload: str, format_fields: list[str]) -> list[str]:
    """
    Split the comma-separated values of a Format-governed line, returning
    values aligned one-to-one with ``format_fields``.

    The ``Text`` field is free-form and may itself contain commas. When the
    data has more comma-separated parts than declared fields, the surplus
    parts are merged back into the ``Text`` slot. Fields declared after
    ``Text`` keep taking the last positional values, so this also works when
    a custom Format line does not place ``Text`` last.

    If no ``Text`` field is declared, surplus parts are merged into the
    last declared field (historical greedy-last behaviour). When the data
    has fewer parts than fields, the short list is returned and missing
    trailing fields fall back to dataclass defaults.
    """
    if not format_fields:
        return []

    raw_values = payload.split(",")
    field_count = len(format_fields)

    if len(raw_values) <= field_count:
        return raw_values

    try:
        text_index = format_fields.index("text")
    except ValueError:
        text_index = field_count - 1

    fields_after_text = field_count - text_index - 1
    tail_start = len(raw_values) - fields_after_text

    head = raw_values[:text_index]
    greedy_value = ",".join(raw_values[text_index:tail_start])
    tail = raw_values[tail_start:] if fields_after_text else []

    return [*head, greedy_value, *tail]

#: Largest timestamp allowed in SubStation, ie. 9:59:59.99.
MAX_REPRESENTABLE_TIME = make_time(h=10) - 10

def color_to_ass_rgba(c: Color) -> str:
    return f"&H{((c.a << 24) | (c.b << 16) | (c.g << 8) | c.r):08X}"

def color_to_ssa_rgb(c: Color) -> str:
    return f"{((c.b << 16) | (c.g << 8) | c.r)}"

def rgba_to_color(s: str) -> Color:
    if s.startswith("&"):
        # Example: "&HAABBCCDD" (this is not a typical "0xAABBCCDD" value; lint to replace with base=0 is misplaced)
        x = int(s[2:], base=16)  # noqa: FURB166
    else:
        x = int(s)
    r = x & 0xff
    g = (x >> 8) & 0xff
    b = (x >> 16) & 0xff
    a = (x >> 24) & 0xff
    return Color(r, g, b, a)

def is_valid_field_content(s: str) -> bool:
    """
    Returns True if string s can be stored in a SubStation field.

    Fields are written in CSV-like manner, thus commas and/or newlines
    are not acceptable in the string.

    """
    return "\n" not in s and "," not in s


def parse_tags(text: str, style: SSAStyle = SSAStyle.DEFAULT_STYLE,
               styles: dict[str, SSAStyle] | None = None,
               skip_empty_fragments: bool = False) -> list[tuple[str, SSAStyle]]:
    """
    Split text into fragments with computed SSAStyles.
    
    Returns list of tuples (fragment, style), where fragment is a part of text
    between two brace-delimited override sequences, and style is the computed
    styling of the fragment, ie. the original style modified by all override
    sequences before the fragment.
    
    Newline and non-breakable space overrides are left as-is.
    
    Supported override tags:
    
    - i, b, u, s
    - fn
    - r (with or without style name)
    
    """
    if styles is None:
        styles = {}
    
    fragments = SSAEvent.OVERRIDE_SEQUENCE.split(text)
    if len(fragments) == 1:
        if skip_empty_fragments and not text:
            return []
        else:
            return [(text, style)]
    
    def apply_overrides(all_overrides: str) -> SSAStyle:
        s = style.copy()
        for tag in re.findall(r"\\[ibusp][0-9]|\\r[a-zA-Z_0-9 ]*|\\fn[a-zA-Z_0-9 ]+", all_overrides):
            if tag == r"\r":
                s = style.copy() # reset to original line style
            elif tag.startswith(r"\r"):
                name = tag[2:]
                if name in styles:
                    # reset to named style
                    s = styles[name].copy()
            elif tag.startswith(r"\fn"):
                fontname = tag[3:]
                s.fontname = fontname
            else:
                if "i" in tag:
                    s.italic = "1" in tag
                elif "b" in tag:
                    s.bold = "1" in tag
                elif "u" in tag:
                    s.underline = "1" in tag
                elif "s" in tag:
                    s.strikeout = "1" in tag
                elif "p" in tag:
                    try:
                        scale = int(tag[2:])
                    except (ValueError, IndexError):
                        continue

                    s.drawing = scale > 0
        return s
    
    overrides = SSAEvent.OVERRIDE_SEQUENCE.findall(text)
    overrides_prefix_sum = ["".join(overrides[:i]) for i in range(len(overrides) + 1)]
    computed_styles = map(apply_overrides, overrides_prefix_sum)
    output = list(zip(fragments, computed_styles))
    if skip_empty_fragments:
        output = [(fragment, sty) for fragment, sty in output if fragment]
    return output


NOTICE = "Script generated by pysubs2\nhttps://pypi.python.org/pypi/pysubs2"

class SubstationFormat(FormatBase):
    """SubStation Alpha (ASS, SSA) subtitle format implementation"""

    class ReaderArgs(TypedDict):
        pass

    class WriterArgs(TypedDict):
        header_notice: NotRequired[str]

    @staticmethod
    def ms_to_timestamp(requested_ms: int) -> str:
        """Convert ms to 'H:MM:SS.cc'"""
        if requested_ms < 0:
            warnings.warn("Underflow in SubStation timestamp, clamping to zero", TimestampUnderflow)
            requested_ms = 0
        elif requested_ms > MAX_REPRESENTABLE_TIME:
            warnings.warn("Overflow in SubStation timestamp, clamping to MAX_REPRESENTABLE_TIME", TimestampOverflow)
            requested_ms = MAX_REPRESENTABLE_TIME

        # Aegisub does rounding, see https://github.com/Aegisub/Aegisub/blob/6f546951b4f004da16ce19ba638bf3eedefb9f31/libaegisub/include/libaegisub/ass/time.h#L32
        round_ms = ((requested_ms + 5) - (requested_ms + 5) % 10)
        h, m, s, ms = ms_to_times(round_ms)
        cs = ms // 10

        return f"{h:01d}:{m:02d}:{s:02d}.{cs:02d}"

    @classmethod
    def guess_format(cls, text: str) -> str | None:
        """See :meth:`pysubs2.formats.FormatBase.guess_format()`"""
        if re.search(r"V4\+ Styles", text, re.IGNORECASE):
            return "ass"
        elif re.search(r"V4 Styles", text, re.IGNORECASE):
            return "ssa"
        else:
            return None

    @classmethod
    def from_file(cls, subs: "SSAFile", fp: TextIO, format_: str, **kwargs: Unpack[ReaderArgs]) -> None:
        """See :meth:`pysubs2.formats.FormatBase.from_file()`"""
        subs.info.clear()
        subs.aegisub_project.clear()
        subs.styles.clear()
        subs.fonts_opaque.clear()
        subs.graphics_opaque.clear()

        inside_info_section = False
        inside_aegisub_section = False
        inside_font_section = False
        inside_graphic_section = False
        inside_events_section = False
        inside_styles_section = False
        current_attachment_name = None
        current_attachment_lines_buffer: list[str] = []
        current_attachment_is_font = None

        # Field orders taken from the latest Format: line in each section.
        # They default to the historical hardcoded orders, so files without
        # a Format: line keep parsing exactly as before.
        event_format_fields: list[str] = list(EVENT_FIELDS[format_])
        style_format_fields: list[str] = list(DEFAULT_STYLE_FORMAT_FIELDS[format_])

        for lineno, line in enumerate(fp, 1):
            line = line.strip()

            if SECTION_HEADING.match(line):
                logger.debug("at line %d: section heading %s", lineno, line)
                heading = line.lower()
                inside_info_section = "info" in heading
                inside_aegisub_section = "aegisub" in heading
                inside_font_section = "fonts" in heading
                inside_graphic_section = "graphics" in heading
                inside_events_section = "events" in heading
                inside_styles_section = "styles" in heading
            elif inside_info_section or inside_aegisub_section:
                if line.startswith(";"):
                    continue  # skip comments
                try:
                    k, v = line.split(":", 1)
                    if inside_info_section:
                        subs.info[k] = v.strip()
                    elif inside_aegisub_section:
                        subs.aegisub_project[k] = v.strip()
                except ValueError:
                    pass
            elif inside_font_section or inside_graphic_section:
                m = ATTACHMENT_FILE_HEADING.match(line)
                current_attachment_is_font = inside_font_section

                if current_attachment_name and (m or not line):
                    # flush last font/picture on newline or new font/picture name
                    attachment_data = current_attachment_lines_buffer[:]
                    if inside_font_section:
                        subs.fonts_opaque[current_attachment_name] = attachment_data
                    elif inside_graphic_section:
                        subs.graphics_opaque[current_attachment_name] = attachment_data
                    else:
                        raise NotImplementedError("Bad attachment section, expected [Fonts] or [Graphics]")
                    logger.debug("at line %d: finished attachment definition %s", lineno, current_attachment_name)
                    current_attachment_lines_buffer.clear()
                    current_attachment_name = None

                if m:
                    # start new font/picture
                    attachment_name = m.group("name")
                    current_attachment_name = attachment_name
                elif line:
                    # add non-empty line to current buffer
                    current_attachment_lines_buffer.append(line)
            elif FORMAT_LINE_RE.match(line):
                # Each section's Format: line determines how subsequent
                # Style/Dialogue/Comment lines are interpreted. Multiple
                # declarations are allowed - the latest one wins for the
                # lines that follow it.
                format_fields = parse_format_fields(line)
                if not any(format_fields):
                    # empty Format: line - keep the current/default order
                    logger.debug("at line %d: ignoring empty Format line %s", lineno, line)
                elif inside_events_section:
                    event_format_fields = format_fields
                elif inside_styles_section:
                    style_format_fields = format_fields
                elif "start" in format_fields and "end" in format_fields:
                    # be lenient towards non-standard section headings
                    event_format_fields = format_fields
                elif "name" in format_fields and (
                    "fontname" in format_fields or "primarycolor" in format_fields
                ):
                    style_format_fields = format_fields
                else:
                    logger.debug("at line %d: ignoring unrecognized Format line %s", lineno, line)
            elif line.startswith("Style:"):
                _, rest = line.split(":", 1)
                try:
                    style_name, field_dict = cls._read_style_fields(
                        rest, style_format_fields, format_, lineno
                    )
                    sty = SSAStyle(**field_dict)
                except ValueError as exc:
                    parse_error = ValueError(
                        f"{exc} (line {lineno}): {line!r}"
                    )
                    parse_error.lineno = lineno  # type: ignore[attr-defined]
                    parse_error.source_line = line  # type: ignore[attr-defined]
                    raise parse_error from exc
                if style_name is None:
                    # Format line did not declare the Name column
                    style_name = f"pysubs2-style-{len(subs.styles) + 1}"
                subs.styles[style_name] = sty
            elif line.startswith(("Dialogue:", "Comment:")):
                ev_type, rest = line.split(":", 1)
                try:
                    field_dict = cls._read_event_fields(
                        rest, event_format_fields, format_, lineno
                    )
                except ValueError as exc:
                    parse_error = ValueError(
                        f"{exc} ({ev_type} at line {lineno}): {line!r}"
                    )
                    parse_error.lineno = lineno  # type: ignore[attr-defined]
                    parse_error.source_line = line  # type: ignore[attr-defined]
                    raise parse_error from exc
                field_dict["type"] = ev_type
                ev = SSAEvent(**field_dict)
                subs.events.append(ev)

        # cleanup fonts/pictures
        if current_attachment_name:
            # flush last font on EOF or new section w/o newline
            attachment_data = current_attachment_lines_buffer[:]

            if current_attachment_is_font:
                subs.fonts_opaque[current_attachment_name] = attachment_data
            else:
                subs.graphics_opaque[current_attachment_name] = attachment_data

            logger.debug("at EOF: finished attachment definition %s", current_attachment_name)
            current_attachment_lines_buffer.clear()
            current_attachment_name = None

    @classmethod
    def _read_event_fields(
        cls,
        rest: str,
        format_fields: list[str],
        format_: str,
        lineno: int | None = None,
    ) -> dict[str, Any]:
        """
        Split and parse a Dialogue/Comment payload according to the fields
        declared by the current Events ``Format:`` line.

        Fields missing from either the Format line or the data line fall
        back to :class:`SSAEvent` defaults; unknown Format columns are
        skipped while still taking up their positional value.
        """
        values = split_format_payload(rest.strip(), format_fields)
        field_dict: dict[str, Any] = {}
        for field, value in zip(format_fields, values):
            if field not in EVENT_FORMAT_ATTRIBUTES:
                continue
            field_dict[field] = cls._string_to_field(field, value, format_, lineno)
        return field_dict

    @classmethod
    def _read_style_fields(
        cls,
        rest: str,
        format_fields: list[str],
        format_: str,
        lineno: int | None = None,
    ) -> tuple[str | None, dict[str, Any]]:
        """
        Split and parse a Style payload according to the fields declared by
        the current Styles ``Format:`` line.

        Returns the style name (dictionary key, from the ``Name`` column)
        and a dict of :class:`SSAStyle` attributes.
        """
        values = rest.strip().split(",")
        style_name: str | None = None
        field_dict: dict[str, Any] = {}
        for field, value in zip(format_fields, values):
            if field == "name":
                # Style Name is the dictionary key. Strip surrounding
                # whitespace so references resolve even when Name is not
                # the first column and values are written as ", Name".
                style_name = value.strip()
            elif field not in STYLE_FORMAT_ATTRIBUTES:
                continue
            else:
                field_dict[field] = cls._string_to_field(field, value, format_, lineno)
        return style_name, field_dict

    @staticmethod
    def _string_to_field(field: str, value: str, format_: str, lineno: int | None = None) -> Any:
        """Parse SSAEvent/SSAStyle field value"""
        # Per issue #45, we should handle the case where there is extra whitespace around the values.
        # Extra whitespace is removed in non-string fields where it would break the parser otherwise,
        # and in font name (where it doesn't really make sense). It is preserved in Dialogue string
        # fields like Text, Name and Effect (to avoid introducing unnecessary change to parser output).

        location = f" (line {lineno})" if lineno is not None else ""

        match field:
            case "start" | "end":
                value = value.strip()
                if value.startswith("-"):
                    # handle negative timestamps
                    value = value[1:]
                    sign = -1
                else:
                    sign = 1

                m = TIMESTAMP.match(value)
                if m is None:
                    m = TIMESTAMP_SHORT.match(value)
                    if m is None:
                        # Line location is added by the caller (from_file).
                        raise ValueError(f"Failed to parse {field} timestamp: {value!r}")

                return sign * timestamp_to_ms(m.groups())
            case "primarycolor" | "secondarycolor" | "tertiarycolor" | "outlinecolor" | "backcolor":
                value = value.strip()
                try:
                    return rgba_to_color(value)
                except ValueError:
                    warnings.warn(f"Failed to parse {field}, using default{location}", SubtitleAttributeWarning)
                    return getattr(SSAStyle.DEFAULT_STYLE, field)
            case "bold" | "underline" | "italic" | "strikeout":
                return value != "0"
            case "layer":
                # layer is not an SSAStyle attribute
                try:
                    return int(value)
                except ValueError:
                    warnings.warn(f"Failed to parse {field}, using default{location}", SubtitleAttributeWarning)
                    return 0
            case "borderstyle" | "encoding" | "marginl" | "marginr" | "marginv" | "alphalevel":
                try:
                    return int(value)
                except ValueError:
                    warnings.warn(f"Failed to parse {field}, using default{location}", SubtitleAttributeWarning)
                    # TODO - this is not entirely correct, the default for margin should be 0 if we're parsing SSAEvent
                    return getattr(SSAStyle.DEFAULT_STYLE, field)
            case "fontsize" | "scalex" | "scaley" | "spacing" | "angle" | "outline" | "shadow":
                try:
                    return float(value)
                except ValueError:
                    warnings.warn(f"Failed to parse {field}, using default{location}", SubtitleAttributeWarning)
                    return getattr(SSAStyle.DEFAULT_STYLE, field)
            case "marked":
                return value.endswith("1")
            case "alignment":
                try:
                    if format_ == "ass":
                        return Alignment(int(value))
                    else:
                        return Alignment.from_ssa_alignment(int(value))
                except ValueError:
                    warnings.warn(f"Failed to parse alignment, using default{location}", SubtitleAttributeWarning)
                    return getattr(SSAStyle.DEFAULT_STYLE, field)
            case "fontname":
                return value.strip()
            case _:
                return value

    @classmethod
    def to_file(cls, subs: "SSAFile", fp: TextIO, format_: str, **kwargs: Unpack[WriterArgs]) -> None:
        """See :meth:`pysubs2.formats.FormatBase.to_file()`"""
        header_notice: str = kwargs.get("header_notice", NOTICE)

        print("[Script Info]", file=fp)
        for line in header_notice.splitlines(False):
            print(";", line, file=fp)

        subs.info["ScriptType"] = "v4.00+" if format_ == "ass" else "v4.00"
        for k, v in subs.info.items():
            print(k, v, sep=": ", file=fp)

        if subs.aegisub_project:
            print("\n[Aegisub Project Garbage]", file=fp)
            for k, v in subs.aegisub_project.items():
                print(k, v, sep=": ", file=fp)

        print("\n[V4+ Styles]" if format_ == "ass" else "\n[V4 Styles]", file=fp)
        print(STYLE_FORMAT_LINE[format_], file=fp)
        for name, sty in subs.styles.items():
            fields = [cls._field_to_string(f, getattr(sty, f), sty, format_) for f in STYLE_FIELDS[format_]]
            print(f"Style: {name}", *fields, sep=",", file=fp)

        if subs.fonts_opaque:
            print("\n[Fonts]", file=fp)
            for font_name, font_lines in sorted(subs.fonts_opaque.items()):
                print(f"fontname: {font_name}", file=fp)
                for line in font_lines:
                    print(line, file=fp)
                print(file=fp)

        if subs.graphics_opaque:
            print("\n[Graphics]", file=fp)
            for picture_name, picture_lines in sorted(subs.graphics_opaque.items()):
                print(f"filename: {picture_name}", file=fp)
                for line in picture_lines:
                    print(line, file=fp)
                print(file=fp)

        print("\n[Events]", file=fp)
        print(EVENT_FORMAT_LINE[format_], file=fp)
        for ev in subs.events:
            fields = [cls._field_to_string(f, getattr(ev, f), ev, format_) for f in EVENT_FIELDS[format_]]
            print(ev.type, end=": ", file=fp)
            print(*fields, sep=",", file=fp)

    @classmethod
    def _field_to_string(cls, field: str, value: Any, line: SSAEvent | SSAStyle, format_: str) -> str:
        """Format SSAEvent/SSAStyle field value"""
        match field:
            case "start" | "end":
                return cls.ms_to_timestamp(value)
            case "marked":
                return f"Marked={value:d}"
            case "alignment":
                if isinstance(value, Alignment):
                    alignment = value
                else:
                    warnings.warn("The 'alignment' attribute of SSAStyle should be an Alignment instance, using plain int is deprecated", DeprecationWarning)
                    alignment = Alignment(value)

                if format_ == "ssa":
                    return str(alignment.to_ssa_alignment())
                else:
                    return str(alignment.value)

        match value:
            case bool():
                return "-1" if value else "0"
            case int():
                return str(value)
            case float():
                return str(int(value) if value.is_integer() else value)
            case str():
                return value
            case Color():
                if format_ == "ass":
                    return color_to_ass_rgba(value)
                else:
                    return color_to_ssa_rgb(value)

        raise TypeError(f"Unexpected type when writing a SubStation field {field!r} for line {line!r}")
