"""
pysubs2.formats.vtt tests

"""

from textwrap import dedent

import pytest

from pysubs2 import SSAEvent, SSAFile, make_time


def test_simple_write() -> None:
    subs = SSAFile()

    e1 = SSAEvent()
    e1.start = 0
    e1.end = 60000
    e1.text = "An example subtitle."

    e2 = SSAEvent()
    e2.start = 60000
    e2.end = 120000
    e2.text = "Subtitle number\\Ntwo."

    e3 = SSAEvent()
    e3.start = 60000
    e3.end = 120000
    e3.text = "Invisible subtitle."
    e3.is_comment = True

    subs.append(e1)
    subs.append(e2)
    subs.append(e3)

    ref = dedent("""\
    WEBVTT
    
    1
    00:00:00.000 --> 00:01:00.000
    An example subtitle.

    2
    00:01:00.000 --> 00:02:00.000
    Subtitle number
    two.
    """)

    text = subs.to_string("vtt")
    assert text.strip() == ref.strip()


def test_writes_in_time_order() -> None:
    subs = SSAFile()

    e1 = SSAEvent()
    e1.start = 0
    e1.end = 60000
    e1.text = "An example subtitle."

    e2 = SSAEvent()
    e2.start = 60000
    e2.end = 120000
    e2.text = "Subtitle number\\Ntwo."

    subs.append(e2)
    subs.append(e1)

    ref = dedent("""\
    WEBVTT
    
    1
    00:00:00.000 --> 00:01:00.000
    An example subtitle.

    2
    00:01:00.000 --> 00:02:00.000
    Subtitle number
    two.
    """)

    text = subs.to_string("vtt")
    assert text.strip() == ref.strip()


def test_simple_read() -> None:
    text = dedent("""\
    WEBVTT
    
    1
    00:00:00.000 --> 00:01:00.000
    An example subtitle.

    2
    00:01:00.000 --> 00:02:00.000
    Subtitle number
    two.
    """)

    ref = SSAFile()
    ref.append(SSAEvent(start=0, end=make_time(m=1), text="An example subtitle.", vtt_id="1"))
    ref.append(SSAEvent(start=make_time(m=1), end=make_time(m=2), text="Subtitle number\\Ntwo.", vtt_id="2"))

    subs = SSAFile.from_string(text)
    assert subs.equals(ref)


def test_read_complex() -> None:
    # regression test for #30
    text = dedent("""\
    WEBVTT
    X-TIMESTAMP-MAP=LOCAL:00:00:00.000,MPEGTS:0
    
    00:50.099 --> 00:53.299 line:85% align:middle
    Cuidem do seu grupo.
    Cuidem de suas fileiras.
    
    01:54.255 --> 01:55.455 line:85% align:middle
    Parem!
    
    01:58.155 --> 01:59.555 line:85% align:middle
    E, parem!
    """)

    ref = SSAFile()
    ref.append(SSAEvent(start=make_time(s=50, ms=99), end=make_time(s=53, ms=299),
                        text=r"Cuidem do seu grupo.\NCuidem de suas fileiras.",
                        vtt_settings={"line": "85%", "align": "middle"}))
    ref.append(SSAEvent(start=make_time(m=1, s=54, ms=255), end=make_time(m=1, s=55, ms=455),
                        text="Parem!", vtt_settings={"line": "85%", "align": "middle"}))
    ref.append(SSAEvent(start=make_time(m=1, s=58, ms=155), end=make_time(m=1, s=59, ms=555),
                        text="E, parem!", vtt_settings={"line": "85%", "align": "middle"}))

    subs = SSAFile.from_string(text)
    assert subs.equals(ref)


