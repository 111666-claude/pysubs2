"""
pysubs2.formats.ttml tests

"""

import pytest
from pysubs2 import SSAFile, SSAEvent, SSAStyle
import pysubs2
from pathlib import Path

def get_data_path(filename: str) -> Path:
    return Path(__file__).parent.parent / "data" / filename


@pytest.mark.parametrize(
    "ttml_filename, ass_ref_filename",
    [
        ["ttml_example.ttml", "ttml_example.ass"],
        ["ttml_example2.ttml", "ttml_example2.ass"],
    ]
)
def test_example_parse(ttml_filename: str, ass_ref_filename: str) -> None:
    subs = pysubs2.load(get_data_path(ttml_filename))
    ass_text = subs.to_string("ass")
    print(ass_text)
    ass_ref_path = get_data_path(ass_ref_filename)
    with ass_ref_path.open("r") as fp:
        ref_text = fp.read()
    assert ass_text.strip() == ref_text.strip()


def test_example_parse_apple() -> None:
    """See #108"""
    subs = pysubs2.load(
        get_data_path("ttml_example_apple.ttml"),
        ignore_par_time_offset=True
    )
    ass_text = subs.to_string("ass")
    print(ass_text)
    ass_ref_path = get_data_path("ttml_example_apple.ass")
    with ass_ref_path.open("r") as fp:
        ref_text = fp.read()
    assert ass_text.strip() == ref_text.strip()


TEST_SERIALIZE_REFERENCE = """
<tt xmlns="http://www.w3.org/ns/ttml" xmlns:tts="http://www.w3.org/ns/ttml#styling">
  <head>
    <styling>
      <style id="Default" tts:fontFamily="Arial" tts:fontWeight="normal" tts:fontStyle="normal" tts:color="#FFFFFF" />
      <style id="My Italic" tts:fontFamily="Comic Sans MS" tts:fontWeight="normal" tts:fontStyle="italic" tts:color="#FFFFFF" />
    </styling>
  </head>
  <body>
    <div>
      <p begin="00:00:01.000" end="00:00:02.000" style="Default">Newline test<br />Newline test<br />Hardspace test End of test</p>
      <p begin="00:00:02.000" end="00:00:03.000" style="Default">Regular text<span tts:fontStyle="italic">Now in italics</span>not anymore</p>
      <p begin="00:00:02.000" end="00:00:03.000" style="My Italic">Italic text<span tts:fontStyle="normal">Now in regular</span>Italic again</p>
      <p begin="00:00:03.000" end="00:00:04.000" style="Default" tts:fontFamily="Comic Sans MS">New font for whole line</p>
      <p begin="00:00:04.000" end="00:00:05.000" style="Default">New font for <span tts:fontFamily="Comic Sans MS">part of line only</span></p>
    </div>
  </body>
</tt>
"""


def test_serialize():
    subs = SSAFile()
    italic_style = subs.styles["My Italic"] = SSAStyle.DEFAULT_STYLE.copy()
    italic_style.italic = True
    italic_style.fontname = "Comic Sans MS"

    subs.extend([
        SSAEvent(start=1000, end=2000, text=r"Newline test\nNewline test\NHardspace test\hEnd of test"),
        SSAEvent(start=2000, end=3000, text=r"Regular text{\i1}Now in italics{\i0}not anymore"),
        SSAEvent(start=2000, end=3000, style="My Italic", text=r"Italic text{\i0}Now in regular{\r}Italic again"),
        SSAEvent(start=3000, end=4000, text=r"{\fnComic Sans MS}New font for whole line"),
        SSAEvent(start=4000, end=5000, text=r"New font for {\fnComic Sans MS}part of line only"),
    ])

    assert subs.to_string("ttml").strip() == TEST_SERIALIZE_REFERENCE.strip()


TEST_STYLED_TTML = """
<tt xmlns="http://www.w3.org/ns/ttml" xmlns:tts="http://www.w3.org/ns/ttml#styling">
  <head>
    <styling>
      <style xml:id="redBold" tts:color="red" tts:fontWeight="bold"/>
    </styling>
  </head>
  <body>
    <div>
      <p begin="1s" end="2s" style="redBold">Hello <span tts:fontStyle="italic">world</span>!</p>
    </div>
  </body>
</tt>
"""


