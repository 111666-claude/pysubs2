# mypy: disable-error-code="override"

import math
import re
import warnings
import xml.etree.ElementTree as ET
from enum import Enum
from typing import TYPE_CHECKING, Any, NotRequired, TextIO, TypedDict, Unpack, override

from ..common import (
    etree_append_child_nodes,
    etree_iter_child_nodes,
    etree_register_namespace_override,
)
from ..ssaevent import SSAEvent
from ..ssastyle import SSAStyle
from ..time import make_time, ms_to_times
from ..warnings import TimestampUnderflow
from .base import FormatBase
from .substation import parse_tags

if TYPE_CHECKING:
    from ..ssafile import SSAFile


TT_NS = "{http://www.w3.org/ns/ttml}"
TTS_NS = "{http://www.w3.org/ns/ttml#styling}"
TTP_NS = "{http://www.w3.org/ns/ttml#parameter}"


class TimeContainer(Enum):
    PAR = "par"
    SEQ = "seq"


def _tt_parameter(tt_elem: ET.Element, name: str) -> str | None:
    """
    Read a ``ttp:<name>`` document parameter from the ``<tt>`` element.

    Falls back to an unprefixed attribute of the same name, which some TTML
    files use in place of the formal ``http://www.w3.org/ns/ttml#parameter``
    namespace.
    """
    value = tt_elem.get(f"{TTP_NS}{name}")
    if value is None:
        value = tt_elem.get(name)
    return value


def _positive_rate(value: Any, attribute: str) -> float:
    """Parse a strictly positive, finite TTML rate attribute."""
    try:
        rate = float(value)
    except (TypeError, ValueError):
        raise ValueError(
            f"Invalid TTML {attribute} value {value!r}: expected a positive number"
        ) from None

    if not math.isfinite(rate) or rate <= 0:
        raise ValueError(
            f"Invalid TTML {attribute} value {value!r}: rate must be a positive number"
        )

    return rate


def _parse_frame_rate_multiplier(value: Any) -> tuple[float, float]:
    """
    Parse ``ttp:frameRateMultiplier`` as ``(numerator, denominator)``.

    The TTML syntax is two positive integers separated by whitespace
    (eg. ``"1000 1001"``). As a convenience, ``"/"``/``":"`` separators,
    a single number and a ``(numerator, denominator)`` tuple are also accepted.
    """
    if value is None:
        return 1.0, 1.0

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value), 1.0

    if isinstance(value, (tuple, list)):
        if len(value) != 2:
            raise ValueError(
                f"Invalid TTML ttp:frameRateMultiplier value {value!r}: "
                "expected a (numerator, denominator) pair"
            )
        numerator = _positive_rate(value[0], "ttp:frameRateMultiplier numerator")
        denominator = _positive_rate(value[1], "ttp:frameRateMultiplier denominator")
        return numerator, denominator

    text = str(value).strip()
    parts = [part for part in re.split(r"[\s/:]+", text) if part]

    if len(parts) == 1:
        return _positive_rate(parts[0], "ttp:frameRateMultiplier numerator"), 1.0

    if len(parts) == 2:
        numerator = _positive_rate(parts[0], "ttp:frameRateMultiplier numerator")
        denominator = _positive_rate(parts[1], "ttp:frameRateMultiplier denominator")
        return numerator, denominator

    raise ValueError(
        f"Invalid TTML ttp:frameRateMultiplier value {value!r}: "
        "expected 'numerator denominator', eg. '1000 1001'"
    )


