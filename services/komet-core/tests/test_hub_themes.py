"""The page's looks (dark, grey, light): one set of names each in hub.css, neutral surfaces, text that can be read.

These tests read the
stylesheet itself, so a colour added later outside the looks, a tinted surface or a faint text fails here and
not in front of a person.
"""
import re
from pathlib import Path

import pytest

import komet.hub

REPO = Path(__file__).resolve().parents[3]
STATIC = Path(komet.hub.__file__).resolve().parent / "static"
STYLE = (STATIC / "hub.css").read_text(encoding="utf-8")
SCRIPT = (STATIC / "hub.js").read_text(encoding="utf-8")
PAGE = (STATIC / "index.html").read_text(encoding="utf-8")
BLOCK = re.compile(r"(:root,\.theme-dark|\.theme-[a-z]+)\{([^}]*)\}")
PARTS = re.compile(r"((?:\.lit)?\.accent-[a-z]+(?:,\.lit \.accent-[a-z]+)?|\.term-[a-z]+)\{([^}]*)\}")  # an accent, or the terminal's own colours
LIT, DARKS = ("light", "paper"), ("dark", "grey", "black", "forest", "plum")
SURFACES = ("bg", "side", "panel", "raise", "well", "field")
WRITTEN = ("text", "dim", "term", "accent", "warm", "bad", "good")  # every colour the page writes words in


def looks() -> dict:
    found = {}
    for selector, body in BLOCK.findall(STYLE):
        name = selector.rsplit("-", 1)[1]
        found[name] = dict(re.findall(r"--([a-z-]+):([^;}]+)", body))
    return found


def channels(colour: str) -> tuple:
    assert re.fullmatch(r"#[0-9a-f]{6}", colour), colour
    return tuple(int(colour[at:at + 2], 16) for at in (1, 3, 5))


