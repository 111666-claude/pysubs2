# mypy: disable-error-code="override"

import warnings
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import TYPE_CHECKING, NotRequired, TextIO, TypedDict, Unpack

from ..ssaevent import SSAEvent
from ..warnings import SAMITimestampWarning
from .base import FormatBase

if TYPE_CHECKING:
    from ..ssafile import SSAFile


#: Text inside a ``<P>`` without a ``Class`` attribute is assigned to this track name.
DEFAULT_CLASS = ""


class SAMIFormat(FormatBase):
    """Synchronized Accessible Media Interchange (SAMI) subtitle format implementation"""

    class ReaderArgs(TypedDict):
        class_: NotRequired[str | None]

    @classmethod
    def guess_format(cls, text: str) -> str | None:
        """See :meth:`pysubs2.formats.FormatBase.guess_format()`"""
        if text.lstrip().startswith("<SAMI>"):
            return "sami"

        return None

    @classmethod
    def from_file(
        cls, subs: "SSAFile", fp: TextIO, format_: str, **kwargs: Unpack[ReaderArgs]
    ) -> None:
        """
        See :meth:`pysubs2.formats.FormatBase.from_file()`

        Supported tags:

          - ``<i>``
          - ``<u>``
          - ``<s>``
          - ``<b>``
          - ``<br>``

        CSS formatting is not supported.

        Keyword args:
            class_: Name of the SAMI ``P`` ``Class`` (ie. language track) to read,
                eg. ``"ENUSCC"``. When not given, the first class track appearing
                in the document is selected deterministically. Files without any
                class information (single-track SAMI) are read in full as before.
                An empty string selects paragraphs without a ``Class`` attribute.

                .. versionchanged:: 1.9.0
                   Multi-language SAMI files are no longer merged into a single
                   garbled track; the ``class_`` keyword argument was added.

        Raises:
            ValueError: The requested ``class_`` track is not present in the file.

        """
        class_: str | None = kwargs.get("class_", None)

        parser = SAMIParser()
        parser.feed(fp.read())

        available_classes = parser.classes_in_order()

        if class_ is None:
            if available_classes:
                class_ = available_classes[0]
            else:
                # No textual content at all (or only empty clear paragraphs):
                # an empty SSAFile is a well-defined result.
                return
        elif class_ not in parser.all_classes:
            available = (
                ", ".join(repr(name) for name in parser.class_order) or "no tracks"
            )
            raise ValueError(
                f"SAMI file does not contain P Class {class_!r} (available: {available})"
            )

        events = build_events(parser.sync_elements, class_)
        subs.events.extend(events)


def normalize_text(raw_text: str) -> str:
    # Match the historical behaviour: strip each line, drop blank lines.
    return "\n".join(line.strip() for line in raw_text.strip().splitlines())


def estimate_end_ms(start_ms: int, plaintext: str) -> int:
    # Unfortunately, end timestamp is not given; try to estimate something reasonable:
    # start + 500 ms + 67 ms/character (15 chars per second)
    return start_ms + 500 + (len(plaintext) * 67)


def build_events(sync_elements: list["SyncElement"], class_: str) -> list[SSAEvent]:
    """
    Build subtitle events of one SAMI class track.

    Consecutive ``<SYNC>`` elements describe display and clear events of one
    timeline: a non-empty paragraph opens (or replaces) the shown subtitle,
    while an empty paragraph (or a ``<SYNC>`` without this class) clears it.
    Tags, line breaks and HTML entities are recorded per paragraph while parsing,
    so text from other tracks can never leak in here.
    """
    events: list[SSAEvent] = []
    open_event: SSAEvent | None = None

    for sync_element in sync_elements:
        # A single SYNC may contain several paragraphs of the same class
        # (eg. a multi-line caption); join them with newlines.
        plaintext = normalize_text(sync_element.text_for_class(class_))

        if open_event is not None:
            if sync_element.start_ms < open_event.start:
                warnings.warn(
                    f"SAMI SYNC Start={sync_element.start_ms} is out of order, "
                    f"preceding timestamp was {open_event.start}",
                    SAMITimestampWarning,
                )
            # The next SYNC replaces or clears what is on screen, so it is
            # also the end of the interval of the currently shown subtitle.
            open_event.end = max(
                open_event.start, min(open_event.end, sync_element.start_ms)
            )

        if plaintext:
            event = SSAEvent(start=sync_element.start_ms)
            event.plaintext = plaintext
            event.end = estimate_end_ms(event.start, plaintext)
            events.append(event)
            open_event = event
        elif class_ in sync_element.classes:
            # An empty paragraph of this class explicitly clears the screen.
            open_event = None

    return events


