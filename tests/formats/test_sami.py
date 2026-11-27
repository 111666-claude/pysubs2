import pytest

import pysubs2
from pysubs2.warnings import SAMITimestampWarning

SAMI_INPUT1 = """\
<SAMI>
<Head>
   <Title>President John F. Kennedy Speech</Title>
   <SAMIParam>
      Copyright {(C)Copyright 1997, Microsoft Corporation}
      Media {JF Kennedy.wav}
      Metrics {time:ms; duration: 73000;}
      Spec {MSFT:1.0;}
   </SAMIParam>

   <STYLE TYPE="text/css"><!--
      P {margin-left: 29pt; margin-right: 29pt; font-size: 12pt; 
      text-align: left; font-family: tahoma, arial, sans-serif; 
      font-weight: normal; color: white; background-color: black;}

      TABLE {Width: "248pt" ;}

      .ENUSCC {Name: "English Captions"; lang: en-US-CC;}

#Source {margin-bottom: -15pt; background-color: silver; 
         color: black; vertical-align: normal; font-size: 12pt; 
         font-family: tahoma, arial, sans-serif; 
         font-weight: normal;}

#Youth {color: greenyellow; font-size: 18pt;}

#BigPrint-1 {color: yellow; font-size: 24pt;}-->
   </Style>
</Head>

<Body>
   <SYNC Start=0>
      <P Class=ENUSCC ID=Source>Pres. John F. Kennedy   
   <SYNC Start=10>
      <P Class=ENUSCC>Let the word go forth, 
         from this time and place to friend and foe 
         alike that the torch
   <SYNC Start=8800>
      <P Class=ENUSCC>has been passed to a new generation of Americans, 
         born in this century, tempered by war,
   <SYNC Start=19500>
      <P Class=ENUSCC>disciplined by a hard and bitter peace, 
         proud of our ancient heritage, and unwilling to witness
   <SYNC Start=28000>
      <P Class=ENUSCC>or permit the slow undoing of those human rights
          to which this nation has always
   <SYNC Start=38000>
      <P Class=ENUSCC>been committed and to which we are 
         committed today at home and around the world.
   <SYNC Start=46000>
      <P Class=ENUSCC>Let every nation know, 
         whether it wishes us well or ill, 
         that we shall pay any price, bear any burden,
   <SYNC Start=61000>
      <P Class=ENUSCC>meet any hardship, support any friend, 
         oppose any foe, to ensure the survival and
         success of liberty.
   <SYNC Start=73000>
      <P Class=ENUSCC ID=Source>End of:
      <P Class=ENUSCC>President John F. Kennedy Speech
</Body>
</SAMI>
"""

SAMI_INPUT2 = """\
<SAMI>
<Head>
   <Title>President John F. Kennedy Speech</Title>
   <SAMIParam>
      Copyright {(C)Copyright 1997, Microsoft Corporation}
      Media {JF Kennedy.wav}
      Metrics {time:ms; duration: 73000;}
      Spec {MSFT:1.0;}
   </SAMIParam>

   <STYLE TYPE="text/css"><!--
      P {margin-left: 29pt; margin-right: 29pt; font-size: 12pt; 
      text-align: left; font-family: tahoma, arial, sans-serif; 
      font-weight: normal; color: white; background-color: black;}

      TABLE {Width: "248pt" ;}

      .ENUSCC {Name: "English Captions"; lang: en-US-CC;}

#Source {margin-bottom: -15pt; background-color: silver; 
         color: black; vertical-align: normal; font-size: 12pt; 
         font-family: tahoma, arial, sans-serif; 
         font-weight: normal;}

#Youth {color: greenyellow; font-size: 18pt;}

#BigPrint-1 {color: yellow; font-size: 24pt;}-->
   </Style>
</Head>

<Body>
   <SYNC Start=0>
      <P Class=ENUSCC>Test of <B>bold <I>italic <U>underline <S>strikethrough</S></U></I></B>
</Body>
</SAMI>
"""

SAMI_OUTPUT1 = r"""
1
00:00:00,000 --> 00:00:00,010
Pres. John F. Kennedy

2
00:00:00,010 --> 00:00:06,272
Let the word go forth,
from this time and place to friend and foe
alike that the torch

3
00:00:08,800 --> 00:00:15,196
has been passed to a new generation of Americans,
born in this century, tempered by war,

4
00:00:19,500 --> 00:00:26,365
disciplined by a hard and bitter peace,
proud of our ancient heritage, and unwilling to witness

5
00:00:28,000 --> 00:00:33,860
or permit the slow undoing of those human rights
to which this nation has always

6
00:00:38,000 --> 00:00:43,860
been committed and to which we are
committed today at home and around the world.

7
00:00:46,000 --> 00:00:53,334
Let every nation know,
whether it wishes us well or ill,
that we shall pay any price, bear any burden,

8
00:01:01,000 --> 00:01:08,267
meet any hardship, support any friend,
oppose any foe, to ensure the survival and
success of liberty.

9
00:01:13,000 --> 00:01:16,247
End of:
President John F. Kennedy Speech
"""


