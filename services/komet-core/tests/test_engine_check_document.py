"""check-document, the program that measures what KOMET made (services/komet-engine/check-document)."""
import base64
import importlib.util
import io
import json
import os
import urllib.error
from importlib.machinery import SourceFileLoader
from pathlib import Path

import docx
import pytest
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt

FILE = Path(__file__).resolve().parents[2] / "komet-engine" / "check-document"
loader = SourceFileLoader("check_document", str(FILE))
tool = importlib.util.module_from_spec(importlib.util.spec_from_loader("check_document", loader))
loader.exec_module(tool)

LINE = "Small molecules in the air scatter short waves of light far more than long ones, and this holds on every clear day of the year. "
ASKED = "Write a 1,500 word essay in APA format about the sky."


@pytest.fixture(autouse=True)
def web(monkeypatch):
    """The internet: {address: what it answers, or the number it refuses with}. Nothing else is there."""
    there = {}

    def urlopen(request, timeout):
        found = there.get(request.full_url, OSError("no way"))
        if isinstance(found, int):
            raise urllib.error.HTTPError(request.full_url, found, "", {}, None)
        if isinstance(found, OSError):
            raise found
        return io.BytesIO(found.encode())
    monkeypatch.setattr(tool.urllib.request, "urlopen", urlopen)
    return there


def good(path, paragraphs=15):
    made = docx.Document()
    normal, part = made.styles["Normal"], made.sections[0]
    normal.font.name, normal.font.size, normal.paragraph_format.line_spacing = "Times New Roman", Pt(12), 2.0
    part.left_margin = part.right_margin = part.top_margin = part.bottom_margin = Inches(1)
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    part.header.paragraphs[0]._p.append(field)
    made.add_paragraph("Why the Sky Changes Colors")
    made.add_paragraph("[Instructor Name]")
    made.add_page_break()
    for _ in range(paragraphs):
        made.add_paragraph(LINE * 4 + "NASA says so (NASA, 2023).").paragraph_format.first_line_indent = Inches(0.5)
    made.add_page_break()
    made.add_paragraph("References")
    made.add_paragraph("NASA. (2023). Why is the sky blue? https://sky.example.net/blue").paragraph_format.first_line_indent = Inches(-0.5)
    made.save(path)
    return str(path)


def bad(path):
    made = docx.Document()
    for line in ("Why the Sky Changes Colors", "PHY-101: Physics", "Professor Alan Reed", LINE * 5, "Sunsets are red (Nobody, 2019).", "References",
                 "Smith, J. (2020). Light in the air. https://doi.org/10.9999/none", "Bohren, C. (2006). Clouds and light. https://sky.example.net/gone",
                 "Adams, B. (2001). A book on light that nobody can find."):
        made.add_paragraph(line)
    made.save(path)
    return str(path)


def look(path, asked=ASKED, online=True, **spans):
    given = {name: tool.wanted(asked, name[:-1]) for name in ("words", "pages", "slides")} | spans
    return tool.look(path, asked, given["words"], given["pages"], given["slides"], "apa" if "APA" in asked else None, online)


def test_a_good_essay_has_no_problem(tmp_path, web):
    web["https://sky.example.net/blue"] = "<title>Why the sky is blue</title>"
    said = look(good(tmp_path / "a.docx"))
    assert not [line for line in said if line.startswith("PROBLEM")], said
    assert any("1,500 was asked for: met." in line for line in said)
    assert any(line.startswith("TO FILL IN") and "[Instructor Name]" in line for line in said)
    assert 'https://sky.example.net/blue opens: "Why the sky is blue".' in said


def test_what_is_wrong_with_a_bad_one_is_named(tmp_path, web):
    web.update({"https://doi.org/api/handles/10.9999/none": 404, "https://sky.example.net/gone": 404})
    said = "\n".join(look(bad(tmp_path / "a.docx")))
    for part in ("too few", "a title page of its own", "a page number in the header", "double line spacing", "hanging indents", "alphabetical order",
                 "(Nobody, 2019) is cited", "never cited: Smith, J.", "There is no DOI 10.9999/none", "https://sky.example.net/gone is not there (404)",
                 "PHY-101; Professor Alan Reed", "NOT SHOWN TO EXIST"):
        assert part in said, part


def test_what_the_person_named_is_not_called_invented(tmp_path):
    asked = "An essay for PHY-101 with Professor Alan Reed, please."
    assert "may be invented:" not in "\n".join(look(bad(tmp_path / "a.docx"), asked, online=False))


def test_a_doi_that_belongs_to_something_else(web):
    web["https://doi.org/api/handles/10.1/a"] = json.dumps({"responseCode": 1})
    web["https://api.crossref.org/works/10.1%2Fa"] = json.dumps({"message": {"title": ["Growth of wheat under drought"]}})
    assert "belongs to something else" in tool.link("https://doi.org/10.1/a", "Smith, J. (2020). Light in the air.")
    assert "exists" in tool.link("https://doi.org/10.1/a", "Jones. (2019). Growth of wheat under drought.")


@pytest.mark.parametrize("answer, says", [(403, "could not be told"), (500, "could not be told"), (OSError("x"), "could not be told"),
                                          ("<title>Page not found</title>", "PROBLEM"), ("plain", "opens.")])