def contrast(one: str, other: str) -> float:
    """The contrast of two colours as WCAG 2 measures it: 1 for the same colour, 21 for black on white."""
    def light(colour):
        parts = [c / 255 for c in channels(colour)]
        red, green, blue = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue
    high, low = sorted((light(one), light(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_the_measure_of_contrast_is_the_known_one():
    assert round(contrast("#000000", "#ffffff"), 1) == 21.0 and contrast("#777777", "#777777") == 1.0
    assert round(contrast("#767676", "#ffffff"), 2) == 4.54  # the grey every table of this measure gives as just enough on white


def test_the_looks_have_the_same_names_and_dark_is_the_one_without_a_choice():
    found = looks()
    assert list(found) == ["dark", "grey", "light", "black", "forest", "plum", "paper"] and set(found) == {*LIT, *DARKS}
    colours = {name for name in found["dark"] if name not in ("mono", "sans", "serif", "round", "column", "paper")}
    for name in list(found)[1:]:
        assert set(found[name]) == colours, name
    assert "color-scheme:dark" in STYLE.split(".theme-grey")[0] and ".theme-light{color-scheme:light" in STYLE


@pytest.mark.parametrize("look", [*DARKS, *LIT])
def test_every_word_can_be_read_on_every_surface_of_a_look(look):
    names = looks()[look]
    for written in WRITTEN:
        for surface in SURFACES:
            assert contrast(names[written], names[surface]) >= 4.5, (look, written, surface)
    assert contrast(names["on-accent"], names["accent"]) >= 4.5  # the Send and Sign in buttons


@pytest.mark.parametrize("look", ["dark", "grey", "light", "black"])  # Forest, Plum and Paper are tinted, for whoever chooses them
def test_no_surface_of_a_look_is_tinted(look):
    names = looks()[look]
    for surface in SURFACES + ("line", "line-soft"):
        red, green, blue = channels(names[surface])
        assert max(red, green, blue) - min(red, green, blue) <= 12, (look, surface)
        assert blue <= max(red, green), (look, surface)  # never towards blue


def test_the_looks_are_dark_grey_and_light_in_that_order():
    found = looks()
    dark, grey, light = [sum(channels(found[name]["bg"])) / 3 for name in ("dark", "grey", "light")]
    assert dark < 32 < grey < 64 and light > 240
    assert contrast(found["grey"]["bg"], found["dark"]["bg"]) > 1.2  # two looks one can tell apart


def test_no_rule_outside_the_looks_has_a_colour_of_its_own():
    rest = PARTS.sub("", BLOCK.sub("", STYLE))
    # a "#" after a colon is a colour (before a brace it would be an element's name, which is not looked at)
    assert re.findall(r":[^;{}]*(#[0-9a-fA-F]{3,8})\b", rest) == [] and "rgb" not in rest and "hsl" not in rest
    for old in ("#06090f", "#080d15", "#0d131d", "#101a29", "#1c2738", "#4fd1ff", "#d8e3f2", "#7f90a8", "79,209,255"):
        assert old not in STYLE and old not in SCRIPT, old


def test_the_microphone_is_red_while_it_listens_in_every_look():
    for name, names in looks().items():
        red, green, blue = channels(names["live"])
        assert red > 2.5 * max(green, blue) and contrast(names["on-live"], names["live"]) >= 4.5, name
        assert contrast(names["live"], names["panel"]) >= 3, name  # the button stands out from the message box


def test_the_look_is_a_setting_and_the_sphere_takes_its_colour_from_it():
    listed = SCRIPT.split("const THEMES=")[1].split(";")[0]
    for choice in ("dark", "black", "grey", "forest", "plum", "light", "paper", "system"):
        assert f'["{choice}","' in listed, choice
    assert 'data-pick="theme"' in PAGE and 'data-pick="accent"' in PAGE and 'data-pick="orb"' in PAGE
    assert 'matchMedia("(prefers-color-scheme: light)")' in SCRIPT and 'getPropertyValue("--orb")' in SCRIPT
    assert 'root.classList.toggle("theme-"+name,want===name)' in SCRIPT and "const colour=mood===\"failed\"?orbBad:orbTint" in SCRIPT
    # the sphere's colours in a look are that look's accent and its colour for what failed
    for name, names in looks().items():
        assert names["orb"] == ",".join(str(c) for c in channels(names["accent"])), name
        assert names["orb-bad"] == ",".join(str(c) for c in channels(names["bad"])), name


def test_the_window_waits_in_the_colours_of_the_dark_look():
    source = (REPO / "desktop" / "komet_window.py").read_text(encoding="utf-8")
    dark = looks()["dark"]
    assert f'QColor("{dark["bg"]}")' in source and f'body{{background:{dark["bg"]};color:{dark["text"]}' in source
    for old in ("#06090f", "#4fd1ff", "#142033", "#d8e3f2"):
        assert old not in source, old


def test_every_accent_can_be_read_on_every_look_it_is_for_and_the_figure_has_its_colour():
    found, parts = looks(), {name: dict(re.findall(r"--([a-z-]+):([^;}]+)", body)) for name, body in PARTS.findall(STYLE) if "accent" in name}
    assert len(parts) == 18  # nine colours, each for the dark looks and for the light ones
    for name, colours in parts.items():
        assert contrast(colours["on-accent"], colours["accent"]) >= 4.5, name
        assert colours["orb"] == ",".join(str(c) for c in channels(colours["accent"])), name
        for look in LIT if name.startswith(".lit") else DARKS:
            for surface in SURFACES:
                assert contrast(colours["accent"], found[look][surface]) >= 4.5, (name, look, surface)


def test_the_terminals_own_colours_can_be_read():
    parts = {name: dict(re.findall(r"--([a-z-]+):([^;}]+)", body)) for name, body in PARTS.findall(STYLE) if "term" in name}
    assert set(parts) == {".term-night", ".term-green", ".term-amber", ".term-paper"}
    for name, colours in parts.items():
        for written in WRITTEN:
            for surface in ("well", "panel", "raise"):
                assert contrast(colours[written], colours[surface]) >= 4.5, (name, written, surface)
