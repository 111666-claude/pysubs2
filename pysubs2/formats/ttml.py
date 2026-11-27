import re
import warnings
from enum import Enum
from typing import Optional, TextIO, Any, Union
import xml.etree.ElementTree as ET

from .base import FormatBase
from ..common import Color, etree_iter_child_nodes, etree_register_namespace_override, etree_append_child_nodes
from ..ssaevent import SSAEvent
from ..ssastyle import SSAStyle
from .substation import parse_tags
from ..time import ms_to_times, make_time
from ..ssafile import SSAFile


TT_NS = "{http://www.w3.org/ns/ttml}"
TTS_NS = "{http://www.w3.org/ns/ttml#styling}"
XML_NS = "{http://www.w3.org/XML/1998/namespace}"

#: TTML1 named colors, see https://www.w3.org/TR/ttml1/#style-expression-color
TTML_NAMED_COLORS: dict[str, Color] = {
    "transparent": Color(0, 0, 0, 255),
    "black": Color(0, 0, 0),
    "silver": Color(192, 192, 192),
    "gray": Color(128, 128, 128),
    "white": Color(255, 255, 255),
    "maroon": Color(128, 0, 0),
    "red": Color(255, 0, 0),
    "purple": Color(128, 0, 128),
    "fuchsia": Color(255, 0, 255),
    "green": Color(0, 128, 0),
    "lime": Color(0, 255, 0),
    "olive": Color(128, 128, 0),
    "yellow": Color(255, 255, 0),
    "navy": Color(0, 0, 128),
    "blue": Color(0, 0, 255),
    "teal": Color(0, 128, 128),
    "aqua": Color(0, 255, 255),
}


class TimeContainer(Enum):
    PAR = "par"
    SEQ = "seq"