def test_only_what_is_known_to_be_missing_is_a_problem(web, answer, says):
    web["https://a.example.net/x"] = answer
    said = tool.link("https://a.example.net/x", "")
    assert says in said and said.startswith("PROBLEM") == (says == "PROBLEM")


@pytest.mark.parametrize("asked, span", [
    ("no less than 300 words", (300, None)), ("a 1,500 word essay", (1500, 1500)), ("a 1500-word essay", (1500, 1500)),
    ("at least 800 words", (800, None)), ("500+ words", (500, None)),
    ("no more than 300 words", (None, 300)),
    ("between 500 and 750 words", (500, 750)), ("500-750 words", (500, 750)), ("an essay", None),
    ("a 1,500 word essay. Now make it 1,000 words", (1000, 1000)), ("a 1,500 word essay. Add 200 words on Mars", (1500, 1500)),
    ("a 1,500 word essay. Make it 200 words longer", (1500, 1500)), ("slides with 20 words per slide", None)])
def test_how_many_words_were_asked_for(asked, span):
    assert tool.wanted(asked, "word") == span


def test_near_enough_is_met_for_a_plain_number_only():
    assert "met" in tool.held_to("Words", 1360, (1500, 1500), 0.1) and "too few" in tool.held_to("Words", 1340, (1500, 1500), 0.1)
    assert "too few" in tool.held_to("Words", 1499, (1500, None), 0.1) and "too many" in tool.held_to("Slides", 11, (10, 10), 0)


def test_the_documents_of_this_turn_are_found(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tool.os, "_exit", lambda code: None)
    good(tmp_path / "new.docx")
    good(tmp_path / "old.docx")
    os.utime("old.docx", (1, 1))
    for name, text in {"AGENTS.md": LINE * 20, "note.txt": "Buy milk.", "long.md": LINE * 20, "a.py": "1"}.items():
        Path(name).write_text(text)
    asked = base64.b64encode(ASKED.encode()).decode()
    tool.main(["--since", "2026-01-01T00:00:00.123", "--asked", asked, "--offline"])
    said = capsys.readouterr().out
    assert "Measure again: check-document new.docx --words 1500:1500 --style apa" in said and "long.md" not in said and "not tried" in said
    assert not any(name in said for name in ("old.docx", "AGENTS", "note.txt", "a.py\n"))
    Path("new.docx").unlink()
    tool.main(["--since", "2026-01-01T00:00:00", "--offline"])
    assert "long.md" in capsys.readouterr().out
    tool.main(["--since", "2026-01-01T00:00:00", "--office", "--offline"])
    assert "long.md" not in capsys.readouterr().out


def test_a_damaged_file_is_said_and_no_traceback(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(tool.os, "_exit", lambda code: None)
    (tmp_path / "a.docx").write_bytes(b"no")
    tool.main([str(tmp_path / "a.docx")])
    assert "could not be opened" in capsys.readouterr().out


def test_mla_names_its_sources_without_a_year(tmp_path):
    (tmp_path / "a.md").write_text("---\ntitle: Bees\n---\n" + LINE * 6 + "Bees use the sun (Seeley 45), and light (\"How Bees\").\n\n## Works Cited\n"
                                   "Seeley, Thomas. The Wisdom of the Hive. 1995, books.example.net/hive.\n"
                                   "\"How Bees See.\" Nature Page, 2017, page.example.net/bees.\n")
    said = tool.look(str(tmp_path / "a.md"), "", None, None, None, "mla", False)
    assert "Sources: 2 in the list, and each is named in the text." in said and "PROBLEM" not in str(said) and "NOT SHOWN" not in str(said)
    with (tmp_path / "a.md").open("a") as file:
        file.write("Dyer, Fred. Spatial Memory. 1994, dyer.example.net/x.")
    (tmp_path / "a.pdf").write_bytes(b"%PDF: the text beside it is what is read")
    said = tool.look(str(tmp_path / "a.pdf"), "", None, None, None, "mla", False)
    assert [line[:62] for line in said if line.startswith("PROBLEM")] == ["PROBLEM: This source is in the list and never cited: Dyer, Fre"]


def test_an_ending_that_is_there_twice_and_a_formula_in_code_are_problems(tmp_path):
    made = docx.Document()
    for head in ("Rayleigh", "Notes", "Notes", "Conclusion", "Conclusion"):
        made.add_heading(head, 1)
        made.add_paragraph(LINE + (" It goes with $\\lambda^{-4}$." if head == "Rayleigh" else " It costs $5 or $6."))
    made.save(tmp_path / "a.docx")
    said = str(tool.look(str(tmp_path / "a.docx"), "", None, None, None, None, False))
    assert 'The heading "Conclusion" is there 2 times' in said and '"Notes"' not in said and "between $ signs" in said


def test_a_short_name_given_with_the_long_one_is_right_in_apa():
    entry = "Optical Society of America. (n.d.). Why is the sky blue? https://a.example/1"
    said = str(tool.sources("Blue wins (Optical Society of America [OSA], n.d.). Red stays (OSA, n.d.).", [entry]))
    assert "PROBLEM" not in said and "PROBLEM" in str(tool.sources("Blue wins (Optical Club [OC], n.d.).", [entry]))