@dataclass
class Paragraph:
    class_: str
    text: str = ""


@dataclass
class SyncElement:
    start_ms: int
    #: All paragraphs in document order, including several of the same class.
    paragraphs: list[Paragraph] = field(default_factory=list)
    classes: set[str] = field(default_factory=set)

    def text_for_class(self, class_: str) -> str:
        """Join all paragraphs of the given class in this SYNC, empty string if absent."""
        return "\n".join(
            paragraph.text
            for paragraph in self.paragraphs
            if paragraph.class_ == class_
        )


class SAMIParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.sync_elements: list[SyncElement] = []
        self.current_sync_element: SyncElement | None = None
        self.current_paragraph: Paragraph | None = None
        #: Every class for which a paragraph exists, including empty (clearing) ones.
        self.all_classes: set[str] = set()
        #: First-appearance order of all class names, including empty ones.
        self.class_order: list[str] = []
        #: First paragraph of each class that contains text, in first-appearance order.
        self.paragraphs_by_class: dict[str, Paragraph] = {}

    def classes_in_order(self) -> list[str]:
        """
        Class names in the order in which their non-empty paragraphs first appear.
        Classes used only by empty (screen-clearing) paragraphs are excluded.
        """
        return [
            class_
            for class_, paragraph in self.paragraphs_by_class.items()
            if paragraph.text.strip()
        ]

    def begin_sync_element(self, start_ms: int) -> None:
        if self.current_sync_element is not None:
            self.close_sync_element()
        self.current_sync_element = SyncElement(start_ms=start_ms)

    def close_sync_element(self) -> None:
        if self.current_sync_element is not None:
            self.sync_elements.append(self.current_sync_element)
            self.current_sync_element = None
        self.current_paragraph = None

    def begin_paragraph(self, class_: str) -> None:
        if self.current_sync_element is None:
            return

        paragraph = Paragraph(class_=class_)
        self.current_sync_element.paragraphs.append(paragraph)
        self.current_sync_element.classes.add(class_)
        if class_ not in self.all_classes:
            self.all_classes.add(class_)
            self.class_order.append(class_)
        self.current_paragraph = paragraph

    def register_class(self, class_: str) -> None:
        if class_ not in self.paragraphs_by_class:
            assert self.current_paragraph is not None
            self.paragraphs_by_class[class_] = self.current_paragraph

    def append_text(self, text: str) -> None:
        if self.current_paragraph is not None:
            if not text.isspace():
                self.register_class(self.current_paragraph.class_)
            self.current_paragraph.text += text
        elif self.current_sync_element is not None and not text.isspace():
            # Non-whitespace text directly inside <SYNC> without an enclosing
            # <P> - treat it as the default (classless) track for backwards
            # compatibility. Whitespace-only data between tags is ignored.
            self.begin_paragraph(DEFAULT_CLASS)
            assert self.current_paragraph is not None
            self.current_paragraph.text += text
            self.register_class(DEFAULT_CLASS)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "sync":
            start_ms = int(dict(attrs)["start"] or 0)
            self.begin_sync_element(start_ms)
        elif tag == "p":
            class_ = dict(attrs).get("class") or DEFAULT_CLASS
            self.begin_paragraph(class_)
        elif self.current_paragraph is not None:
            if tag == "br":
                self.append_text("\n")
            elif tag in ("b", "i", "s", "u"):
                self.append_text("{\\" + tag + "1}")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("sync", "body", "sami"):
            self.close_sync_element()
        elif tag in ("b", "i", "s", "u") and self.current_paragraph is not None:
            self.append_text("{\\" + tag + "0}")

    def handle_data(self, data: str) -> None:
        self.append_text(data)