def test_parse_styles():
    subs = SSAFile.from_string(TEST_STYLED_TTML, format_="ttml")
    assert len(subs.events) == 1

    event = subs.events[0]
    assert event.start == 1000
    assert event.end == 2000
    assert event.style == "redBold"
    assert event.text == r"Hello {\i1}world{\i0}!"

    style = subs.styles["redBold"]
    assert style.primarycolor == pysubs2.Color(255, 0, 0)
    assert style.bold
    assert not style.italic
    assert not style.underline


def test_styles_roundtrip():
    subs = SSAFile.from_string(TEST_STYLED_TTML, format_="ttml")
    subs2 = SSAFile.from_string(subs.to_string("ttml"), format_="ttml")

    event, event2 = subs.events[0], subs2.events[0]
    assert (event2.start, event2.end) == (event.start, event.end)
    assert event2.text == event.text
    assert event2.style == event.style

    style, style2 = subs.styles["redBold"], subs2.styles["redBold"]
    assert style2.primarycolor == style.primarycolor
    assert style2.bold == style.bold
    assert style2.italic == style.italic
    assert style2.underline == style.underline


def test_parse_nested_spans():
    # nested spans must not leak styling into sibling fragments
    text = """
    <tt xmlns="http://www.w3.org/ns/ttml" xmlns:tts="http://www.w3.org/ns/ttml#styling">
      <body>
        <div>
          <p begin="0s" end="1s" tts:fontWeight="bold">A<span tts:fontStyle="italic">B<span tts:fontWeight="normal">C</span>D</span>E</p>
        </div>
      </body>
    </tt>
    """
    subs = SSAFile.from_string(text, format_="ttml")
    assert subs.events[0].text == r"{\b1}A{\i1}B{\b0}C{\b1}D{\i0}E"


def test_parse_style_inheritance():
    # tts: attributes inherit body -> div -> p -> span; inline attributes
    # take precedence over referenced styles, later references over earlier ones
    text = """
    <tt xmlns="http://www.w3.org/ns/ttml" xmlns:tts="http://www.w3.org/ns/ttml#styling">
      <head>
        <styling>
          <style xml:id="base" tts:color="yellow" tts:fontWeight="bold"/>
          <style xml:id="derived" style="base" tts:color="red"/>
        </styling>
      </head>
      <body tts:fontStyle="italic">
        <div>
          <p begin="0s" end="1s" style="derived">x</p>
          <p begin="1s" end="2s" style="derived" tts:color="#0000FF">y</p>
        </div>
      </body>
    </tt>
    """
    subs = SSAFile.from_string(text, format_="ttml")

    style = subs.styles["derived"]
    assert style.primarycolor == pysubs2.Color(255, 0, 0)  # own attribute beats parent style
    assert style.bold  # inherited from parent style
    assert style.italic  # inherited from body element
    assert subs.events[0].text == "x"

    assert subs.events[1].text == r"{\c&HFF0000&}y"  # inline color beats referenced style


def test_parse_style_errors():
    # cyclic style references are an error
    text = """
    <tt xmlns="http://www.w3.org/ns/ttml" xmlns:tts="http://www.w3.org/ns/ttml#styling">
      <head>
        <styling>
          <style xml:id="a" style="b" tts:color="red"/>
          <style xml:id="b" style="a" tts:fontWeight="bold"/>
        </styling>
      </head>
      <body><div><p begin="0s" end="1s" style="a">x</p></div></body>
    </tt>
    """
    with pytest.raises(ValueError, match="Cyclic TTML style reference"):
        SSAFile.from_string(text, format_="ttml")

    # unknown style references and invalid property values are ignored (with a warning)
    text = """
    <tt xmlns="http://www.w3.org/ns/ttml" xmlns:tts="http://www.w3.org/ns/ttml#styling">
      <head>
        <styling>
          <style xml:id="s" tts:color="not-a-color" tts:fontWeight="bolder"/>
        </styling>
      </head>
      <body><div><p begin="0s" end="1s" style="s missing">x</p></div></body>
    </tt>
    """
    with pytest.warns(RuntimeWarning):
        subs = SSAFile.from_string(text, format_="ttml")
    assert subs.events[0].text == "x"
    assert subs.events[0].style == "s"
    assert subs.styles["s"] == SSAStyle.DEFAULT_STYLE