class _TTMLTimebase:
    """
    Frame/tick conversion rates for a TTML document.

    Rates come from the ``ttp:frameRate``, ``ttp:frameRateMultiplier`` and
    ``ttp:tickRate`` parameters declared on the ``<tt>`` element.

    Reference: https://www.w3.org/TR/ttml1/#parameter-attribute-vocabulary
    """

    #: TTML default frame rate when ``ttp:frameRate`` is not specified.
    DEFAULT_FRAME_RATE = 30.0

    def __init__(
        self,
        frame_rate: Any = None,
        frame_rate_multiplier: Any = None,
        tick_rate: Any = None,
    ) -> None:
        frame_rate_was_specified = frame_rate is not None
        base_frame_rate = (
            _positive_rate(frame_rate, "ttp:frameRate")
            if frame_rate_was_specified
            else self.DEFAULT_FRAME_RATE
        )

        numerator, denominator = _parse_frame_rate_multiplier(frame_rate_multiplier)
        effective_frame_rate = base_frame_rate * numerator / denominator
        if not math.isfinite(effective_frame_rate) or effective_frame_rate <= 0:
            raise ValueError(
                "Invalid TTML ttp:frameRate/ttp:frameRateMultiplier: "
                f"effective frame rate must be a positive number, got {effective_frame_rate!r}"
            )
        self.frame_rate: float = effective_frame_rate

        if tick_rate is not None:
            self.tick_rate: float = _positive_rate(tick_rate, "ttp:tickRate")
        elif frame_rate_was_specified or frame_rate_multiplier is not None:
            # TTML1: absent ttp:tickRate defaults to the effective frame rate
            # (ticks interpreted as sub-frames, default sub-frame rate is 1).
            self.tick_rate = self.frame_rate
        else:
            # TTML1: with no frame rate specified either, one tick per second.
            self.tick_rate = 1.0

    @classmethod
    def from_tt_element(
        cls, tt_elem: ET.Element, overrides: dict[str, Any] | None = None
    ) -> "_TTMLTimebase":
        """Build the timebase from ``ttp:*`` attributes, with optional kwargs overrides."""
        overrides = overrides or {}

        frame_rate = _first_present(
            overrides, "frame_rate", "frameRate", "framerate", "fps"
        )
        if frame_rate is None:
            frame_rate = _tt_parameter(tt_elem, "frameRate")

        frame_rate_multiplier = _first_present(
            overrides,
            "frame_rate_multiplier",
            "frameRateMultiplier",
            "frameratemultiplier",
            "multiplier",
        )
        if frame_rate_multiplier is None:
            frame_rate_multiplier = _tt_parameter(tt_elem, "frameRateMultiplier")

        tick_rate = _first_present(overrides, "tick_rate", "tickRate", "tickrate")
        if tick_rate is None:
            tick_rate = _tt_parameter(tt_elem, "tickRate")

        return cls(
            frame_rate=frame_rate,
            frame_rate_multiplier=frame_rate_multiplier,
            tick_rate=tick_rate,
        )

    def timestamp_to_ms(self, expr: str) -> int:
        return TTMLFormat.timestamp_to_ms(
            expr,
            frame_rate=self.frame_rate,
            frame_rate_multiplier=1.0,
            tick_rate=self.tick_rate,
        )


def _first_present(mapping: dict[str, Any], *names: str) -> Any:
    """Return the first non-``None`` value under one of ``names``."""
    for name in names:
        if name in mapping and mapping[name] is not None:
            return mapping[name]
    return None