def test_read_write_cue_ids_settings_and_note() -> None:
    # two cues with identifiers and positioning settings, separated by a NOTE (comment) block
    text = dedent("""\
    WEBVTT

    cue-1
    00:00:01.000 --> 00:00:04.000 line:10% position:20% size:60% align:start
    First subtitle
    with two lines.

    NOTE this is a comment
    and it spans two lines

    cue-2
    00:00:05.000 --> 00:00:08.500 line:90% align:end
    Second subtitle.
    """)

    subs = SSAFile.from_string(text)
    assert len(subs) == 2

    e1, e2 = subs
    assert e1.vtt_id == "cue-1"
    assert e1.vtt_settings == {"line": "10%", "position": "20%", "size": "60%", "align": "start"}
    assert e1.start == make_time(s=1) and e1.end == make_time(s=4)
    assert e1.text == "First subtitle\\Nwith two lines."
    assert e2.vtt_id == "cue-2"
    assert e2.vtt_settings == {"line": "90%", "align": "end"}
    assert e2.text == "Second subtitle."

    # the NOTE must not leak into subtitle text
    assert "NOTE" not in e1.text and "comment" not in e1.text
    assert "NOTE" not in e2.text

    # cue attributes and text survive a write/read round-trip
    text2 = subs.to_string("vtt")
    subs2 = SSAFile.from_string(text2, "vtt")
    assert subs2.equals(subs)

    # ... and the written file itself looks right
    ref = dedent("""\
    WEBVTT

    cue-1
    00:00:01.000 --> 00:00:04.000 line:10% position:20% size:60% align:start
    First subtitle
    with two lines.

    cue-2
    00:00:05.000 --> 00:00:08.500 line:90% align:end
    Second subtitle.
    """)
    assert text2.strip() == ref.strip()


def test_read_cue_without_id_and_multiline_text() -> None:
    text = dedent("""\
    WEBVTT

    00:00:01.000 --> 00:00:02.000
    No identifier here,
    just two lines of text.
    """)

    subs = SSAFile.from_string(text)
    assert len(subs) == 1
    e = subs[0]
    assert e.vtt_id == ""
    assert e.vtt_settings == {}
    assert e.text == "No identifier here,\\Njust two lines of text."

    # cues without identifier get sequential numbers on output (like SubRip)
    out = subs.to_string("vtt")
    assert "\n1\n00:00:01.000 --> 00:00:02.000\n" in out


def test_read_invalid_and_duplicate_settings() -> None:
    text = dedent("""\
    WEBVTT

    1
    00:00:01.000 --> 00:00:02.000 line:150% position:120% size:50% align:banana align:center align:end bogus foo:bar line:30%
    Subtitle.
    """)

    with pytest.warns(RuntimeWarning):
        subs = SSAFile.from_string(text)

    assert len(subs) == 1
    e = subs[0]
    # out-of-range percentages, invalid enum values, malformed and unknown settings are dropped;
    # for duplicates the first valid occurrence wins
    assert e.vtt_settings == {"size": "50%", "align": "center", "line": "30%"}


def test_read_skips_malformed_blocks() -> None:
    text = dedent("""\
    WEBVTT

    this block has no timing line
    and is skipped

    00:00:05.000 --> 00:00:01.000
    End before start, skipped.

    00:00:01.000 --> 00:00:02.00x
    Broken timestamp, skipped.

    good-cue
    00:00:02.000 --> 00:00:03.000
    I am fine.
    """)

    with pytest.warns(RuntimeWarning):
        subs = SSAFile.from_string(text)

    assert len(subs) == 1
    assert subs[0].vtt_id == "good-cue"
    assert subs[0].text == "I am fine."


def test_read_style_and_region_blocks_are_skipped() -> None:
    text = dedent("""\
    WEBVTT

    STYLE
    ::cue {
      color: lime;
    }

    REGION
    id:fred
    width:40%

    1
    00:00:01.000 --> 00:00:02.000
    Hello.
    """)

    subs = SSAFile.from_string(text)
    assert len(subs) == 1
    assert subs[0].text == "Hello."


def test_write_cue_settings_canonical_order_and_validation() -> None:
    subs = SSAFile()
    subs.append(SSAEvent(start=0, end=1000, text="Hello.", vtt_id="cue-1",
                         vtt_settings={"align": "center", "size": "60%", "line": "10%", "bogus": "x"}))

    text = subs.to_string("vtt")
    # settings are written in canonical order, unknown keys are not written
    assert "00:00:00.000 --> 00:00:01.000 line:10% size:60% align:center" in text
    assert "bogus" not in text

    subs2 = SSAFile.from_string(text, "vtt")
    assert subs2[0].vtt_id == "cue-1"
    assert subs2[0].vtt_settings == {"line": "10%", "size": "60%", "align": "center"}
    assert subs2[0].equals(SSAEvent(start=0, end=1000, text="Hello.", vtt_id="cue-1",
                                    vtt_settings={"line": "10%", "size": "60%", "align": "center"}))


def test_vtt_settings_not_shared_between_copies() -> None:
    e = SSAEvent(vtt_settings={"align": "center"})
    e2 = e.copy()
    e2.vtt_settings["align"] = "end"
    assert e.vtt_settings == {"align": "center"}