def test_sami_simple():
    # Note: the last event spans two <P> paragraphs in one SYNC. Its estimated
    # end differs by 67 ms from the pre-track-aware parser, which counted the
    # indentation whitespace between the paragraphs as caption characters.
    # All single-paragraph events keep their exact historical timings.
    subs = pysubs2.SSAFile.from_string(SAMI_INPUT1)
    assert subs.to_string("srt").strip() == SAMI_OUTPUT1.strip()


def test_sami_basic_tags():
    subs = pysubs2.SSAFile.from_string(SAMI_INPUT2)
    assert len(subs) == 1
    assert subs[0].text == r"Test of {\b1}bold {\i1}italic {\u1}underline {\s1}strikethrough{\s0}{\u0}{\i0}{\b0}"

# Bilingual file: English (ENUSCC) and Korean (KRCC) tracks alternate inside
# the same SYNC elements, including explicit blank clear paragraphs, tags,
# line breaks and HTML entities.
SAMI_INPUT_BILINGUAL = """\
<SAMI>
<Head>
   <STYLE TYPE="text/css"><!--
      .ENUSCC {Name: "English Captions"; lang: en-US-CC;}
      .KRCC {Name: "Korean Captions"; lang: ko-KR;}
   --></Style>
</Head>
<Body>
   <SYNC Start=0>
      <P Class=ENUSCC>Hello &amp; welcome
      <P Class=KRCC>안녕하세요
   <SYNC Start=1000>
      <P Class=ENUSCC>Second &lt;line&gt;<BR>with <B>bold</B> text
      <P Class=KRCC>두 번째
   <SYNC Start=2000>
      <P Class=ENUSCC>
      <P Class=KRCC>세 번째
   <SYNC Start=3000>
      <P Class=ENUSCC>English again
   <SYNC Start=4000>
      <P Class=ENUSCC>
      <P Class=KRCC>
</Body>
</SAMI>
"""

SAMI_INPUT_EMPTY = """\
<SAMI>
<Body>
   <SYNC Start=0><P Class=ENUSCC>
   <SYNC Start=1000><P Class=ENUSCC>
</Body>
</SAMI>
"""

SAMI_INPUT_OUT_OF_ORDER = """\
<SAMI>
<Body>
   <SYNC Start=2000><P Class=ENUSCC>later
   <SYNC Start=1000><P Class=ENUSCC>earlier
</Body>
</SAMI>
"""

SAMI_INPUT_CLASSLESS = """\
<SAMI>
<Body>
   <SYNC Start=0><P>classless text
   <SYNC Start=1000><P Class=ENUSCC>classified text
</Body>
</SAMI>
"""


def test_sami_default_track_is_first_class():
    # Without class_, the first class appearing in the document is selected
    # deterministically and no other language leaks in.
    subs = pysubs2.SSAFile.from_string(SAMI_INPUT_BILINGUAL)
    assert len(subs) == 3
    assert [e.plaintext for e in subs] == [
        "Hello & welcome",
        "Second <line>\nwith bold text",
        "English again",
    ]
    assert all("안녕" not in e.plaintext and "번째" not in e.plaintext for e in subs)
    assert subs[0].start == 0
    assert subs[0].end == 1000
    assert subs[1].start == 1000
    assert subs[1].end == 2000  # blank ENUSCC paragraph at 2000 clears the screen
    assert subs[2].start == 3000
    assert subs[2].end == 4000  # blank ENUSCC paragraph at 4000 clears the screen


def test_sami_select_second_track():
    subs = pysubs2.SSAFile.from_string(SAMI_INPUT_BILINGUAL, class_="KRCC")
    assert len(subs) == 3
    assert [e.plaintext for e in subs] == ["안녕하세요", "두 번째", "세 번째"]
    assert all("Hello" not in e.plaintext and "English" not in e.plaintext for e in subs)
    # Every consecutive SYNC ends the previous interval (the next caption
    # replaces it on screen), regardless of which tracks it contains.
    assert [(e.start, e.end) for e in subs] == [
        (0, 835),      # short caption: estimated duration is shorter than the gap
        (1000, 1768),
        (2000, 2768),  # no KRCC paragraph at 3000 and the estimate ends before
                       # the blank KRCC clear paragraph at 4000
    ]