class TTMLFormat(FormatBase):
    """Timed Text Markup Language (TTML) subtitle format implementation"""

    class ReaderArgs(TypedDict):
        ignore_par_time_offset: NotRequired[bool]
        #: Override the document's ``ttp:frameRate`` (frames per second).
        frame_rate: NotRequired[float | str]
        #: Override the document's ``ttp:frameRateMultiplier`` (eg. ``"1000 1001"``).
        frame_rate_multiplier: NotRequired[float | str | tuple[float, float]]
        #: Override the document's ``ttp:tickRate`` (ticks per second).
        tick_rate: NotRequired[float | str]

    class WriterArgs(TypedDict):
        pass

    @staticmethod
    def ms_to_timestamp(ms: int) -> str:
        """Convert ms to 'HH:MM:SS.mmm'"""
        if ms < 0:
            warnings.warn("Underflow in TTML timestamp, clamping to zero", TimestampUnderflow)
            ms = 0
        h, m, s, ms = ms_to_times(ms)
        return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"

    @staticmethod
    def timestamp_to_ms(
        expr: str,
        frame_rate: Any = None,
        tick_rate: Any = None,
        frame_rate_multiplier: Any = None,
        **rates: Any,
    ) -> int:
        """
        Convert a TTML time expression to milliseconds.

        Supports clock-time (``HH:MM:SS.fraction``, hours/minutes optional) and
        offset-time with the ``h``, ``m``, ``s``, ``ms``, ``f`` (frame) and
        ``t`` (tick) metrics.

        Frame and tick conversion needs the document rates (see
        :class:`_TTMLTimebase`). ``frame_rate`` is the (possibly already
        effective) frames-per-second rate; ``frame_rate_multiplier`` may be
        supplied to scale it. The TTML parameter names (``frameRate``/``fps``,
        ``tickRate`` and ``frameRateMultiplier``) are also accepted as keyword
        aliases. When omitted, TTML defaults apply (30 fps; one tick per second
        unless a frame rate implies otherwise).

        Raises:
            ValueError: a supplied rate is invalid or not strictly positive.
            NotImplementedError: the expression uses an unsupported grammar
                (eg. clock-time with an embedded frame component).
        """
        # Accept the spec's camelCase parameter names (and common aliases).
        if frame_rate is None:
            frame_rate = _first_present(rates, "frameRate", "framerate", "fps")
        if tick_rate is None:
            tick_rate = _first_present(rates, "tickRate", "tickrate")
        if frame_rate_multiplier is None:
            frame_rate_multiplier = _first_present(
                rates, "frameRateMultiplier", "frameratemultiplier", "multiplier"
            )

        # offset-time: h, m, s, ms and the frame (f) / tick (t) metrics
        m = re.fullmatch(r"(\d+(?:\.\d+)?)(ms|h|m|s|f|t)", expr)
        if m is not None:
            count = int(m.group(1)) if m.group(1).isnumeric() else float(m.group(1))
            metric = m.group(2)

            if metric == "f":
                timebase = _TTMLTimebase(
                    frame_rate=frame_rate,
                    frame_rate_multiplier=frame_rate_multiplier,
                    tick_rate=tick_rate,
                )
                # Same rounding as pysubs2.time.frames_to_ms().
                return int(round(count * (1000.0 / timebase.frame_rate)))

            if metric == "t":
                timebase = _TTMLTimebase(
                    frame_rate=frame_rate,
                    frame_rate_multiplier=frame_rate_multiplier,
                    tick_rate=tick_rate,
                )
                return int(round(count * (1000.0 / timebase.tick_rate)))

            return make_time(**{metric: count})  # type: ignore[arg-type]

        # clock-time (not supported: frames, subframes)
        m = re.fullmatch(r"(((?P<h>\d+):)?(?P<m>\d{1,2}):)?(?P<s>\d{2}(?:\.\d+)?)", expr)
        if m is not None:
            hours = int(m.group("h")) if m.group("h") else 0
            minutes = int(m.group("m")) if m.group("m") else 0
            seconds = int(m.group("s")) if m.group("s").isnumeric() else float(m.group("s"))
            return make_time(h=hours, m=minutes, s=seconds)

        raise NotImplementedError(f"Unsupported time expression: {expr}")

    @classmethod
    @override
    def guess_format(cls, text: str) -> str | None:
        """See :meth:`pysubs2.formats.FormatBase.guess_format()`"""
        if "http://www.w3.org/ns/ttml" in text:
            return "ttml"

        return None

    @classmethod
    @override
    def from_file(
            cls,
            subs: "SSAFile",
            fp: TextIO,
            format_: str,
            **kwargs: Unpack[ReaderArgs]
    ) -> None:
        """
        Rudimentary TTML parser. No formatting/styling apart from newlines is supported.

        Clock-time and ``h``/``m``/``s``/``ms`` offset-time expressions are supported,
        as are frame (``f``) and tick (``t``) offset-times. Their conversion uses the
        document parameters declared on the ``<tt>`` element
        (``ttp:frameRate``, ``ttp:frameRateMultiplier`` and ``ttp:tickRate``):

        - ``ttp:frameRate``: frames per second (positive number, TTML default ``30``).
        - ``ttp:frameRateMultiplier``: ``"numerator denominator"`` ratio applied to the
          frame rate (default ``"1 1"``); the effective frame rate is
          ``frameRate * numerator / denominator`` (eg. ``"1000 1001"`` for NTSC).
        - ``ttp:tickRate``: ticks per second (positive number). Defaults to the effective
          frame rate when a frame rate is given, otherwise one tick per second.

        A frame time ``Nf`` is ``N / effective_frame_rate`` seconds and a tick time
        ``Nt`` is ``N / tick_rate`` seconds. Invalid or non-positive rates raise
        ``ValueError``.

        Keyword Args:
            ignore_par_time_offset: Interpret all "begin" and "end" attributes of ``<p>`` elements
                as absolute times, instead of relative to their parent (note that we only support "par"
                time containers, for which this logic should be applied). This violates TTML1 spec
                (https://www.w3.org/TR/2018/REC-ttml1-20181108/#timing-attribute-timeContainer),
                but is used in Apple Music lyrics.
            frame_rate: Override the document's ``ttp:frameRate``.
            frame_rate_multiplier: Override the document's ``ttp:frameRateMultiplier``.
            tick_rate: Override the document's ``ttp:tickRate``.

        """
        ignore_par_time_offset: bool = kwargs.get("ignore_par_time_offset", False)

        tree = ET.parse(fp)
        root = tree.getroot()

        timebase = _TTMLTimebase.from_tt_element(root, overrides=dict(kwargs))

        body_elem = root.find(f"{TT_NS}body")
        if body_elem is None:
            return

        parser = _TTMLParser(subs, ignore_par_time_offset, timebase)
        parser.parse_body(body_elem)

    @classmethod
    @override
    def to_file(cls, subs: "SSAFile", fp: TextIO, format_: str, **kwargs: Unpack[WriterArgs]) -> None:
        """
        TTML writer. Has partial support for styles and override tags.

        Supported styling:
            - bold
            - italic
            - font name
            - primary color
            - underline
            - strikeout
        """

        tt_elem = ET.Element(f"{TT_NS}tt")
        head_elem = ET.SubElement(tt_elem, f"{TT_NS}head")
        body_elem = ET.SubElement(tt_elem, f"{TT_NS}body")
        div_elem = ET.SubElement(body_elem, f"{TT_NS}div")
        styling_elem = ET.SubElement(head_elem, f"{TT_NS}styling")

        for name, style in subs.styles.items():
            attrs = {
                "id": name,
                **cls.ssastyle_to_tts(style),
            }
            ET.SubElement(styling_elem, f"{TT_NS}style", attrs)

        for event in subs.get_text_events():
            event_style = subs.styles.get(event.style, SSAStyle.DEFAULT_STYLE)
            attrs = {
                "begin": str(cls.ms_to_timestamp(event.start)),
                "end": str(cls.ms_to_timestamp(event.end)),
                "style": event.style,
            }
            p_elem = ET.SubElement(div_elem, f"{TT_NS}p", attrs)

            runs = parse_tags(event.text, event_style, subs.styles, skip_empty_fragments=True)

            if len(runs) == 1:
                fragment, sty = runs[0]
                p_elem.attrib.update(cls.ssastyle_to_tts(sty, event_style))
                cls._append_text(p_elem, fragment)
            else:
                for fragment, sty in runs:
                    attrs = cls.ssastyle_to_tts(sty, event_style)
                    if attrs:
                        span_elem = ET.SubElement(p_elem, f"{TT_NS}span", attrs)
                        cls._append_text(span_elem, fragment)
                    else:
                        cls._append_text(p_elem, fragment)

        with etree_register_namespace_override():
            ET.register_namespace("", "http://www.w3.org/ns/ttml")
            ET.register_namespace("ttm", "http://www.w3.org/ns/ttml#metadata")
            ET.register_namespace("tts", "http://www.w3.org/ns/ttml#styling")
            ET.indent(tt_elem)
            output_xml = ET.tostring(tt_elem).decode("utf-8")
            print(output_xml, file=fp)

    @classmethod
    def ssastyle_to_tts(cls, style: SSAStyle, base_style: SSAStyle | None = None) -> dict[str, str]:
        """
        Convert `SSAStyle` (or its difference to base style) into dictionary of XML attributes

        Reference: https://www.w3.org/TR/ttml1/#styling-attribute-vocabulary
        """
        attrs = {}

        decorations = []
        if style.underline and (base_style is None or base_style.underline != style.underline):
            decorations.append("underline")
        elif not style.underline and base_style is not None and base_style.underline:
            decorations.append("noUnderline")
        if style.strikeout and (base_style is None or base_style.strikeout != style.strikeout):
            decorations.append("lineThrough")
        elif not style.strikeout and base_style is not None and base_style.strikeout:
            decorations.append("noLineThrough")

        if decorations:
            attrs[f"{TTS_NS}textDecoration"] = " ".join(decorations)

        if base_style is None or (style.fontname != base_style.fontname):
            attrs[f"{TTS_NS}fontFamily"] = style.fontname
        if base_style is None or base_style.bold != style.bold:
            attrs[f"{TTS_NS}fontWeight"] = "bold" if style.bold else "normal"
        if base_style is None or base_style.italic != style.italic:
            attrs[f"{TTS_NS}fontStyle"] = "italic" if style.italic else "normal"
        if base_style is None or base_style.primarycolor != style.primarycolor:
            attrs[f"{TTS_NS}color"] = f"#{style.primarycolor.r:02X}{style.primarycolor.g:02X}{style.primarycolor.b:02X}"

        return attrs

    @classmethod
    def _append_text(cls, elem: ET.Element, text: str) -> None:
        text = text.replace("\\h", " ")
        chunks = re.split(r"\\[Nn]", text)
        nodes: list[ET.Element | str] = []
        for i, chunk in enumerate(chunks):
            if i > 0:
                nodes.append(ET.Element(f"{TT_NS}br"))
            nodes.append(chunk)

        etree_append_child_nodes(elem, nodes)