class TTMLFormat(FormatBase):
    """Timed Text Markup Language (TTML) subtitle format implementation"""

    @staticmethod
    def ms_to_timestamp(ms: int) -> str:
        """Convert ms to 'HH:MM:SS.mmm'"""
        if ms < 0:
            ms = 0
        h, m, s, ms = ms_to_times(ms)
        return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"

    @staticmethod
    def timestamp_to_ms(expr: str) -> int:
        # offset-time (not supported: f, t)
        m = re.fullmatch(r"(\d+(?:\.\d+)?)(h|m|s|ms)", expr)
        if m is not None:
            count = int(m.group(1)) if m.group(1).isnumeric() else float(m.group(1))
            metric = m.group(2)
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
    def guess_format(cls, text: str) -> Optional[str]:
        """See :meth:`pysubs2.formats.FormatBase.guess_format()`"""
        if "http://www.w3.org/ns/ttml" in text:
            return "ttml"

        return None

    @classmethod
    def from_file(
            cls,
            subs: "SSAFile",
            fp: TextIO,
            format_: str,
            ignore_par_time_offset: bool = False,
            **kwargs: Any
    ) -> None:
        """
        TTML parser with partial styling support. Frame-based time expressions are not supported.

        Supported styling (both from ``<style>`` definitions referenced via the ``style`` attribute
        and from inline ``tts:`` attributes on body/div/p/span elements):
            - bold
            - italic
            - font name
            - primary color
            - underline
            - strikeout

        Paragraph-level styles are mapped to `SSAFile.styles` entries, inline overrides
        to SSA override tags. Unknown style references and invalid style property values
        are ignored (with a ``RuntimeWarning``); cyclic style references raise `ValueError`.

        Keyword Args:
            ignore_par_time_offset: Interpret all "begin" and "end" attributes of ``<p>`` elements
                as absolute times, instead of relative to their parent (note that we only support "par"
                time containers, for which this logic should be applied). This violates TTML1 spec
                (https://www.w3.org/TR/2018/REC-ttml1-20181108/#timing-attribute-timeContainer),
                but is used in Apple Music lyrics.

        """
        tree = ET.parse(fp)
        root = tree.getroot()

        body_elem = root.find(f"{TT_NS}body")
        if body_elem is None:
            return

        head_elem = root.find(f"{TT_NS}head")
        parser = _TTMLParser(subs, head_elem, ignore_par_time_offset)
        parser.parse_body(body_elem)

    @classmethod
    def to_file(cls, subs: "SSAFile", fp: TextIO, format_: str, **kwargs: Any) -> None:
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
            cls._indent(tt_elem)
            output_xml = ET.tostring(tt_elem).decode("utf-8")
            print(output_xml, file=fp)

    @staticmethod
    def _indent(elem: ET.Element, level: int = 0) -> None:
        """
        Pretty-print indentation like ``ET.indent()``, but leaves ``<p>`` content as-is

        Unlike ``ET.indent()``, this never introduces whitespace inside paragraphs,
        where it would become part of the subtitle text on re-read.
        """
        if elem.tag == f"{TT_NS}p":
            return
        children = list(elem)
        if not children:
            return
        if not elem.text or not elem.text.strip():
            elem.text = "\n" + "  " * (level + 1)
        for child in children:
            TTMLFormat._indent(child, level + 1)
            if not child.tail or not child.tail.strip():
                child.tail = "\n" + "  " * (level + 1)
        last_child = children[-1]
        if last_child.tail is None or not last_child.tail.strip():
            last_child.tail = "\n" + "  " * level

    @classmethod
    def ssastyle_to_tts(cls, style: SSAStyle, base_style: Optional[SSAStyle] = None) -> dict[str, str]:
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
            attrs[f"{TTS_NS}color"] = "#{0.r:02X}{0.g:02X}{0.b:02X}".format(style.primarycolor)

        return attrs

    @staticmethod
    def tts_color_to_ssa(expr: str) -> Optional[Color]:
        """
        Convert TTML color expression to `Color`, or return None if the expression is invalid

        Reference: https://www.w3.org/TR/ttml1/#style-expression-color
        """
        expr = expr.strip()
        if expr.lower() in TTML_NAMED_COLORS:
            return TTML_NAMED_COLORS[expr.lower()]

        m = re.fullmatch(r"#([0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})", expr)
        if m is not None:
            hex_part = m.group(1)
            if len(hex_part) <= 4:
                hex_part = "".join(c * 2 for c in hex_part)
            r, g, b = (int(hex_part[i:i + 2], 16) for i in (0, 2, 4))
            # TTML alpha is 0 for fully transparent, SSA alpha is 0 for fully opaque
            a = 255 - int(hex_part[6:8], 16) if len(hex_part) == 8 else 0
            return Color(r, g, b, a)

        return None

    @staticmethod
    def tts_attribs_to_style_props(elem: ET.Element) -> dict[str, Any]:
        """
        Extract supported style properties from ``tts:`` attributes of given element

        Returns a partial style property dictionary; see `_TTMLParser` for the list of keys.
        Invalid values are ignored with a ``RuntimeWarning``.
        """
        props: dict[str, Any] = {}

        color_expr = elem.attrib.get(f"{TTS_NS}color")
        if color_expr is not None:
            color = TTMLFormat.tts_color_to_ssa(color_expr)
            if color is None:
                warnings.warn(f"Invalid tts:color value {color_expr!r}, ignoring", RuntimeWarning)
            else:
                props["color"] = color

        font_weight = elem.attrib.get(f"{TTS_NS}fontWeight")
        if font_weight is not None:
            if font_weight == "bold":
                props["bold"] = True
            elif font_weight == "normal":
                props["bold"] = False
            else:
                warnings.warn(f"Invalid tts:fontWeight value {font_weight!r}, ignoring", RuntimeWarning)

        font_style = elem.attrib.get(f"{TTS_NS}fontStyle")
        if font_style is not None:
            if font_style in ("italic", "oblique"):
                props["italic"] = True
            elif font_style == "normal":
                props["italic"] = False
            else:
                warnings.warn(f"Invalid tts:fontStyle value {font_style!r}, ignoring", RuntimeWarning)

        text_decoration = elem.attrib.get(f"{TTS_NS}textDecoration")
        if text_decoration is not None:
            for token in text_decoration.split():
                if token == "none":
                    props["underline"] = False
                    props["strikeout"] = False
                elif token == "underline":
                    props["underline"] = True
                elif token == "noUnderline":
                    props["underline"] = False
                elif token == "lineThrough":
                    props["strikeout"] = True
                elif token == "noLineThrough":
                    props["strikeout"] = False
                elif token in ("overline", "noOverline"):
                    pass  # valid, but not expressible in the SSA model
                else:
                    warnings.warn(f"Invalid tts:textDecoration value {token!r}, ignoring", RuntimeWarning)

        font_family = elem.attrib.get(f"{TTS_NS}fontFamily")
        if font_family is not None:
            # take the first family from the (comma-separated) list, dropping optional quotes
            family = font_family.split(",")[0].strip().strip("'\"")
            if family:
                props["fontname"] = family
            else:
                warnings.warn(f"Invalid tts:fontFamily value {font_family!r}, ignoring", RuntimeWarning)

        return props

    @staticmethod
    def style_props_to_ssastyle(props: dict[str, Any]) -> SSAStyle:
        """Convert (partial) style property dictionary to `SSAStyle`"""
        style = SSAStyle.DEFAULT_STYLE.copy()
        if "color" in props:
            style.primarycolor = props["color"]
        if "bold" in props:
            style.bold = props["bold"]
        if "italic" in props:
            style.italic = props["italic"]
        if "underline" in props:
            style.underline = props["underline"]
        if "strikeout" in props:
            style.strikeout = props["strikeout"]
        if "fontname" in props:
            style.fontname = props["fontname"]
        return style

    @staticmethod
    def style_props_to_override_tags(from_props: dict[str, Any], to_props: dict[str, Any]) -> str:
        """
        SSA override tags that change styling from `from_props` to `to_props`

        Both arguments are partial style property dictionaries; properties missing
        from either dictionary are assumed to have their `SSAStyle.DEFAULT_STYLE` value.
        """
        default = SSAStyle.DEFAULT_STYLE
        prop_defaults = {
            "color": default.primarycolor,
            "bold": default.bold,
            "italic": default.italic,
            "underline": default.underline,
            "strikeout": default.strikeout,
            "fontname": default.fontname,
        }
        tag_names = {"bold": "b", "italic": "i", "underline": "u", "strikeout": "s"}

        tags = []
        for key in ("fontname", "bold", "italic", "underline", "strikeout", "color"):
            from_value = from_props.get(key, prop_defaults[key])
            to_value = to_props.get(key, prop_defaults[key])
            if from_value == to_value:
                continue
            if key == "color":
                tags.append(f"\\c&H{to_value.b:02X}{to_value.g:02X}{to_value.r:02X}&")
                if to_value.a or from_value.a:
                    tags.append(f"\\1a&H{to_value.a:02X}&")
            elif key == "fontname":
                tags.append(f"\\fn{to_value}")
            else:
                tags.append(f"\\{tag_names[key]}{1 if to_value else 0}")
        return "{{{}}}".format("".join(tags)) if tags else ""

    @classmethod
    def _append_text(cls, elem: ET.Element, text: str) -> None:
        text = text.replace("\\h", " ")
        chunks = re.split(r"\\[Nn]", text)
        nodes: list[Union[ET.Element, str]] = []
        for i, chunk in enumerate(chunks):
            if i > 0:
                nodes.append(ET.Element(f"{TT_NS}br"))
            nodes.append(chunk)

        etree_append_child_nodes(elem, nodes)