def test_sami_tracks_do_not_share_tags_breaks_or_entities():
    en = pysubs2.SSAFile.from_string(SAMI_INPUT_BILINGUAL, class_="ENUSCC")
    ko = pysubs2.SSAFile.from_string(SAMI_INPUT_BILINGUAL, class_="KRCC")

    assert en[0].plaintext == "Hello & welcome"  # entity decoded within this track
    assert en[1].text == r"Second <line>\Nwith {\b1}bold{\b0} text"  # br + bold tags
    assert ko[0].plaintext == "안녕하세요"
    assert "{" not in ko[0].text and "{" not in ko[1].text  # English tags never leak
    assert all("<" not in e.plaintext for e in ko)  # English entities never leak


def test_sami_missing_class_raises():
    with pytest.raises(ValueError, match="FRFR"):
        pysubs2.SSAFile.from_string(SAMI_INPUT_BILINGUAL, class_="FRFR")

    with pytest.raises(ValueError, match="ENUSCC.*KRCC"):
        pysubs2.SSAFile.from_string(SAMI_INPUT_BILINGUAL, class_="FRFR")


def test_sami_empty_track():
    # Only blank paragraphs: well-defined empty result, no exception.
    subs = pysubs2.SSAFile.from_string(SAMI_INPUT_EMPTY)
    assert len(subs) == 0

    subs = pysubs2.SSAFile.from_string(SAMI_INPUT_EMPTY, class_="ENUSCC")
    assert len(subs) == 0

    with pytest.raises(ValueError, match="KRCC"):
        pysubs2.SSAFile.from_string(SAMI_INPUT_EMPTY, class_="KRCC")


def test_sami_out_of_order_timestamps_warns():
    with pytest.warns(SAMITimestampWarning, match="out of order"):
        subs = pysubs2.SSAFile.from_string(SAMI_INPUT_OUT_OF_ORDER)

    assert len(subs) == 2
    # Document order is preserved, the earlier timestamp clamps the interval
    # instead of producing a negative-duration event.
    assert subs[0].start == 2000 and subs[0].end == 2000
    assert subs[1].start == 1000 and subs[1].end > subs[1].start


def test_sami_classless_track():
    # Paragraphs without a Class attribute form their own track, selectable
    # with an empty string; the classified track remains separate.
    default_subs = pysubs2.SSAFile.from_string(SAMI_INPUT_CLASSLESS)
    assert [e.plaintext for e in default_subs] == ["classless text"]

    classless = pysubs2.SSAFile.from_string(SAMI_INPUT_CLASSLESS, class_="")
    assert [e.plaintext for e in classless] == ["classless text"]

    classified = pysubs2.SSAFile.from_string(SAMI_INPUT_CLASSLESS, class_="ENUSCC")
    assert [e.plaintext for e in classified] == ["classified text"]


SAMI_INPUT_BARE_TEXT = """\
<SAMI>
<Body>
   <SYNC Start=0>bare text<BR>second line
   <SYNC Start=500>next caption
</Body>
</SAMI>
"""

SAMI_INPUT_SKIP_SYNC = """\
<SAMI>
<Body>
   <SYNC Start=0><P Class=EN>english one
   <SYNC Start=1000><P Class=KR>korean only
   <SYNC Start=2000><P Class=EN>english two
</Body>
</SAMI>
"""


def test_sami_bare_text_without_paragraph():
    # Legacy behaviour: text directly inside SYNC without <P> is still read,
    # assigned to the classless default track, with <br> as a line break.
    subs = pysubs2.SSAFile.from_string(SAMI_INPUT_BARE_TEXT)
    assert [e.plaintext for e in subs] == ["bare text\nsecond line", "next caption"]
    assert [e.plaintext for e in
            pysubs2.SSAFile.from_string(SAMI_INPUT_BARE_TEXT, class_="")] == \
        ["bare text\nsecond line", "next caption"]


def test_sami_sync_without_selected_track_clamps_interval():
    # A SYNC that only contains another track still ends the interval of the
    # selected track (it changes what is on screen), but does not clear state.
    en = pysubs2.SSAFile.from_string(SAMI_INPUT_SKIP_SYNC, class_="EN")
    assert [e.plaintext for e in en] == ["english one", "english two"]
    assert en[0].start == 0 and en[0].end == 1000
    assert en[1].start == 2000

    kr = pysubs2.SSAFile.from_string(SAMI_INPUT_SKIP_SYNC, class_="KR")
    assert [e.plaintext for e in kr] == ["korean only"]
    assert kr[0].start == 1000