class _TTMLParser:
    def __init__(
        self,
        subs: "SSAFile",
        ignore_par_time_offset: bool = False,
        timebase: _TTMLTimebase | None = None,
    ) -> None:
        self.subs = subs
        self.ignore_par_time_offset = ignore_par_time_offset
        self.timebase = timebase if timebase is not None else _TTMLTimebase()

    def parse_body(self, body_elem: ET.Element) -> None:
        begin_ms = self.timebase.timestamp_to_ms(body_elem.attrib.get("begin", "0s"))
        time_container = TimeContainer(body_elem.attrib.get("timeContainer", "par"))
        if time_container != TimeContainer.PAR:
            raise NotImplementedError("Only 'par' timeContainer is supported")

        for child_elem in body_elem:
            if child_elem.tag == f"{TT_NS}div":
                self.parse_div(child_elem, begin_ms)
            elif child_elem.tag == f"{TT_NS}p":
                # TTML permits <p> directly below <body>, without a wrapping <div>.
                self.parse_p(child_elem, begin_ms)

    def parse_div(self, div_elem: ET.Element, parent_begin_ms: int) -> None:
        begin_ms = self.timebase.timestamp_to_ms(div_elem.attrib.get("begin", "0s")) + parent_begin_ms
        time_container = TimeContainer(div_elem.attrib.get("timeContainer", "par"))
        if time_container != TimeContainer.PAR:
            raise NotImplementedError("Only 'par' timeContainer is supported")

        for child_elem in div_elem:
            if child_elem.tag == f"{TT_NS}p":
                self.parse_p(child_elem, begin_ms)
            elif child_elem.tag == f"{TT_NS}div":
                # Nested <div> time containers inherit this div's begin offset.
                self.parse_div(child_elem, begin_ms)

    def parse_p(self, p_elem: ET.Element, parent_begin_ms: int) -> None:
        if self.ignore_par_time_offset:
            parent_begin_ms = 0

        begin_ms = self.timebase.timestamp_to_ms(p_elem.attrib.get("begin", "0s")) + parent_begin_ms
        # TTML uses the "dur" timing attribute; accept "duration" as a tolerant alias.
        dur_expr = p_elem.attrib.get("dur", p_elem.attrib.get("duration"))
        if dur_expr is not None:
            end_ms = begin_ms + self.timebase.timestamp_to_ms(dur_expr)
        elif "end" in p_elem.attrib:
            end_ms = self.timebase.timestamp_to_ms(p_elem.attrib["end"]) + parent_begin_ms
        else:
            # No explicit end/dur: zero-length event rather than a missing-attribute crash.
            end_ms = begin_ms
        time_container = TimeContainer(p_elem.attrib.get("timeContainer", "par"))
        if time_container != TimeContainer.PAR:
            raise NotImplementedError("Only 'par' timeContainer is supported")

        event = SSAEvent(start=begin_ms, end=end_ms)
        self.subs.events.append(event)

        for node in etree_iter_child_nodes(p_elem):
            if isinstance(node, str):
                event.text += re.sub(r"\s+", " ", node)
            else:
                if node.tag == f"{TT_NS}br":
                    event.text += "\\N"
                elif node.tag == f"{TT_NS}span":
                    self.parse_span(event, node)

        event.text = event.text.strip()
        event.text = re.sub(r"\s*\\N\s*", r"\\N", event.text)

    def parse_span(self, event: SSAEvent, span_elem: ET.Element) -> None:
        for node in etree_iter_child_nodes(span_elem):
            if isinstance(node, str):
                event.text += re.sub(r"\s+", " ", node)
            else:
                if node.tag == f"{TT_NS}br":
                    event.text += "\\N"
                elif node.tag == f"{TT_NS}span":
                    self.parse_span(event, node)