class _TTMLParser:
    """
    TTML reader; converts TTML document to SSAFile events (and styles)

    Styling is tracked as partial style property dictionaries that are merged
    down the body/div/p/span hierarchy (per TTML specified style inheritance,
    see https://www.w3.org/TR/ttml1/#semantics-style-resolution). Supported keys:
    "color" (`Color`), "bold", "italic", "underline", "strikeout" (bool), "fontname" (str).
    """

    def __init__(self, subs: "SSAFile", head_elem: Optional[ET.Element] = None,
                 ignore_par_time_offset: bool = False) -> None:
        self.subs = subs
        self.ignore_par_time_offset = ignore_par_time_offset
        self.style_elements: dict[str, ET.Element] = {}
        self.resolved_styles: dict[str, dict[str, Any]] = {}

        if head_elem is not None:
            for styling_elem in head_elem.iterfind(f"{TT_NS}styling"):
                for style_elem in styling_elem.iterfind(f"{TT_NS}style"):
                    style_id = style_elem.attrib.get(f"{XML_NS}id") or style_elem.attrib.get("id")
                    if style_id:
                        self.style_elements[style_id] = style_elem

    def resolve_style(self, style_id: str, _resolving: tuple[str, ...] = ()) -> dict[str, Any]:
        """
        Resolved style properties for given style ID (cached)

        Parent styles (referenced via the ``style`` attribute) are merged in order of reference,
        the style's own attributes take precedence. Unknown parent references are ignored
        with a warning. Raises `ValueError` on cyclic style references.
        """
        if style_id in self.resolved_styles:
            return self.resolved_styles[style_id]
        if style_id in _resolving:
            cycle = " -> ".join([*_resolving, style_id])
            raise ValueError(f"Cyclic TTML style reference: {cycle}")

        style_elem = self.style_elements[style_id]
        props: dict[str, Any] = {}
        for parent_id in style_elem.attrib.get("style", "").split():
            if parent_id in self.style_elements:
                props.update(self.resolve_style(parent_id, (*_resolving, style_id)))
            else:
                warnings.warn(f"Unknown TTML style reference {parent_id!r}, ignoring", RuntimeWarning)
        props.update(TTMLFormat.tts_attribs_to_style_props(style_elem))

        self.resolved_styles[style_id] = props
        return props

    def compute_elem_props(self, elem: ET.Element) -> dict[str, Any]:
        """Style properties specified on the element itself (style references + inline tts: attributes)"""
        props: dict[str, Any] = {}
        for style_id in elem.attrib.get("style", "").split():
            if style_id in self.style_elements:
                props.update(self.resolve_style(style_id))
            else:
                warnings.warn(f"Unknown TTML style reference {style_id!r}, ignoring", RuntimeWarning)
        props.update(TTMLFormat.tts_attribs_to_style_props(elem))
        return props

    def parse_body(self, body_elem: ET.Element) -> None:
        begin_ms = TTMLFormat.timestamp_to_ms(body_elem.attrib.get("begin", "0s"))
        time_container = TimeContainer(body_elem.attrib.get("timeContainer", "par"))
        if time_container != TimeContainer.PAR:
            raise NotImplementedError("Only 'par' timeContainer is supported")

        body_props = self.compute_elem_props(body_elem)
        for div_elem in body_elem.iterfind(f"{TT_NS}div"):
            self.parse_div(div_elem, begin_ms, body_props)

    def parse_div(self, div_elem: ET.Element, parent_begin_ms: int, inherited_props: dict[str, Any]) -> None:
        begin_ms = TTMLFormat.timestamp_to_ms(div_elem.attrib.get("begin", "0s")) + parent_begin_ms
        time_container = TimeContainer(div_elem.attrib.get("timeContainer", "par"))
        if time_container != TimeContainer.PAR:
            raise NotImplementedError("Only 'par' timeContainer is supported")

        div_props = {**inherited_props, **self.compute_elem_props(div_elem)}
        for p_elem in div_elem.iterfind(f"{TT_NS}p"):
            self.parse_p(p_elem, begin_ms, div_props)

    def parse_p(self, p_elem: ET.Element, parent_begin_ms: int, inherited_props: dict[str, Any]) -> None:
        if self.ignore_par_time_offset:
            parent_begin_ms = 0

        begin_ms = TTMLFormat.timestamp_to_ms(p_elem.attrib.get("begin", "0s")) + parent_begin_ms
        if "duration" in p_elem.attrib:
            end_ms = begin_ms + TTMLFormat.timestamp_to_ms(p_elem.attrib["duration"])
        else:
            end_ms = TTMLFormat.timestamp_to_ms(p_elem.attrib["end"]) + parent_begin_ms
        time_container = TimeContainer(p_elem.attrib.get("timeContainer", "par"))
        if time_container != TimeContainer.PAR:
            raise NotImplementedError("Only 'par' timeContainer is supported")

        # resolve style references of the paragraph itself
        known_ref_ids = []
        ref_props: dict[str, Any] = {}
        for style_id in p_elem.attrib.get("style", "").split():
            if style_id in self.style_elements:
                known_ref_ids.append(style_id)
                ref_props.update(self.resolve_style(style_id))
            else:
                warnings.warn(f"Unknown TTML style reference {style_id!r}, ignoring", RuntimeWarning)
        own_props = TTMLFormat.tts_attribs_to_style_props(p_elem)
        base_props = {**inherited_props, **ref_props}
        effective_props = {**base_props, **own_props}

        event = SSAEvent(start=begin_ms, end=end_ms)
        if len(known_ref_ids) == 1:
            # map the referenced style to SSAFile.styles and use it as the event style;
            # anything on top of it (inlined tts: attributes) becomes override tags
            event.style = known_ref_ids[0]
            self.subs.styles[event.style] = TTMLFormat.style_props_to_ssastyle(base_props)
            prefix_tags = TTMLFormat.style_props_to_override_tags(base_props, effective_props)
        else:
            # no (known) style reference, or several of them - keep the default event style
            # and express the computed styling with override tags
            prefix_tags = TTMLFormat.style_props_to_override_tags({}, effective_props)

        nodes = list(etree_iter_child_nodes(p_elem))
        last_content_idx = max((i for i, node in enumerate(nodes) if self._node_has_content(node)), default=-1)
        for i, node in enumerate(nodes):
            if isinstance(node, str):
                event.text += re.sub(r"\s+", " ", node)
            else:
                if node.tag == f"{TT_NS}br":
                    event.text += "\\N"
                elif node.tag == f"{TT_NS}span":
                    self.parse_span(event, node, effective_props, trailing=(i == last_content_idx))

        event.text = event.text.strip()
        event.text = re.sub(r"\s*\\N\s*", r"\\N", event.text)
        if event.text:
            event.text = prefix_tags + event.text
        self.subs.events.append(event)

    def parse_span(self, event: SSAEvent, span_elem: ET.Element, parent_props: dict[str, Any],
                   trailing: bool = False) -> None:
        # styling of the span is computed from its parent context, so that nested
        # spans don't affect their siblings (SSA override tags are stateful,
        # so we explicitly restore the parent styling after the span)
        span_props = {**parent_props, **self.compute_elem_props(span_elem)}
        event.text += TTMLFormat.style_props_to_override_tags(parent_props, span_props)

        nodes = list(etree_iter_child_nodes(span_elem))
        last_content_idx = max((i for i, node in enumerate(nodes) if self._node_has_content(node)), default=-1)
        for i, node in enumerate(nodes):
            if isinstance(node, str):
                event.text += re.sub(r"\s+", " ", node)
            else:
                if node.tag == f"{TT_NS}br":
                    event.text += "\\N"
                elif node.tag == f"{TT_NS}span":
                    self.parse_span(event, node, span_props, trailing=trailing and i == last_content_idx)

        # no need to restore parent styling if nothing follows the span
        if not trailing:
            event.text += TTMLFormat.style_props_to_override_tags(span_props, parent_props)

    @staticmethod
    def _node_has_content(node: Union[ET.Element, str]) -> bool:
        if isinstance(node, str):
            return bool(node.strip())
        return node.tag in (f"{TT_NS}br", f"{TT_NS}span")
