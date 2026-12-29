"""make-document, the program that lays a text out as a Word file (services/komet-engine/make-document)."""
import json
import subprocess
import sys
from pathlib import Path

import docx
import pytest

HERE = Path(__file__).resolve().parents[2] / "komet-engine"
TEXT = """---
title: Why the Sky Changes Colors
author: Ana Cruz
---
## Introduction
The sky is **blue** because *small* molecules in the air scatter short waves of light far more than long ones (NASA, 2023).

## Dusk
It turns red when the light has a long way to go through the air at the end of the day (Bohren, 1985).

- one

| Color | Length |
|---|---|
| Blue | 450 |

## References
NASA. (2023). *Why is the sky blue?* A page.

Bohren, C. (1985). Colors of the sky. *The Physics Teacher*, *23*(5), 267.
"""


def make(folder, text=TEXT, *more, to="a.docx"):
    (folder / "a.md").write_text(text, encoding="utf-8")
    return subprocess.run([sys.executable, str(HERE / "make-document"), "a.md", to, *more], cwd=folder, capture_output=True, text=True, timeout=60)


def test_an_apa_paper_is_laid_out_and_passes_its_own_measuring(tmp_path):
    done = make(tmp_path, TEXT, "--style", "apa", "--words", "1500:1500")
    assert done.returncode == 0 and "too few" in done.stdout and "PROBLEM: APA" not in done.stdout, done.stdout + done.stderr
    lines = [line.text for line in docx.Document(tmp_path / "a.docx").paragraphs if line.text]
    assert lines[:3] == ["Why the Sky Changes Colors", "Ana Cruz", "[Institution Name]"] and "[Instructor Name]" in lines
    assert "Introduction" not in lines and lines.count("Why the Sky Changes Colors") == 2  # APA: the title stands over it instead
    assert lines[-3] == "References" and lines[-2].startswith("Bohren") and lines[-1].startswith("NASA")


def test_the_marks_of_markdown_become_type(tmp_path):
    make(tmp_path)
    made = docx.Document(tmp_path / "a.docx")
    runs = {run.text: (run.bold, run.italic) for line in made.paragraphs for run in line.runs}
    assert runs["blue"] == (True, None) and runs["small"] == (None, True) and "*" not in "".join(line.text for line in made.paragraphs)
    assert [cell.text for row in made.tables[0].rows for cell in row.cells] == ["Color", "Length", "Blue", "450"]


def test_an_mla_paper_has_its_own_head_and_list(tmp_path):
    make(tmp_path, TEXT, "--style", "mla")
    made = docx.Document(tmp_path / "a.docx")
    lines = [line.text for line in made.paragraphs]
    assert lines[:2] == ["Ana Cruz", "[Instructor Name]"] and "Works Cited" in lines
    assert made.sections[0].header.paragraphs[0].text.startswith("Cruz")


@pytest.mark.parametrize("text, to, says", [(TEXT, "a.txt", "has to end with"), ("![A](none.png)", "a.docx", "there is no picture")])
def test_what_cannot_be_made_is_said_and_nothing_is_written(tmp_path, text, to, says):
    done = make(tmp_path, text, to=to)
    assert done.returncode != 0 and says in done.stderr and not (tmp_path / to).exists()


# ---- as the tool the agent calls ----------------------------------------------------------------------------------------
@pytest.fixture
def tool(tmp_path, tmp_path_factory):
    from importlib.util import module_from_spec, spec_from_file_location
    spec = spec_from_file_location("webtools_here", HERE / "webtools.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    module.KEPT = str(tmp_path_factory.mktemp("kept"))

    def call(**given):
        said = module.call("make_document", given, str(tmp_path))
        return said["content"][0]["text"], said["isError"]
    call.tools = lambda web: [one["name"] for one in module.answer({"id": 1, "method": "tools/list"}, "/", web)["result"]["tools"]]
    call.module = module
    return call


def test_the_tool_makes_it_and_makes_it_again_from_the_text_beside_it(tool, tmp_path):
    said, failed = tool(file="essay.docx", text="## One\nThe sky is blue.", style="apa", words=1500, title="The Sky", course="PHY 1")
    assert not failed and "too few" in said and "Its text is in essay.md" in said and str(tmp_path) not in said
    assert (tmp_path / "essay.md").read_text().startswith("---\ntitle: The Sky\ncourse: PHY 1\n---\n## One")
    with (tmp_path / "essay.md").open("a") as file:
        file.write("\n\nIt is red at dusk.\n")
    said, failed = tool(file="essay.docx", style="apa", instructor="Dr. Lee")
    lines = [line.text for line in docx.Document(tmp_path / "essay.docx").paragraphs]
    assert not failed and {"It is red at dusk.", "The Sky", "PHY 1", "Dr. Lee"} <= set(lines)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["essay.docx", "essay.md"]


def test_the_tool_replaces_nothing_the_person_made(tool, tmp_path):
    docx.Document().save(tmp_path / "essay.docx")
    before = (tmp_path / "essay.docx").read_bytes()
    said, failed = tool(file="essay.docx", text="New.")
    assert failed and "somebody else" in said and (tmp_path / "essay.docx").read_bytes() == before and not (tmp_path / "essay.md").exists()
    (tmp_path / "notes.md").write_text("Mine.")
    said, failed = tool(file="notes.docx", text="New.")
    assert failed and "already" in said and (tmp_path / "notes.md").read_text() == "Mine."


@pytest.mark.parametrize("given", [{"file": "../a.docx", "text": "x"}, {"file": "/etc/a.docx", "text": "x"}, {"file": "a.docx"},
                                   {"file": ""}, {}])
def test_the_tool_stays_in_the_folder_and_asks_for_what_is_missing(tool, tmp_path, given):
    assert tool(**given)[1] is True and list(tmp_path.iterdir()) == []


def test_without_the_internet_only_the_documents_are_offered(tool):
    assert tool.tools(True) == ["web_search", "web_pictures", "make_document"] and tool.tools(False) == ["make_document"]


def test_the_tool_reads_from_the_conversation_what_was_asked_for(tool, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(HERE))
    import anew
    monkeypatch.setattr(anew, "RECORDS", str(tmp_path / "records"))
    events = tmp_path / "records" / "0a1b" / "events"
    events.mkdir(parents=True)
    for number, text in enumerate(("Write a 1,500 word essay in APA.", "Before you tell me that it is done, write 99 words in MLA.")):
        (events / f"event-0000{number}-a.json").write_text(json.dumps(
            {"kind": "MessageEvent", "source": "user", "llm_message": {"content": [{"type": "text", "text": text}]}}))
    (tmp_path / "work").mkdir()
    text = "The sky is blue on every clear day of the year.\n\nProfessor Alan Reed"
    given = {"file": "a.docx", "text": text, "instructor": "Dr. Ruiz", "words": 10}  # what the model says was asked for does not count
    said = tool.module.call("make_document", given, str(tmp_path / "work"), "@0a1b")["content"][0]["text"]
    assert "1,500 was asked for" in said and "a list headed References" in said and "Dr. Ruiz" in said.split("may be invented")[1]


def test_the_text_it_left_may_be_written_anew_until_somebody_changes_it(tool, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(HERE))
    import anew
    tool(file="essay.docx", text="The sky is blue.")
    assert anew.beside_ours(str(tmp_path / "essay.md"))
    (tmp_path / "essay.md").write_text("The person's.")
    assert not anew.beside_ours(str(tmp_path / "essay.md")) and not anew.beside_ours(str(tmp_path / "other.md"))


@pytest.mark.parametrize("after, order", [("", "One New End"), ("## One", "One New End"), ("End", "One End New"), ("Nowhere", "One New End")])
def test_more_is_put_where_it_belongs(tool, tmp_path, after, order):
    tool(file="a.docx", text="## One\na\n\n## Conclusion\nEnd\n\n## References\nX. (2020). Y.")
    said, failed = tool(file="a.docx", add="New", after="Conclusion" if after == "End" else after)
    words = (tmp_path / "a.md").read_text().split()
    assert not failed and [word for word in words if word in ("One", "New", "End")] == order.split() and words.index("New") < words.index("References")


def test_a_text_that_is_too_short_does_not_make_way_for_a_shorter_one(tool, tmp_path):
    tool(file="a.docx", text="word " * 60, words=100)
    said, failed = tool(file="a.docx", text="word " * 40, words=100)
    assert failed and "About 40 words" in said and '{"file": "a.docx", "add": ' in said and (tmp_path / "a.md").read_text().count("word") == 60
    (tmp_path / "a.md").write_text("word " * 20)  # written over with the file editor
    said, failed = tool(file="a.docx", words=100)
    assert failed and "is in a.md again" in said and (tmp_path / "a.md").read_text().count("word") == 60
    assert not tool(file="a.docx", text="word " * 105, words=100)[1] and not tool(file="a.docx", text="word " * 98, words=100)[1]
    assert (tmp_path / "a.md").read_text().count("word") == 98


@pytest.mark.parametrize("front, title", [("", "Of Light"), ("---\ntitle: The Sky\n---\n", "The Sky")])
def test_a_title_stands_over_the_text_once(tmp_path, front, title):
    make(tmp_path, front + "# Of Light\n\nIt is blue.\n\n## More\n\nIt is red.", "--style", "mla")
    assert [line.text for line in docx.Document(tmp_path / "a.docx").paragraphs][4:] == [title, "It is blue.", "More", "It is red."]


def test_the_lines_of_an_address_stay_lines_and_a_wrapped_paragraph_is_one(tmp_path):
    make(tmp_path, "---\ntitle: A letter\n---\nDear Sir,\n\nAna Cruz\n12 Elm Street\n\n"
         "This line is long because somebody wrapped the paragraph at eighty characters\nand goes on.")
    lines = [line.text for line in docx.Document(tmp_path / "a.docx").paragraphs]
    assert lines[0] == "Dear Sir," and lines[1] == "Ana Cruz\n12 Elm Street" and lines[2].endswith("characters and goes on.")


def test_a_name_it_forgot_is_made_from_the_title(tool, tmp_path):
    assert not tool(text="It is blue.", title="Why the Sky?")[1] and (tmp_path / "Why_the_Sky.docx").is_file()
    said, failed = tool(add="It is red too.")
    assert not failed and "Why_the_Sky.docx is written" in said and "It is red too." in (tmp_path / "Why_the_Sky.md").read_text()


def test_what_was_written_after_the_sources_goes_before_them(tmp_path):
    make(tmp_path, TEXT + "\n## Conclusion\nIt is light.\n", "--style", "apa")
    lines = [line.text for line in docx.Document(tmp_path / "a.docx").paragraphs if line.text]
    assert lines[-5:-2] == ["Conclusion", "It is light.", "References"] and lines[-2].startswith("Bohren")


def test_a_formula_is_written_in_signs_and_money_stays_money(tmp_path):
    make(tmp_path, "It goes with $\\lambda^{-4}$ in $N_2$, at $10^{-7}$ m. It costs $5 or $6.\n\nStudent Name")
    line, name = docx.Document(tmp_path / "a.docx").paragraphs[-2:]
    assert line.text == "It goes with λ−4 in N2, at 10−7 m. It costs $5 or $6." and name.text == "[Student Name]"
    assert [run.text for run in line.runs if run.font.superscript] == ["−4", "−7"] and [run.text for run in line.runs if run.font.subscript] == ["2"]


def test_a_second_conclusion_takes_the_place_of_the_first_and_new_sources_join_the_list(tool, tmp_path):
    tool(file="a.docx", text="## One\na\n\n## Conclusion\nOld end\n\n## References\nX. (2020). Y.")
    tool(file="a.docx", add="## Two\nb\n\n## Conclusion\nNew end\n\n## References\nX. (2020). Y.\n\nZ. (2021). W.")
    lines = [line for line in (tmp_path / "a.md").read_text().split("\n") if line.strip()]
    assert lines == ["## One", "a", "## Two", "b", "## Conclusion", "New end", "## References", "X. (2020). Y.", "Z. (2021). W."]


def test_a_sentence_is_corrected_by_the_same_tool(tool, tmp_path):
    tool(file="a.docx", text="## One\nThe sky is green today.\n\nIt is wide.")
    said, failed = tool(file="a.docx", **{"replace": "The sky is green today.", "with": "The sky is blue (NASA, 2022)."})
    assert not failed and "a.docx is written" in said and "blue (NASA, 2022)" in (tmp_path / "a.md").read_text()
    assert "The sky is blue (NASA, 2022)." in [line.text for line in docx.Document(tmp_path / "a.docx").paragraphs]
    said, failed = tool(file="a.docx", **{"replace": "The sea is deep and cold.", "with": "x"})
    assert failed and "Nothing was changed there" in said and "blue" in (tmp_path / "a.md").read_text()


LONG = "The sky is blue because the air scatters the short waves of the light more than the long ones, in every direction."


def test_new_sections_are_added_though_the_correction_beside_them_does_not_fit(tool, tmp_path):
    tool(file="a.docx", text=f"## One\n{LONG}\n\n## Conclusion\nOld end.")
    said, failed = tool(file="a.docx", add=f"## Its heading\n\n## One\n{LONG}\n\n## Two\nb", **{"replace": "Not there at all.", "with": "x"})
    text = (tmp_path / "a.md").read_text()
    assert not failed and "are not in the document" in said and text.count(LONG) == 1 and text.count("## One") == 1
    assert "Its heading" not in text and text.index("## Two") < text.index("## Conclusion")


def test_a_paragraph_quoted_nearly_right_is_corrected(tool, tmp_path):
    tool(file="a.docx", text=f"## One\n{LONG}\n\nIt is wide.")
    said, failed = tool(file="a.docx", **{"replace": LONG.replace("every direction", "all directions"), "with": "It is blue (NASA, 2022)."})
    text = (tmp_path / "a.md").read_text()
    assert not failed and "It is blue (NASA, 2022)." in text and LONG not in text and "It is wide." in text


def test_two_lists_of_sources_become_one(tool, tmp_path):
    tool(text="## One\nBlue (NOAA, 2023).\n\n## References\nNOAA. (2023). Clouds. https://a.example/1\n\n## References\nX. (2020). Y.\n"
              "\nNational Office (NOAA). (2023). Clouds. https://a.example/1", title="Sky")
    lines = [line for line in (tmp_path / "Sky.md").read_text().split("\n") if line.strip()]
    assert lines[-3:] == ["## References", "NOAA. (2023). Clouds. https://a.example/1", "X. (2020). Y."] and lines.count("## References") == 1


def test_a_text_that_is_long_enough_is_not_made_longer(tool, tmp_path):
    tool(file="a.docx", text="## One\n" + "word " * 98, words=100)
    said, failed = tool(file="a.docx", add="## Two\n" + "more " * 60, words=100)
    assert failed and "long enough" in said and "more" not in (tmp_path / "a.md").read_text()
    assert not tool(file="a.docx", text="## One\n" + "word " * 104, words=100)[1]
    assert not tool(file="a.docx", words=100, replace="## One", **{"with": "## One\n\n" + "cited " * 7})[1]  # over by a little: a correction


def test_of_too_much_that_is_added_only_what_fits_is_taken(tool, tmp_path):
    tool(file="a.docx", text="## One\n" + "word " * 60 + "\n\n## Conclusion\nEnd.\n\n## References\nX. (2020). Y.", words=100)
    said, failed = tool(file="a.docx", words=100, add="## Two\n\n" + "more " * 30 + "\n\n" + "much " * 40 + "\n\n## Three\n\n" + "late " * 90
                        + "\n\n## References\nZ. (2021). W.")
    text = (tmp_path / "a.md").read_text()
    assert not failed and "Only as much of `add` was taken as fits 100 words" in said and text.count("more") == 30
    assert "much" not in text and "Three" not in text and text.count("## References") == 1 and "Z. (2021). W." in text
    assert text.index("more") < text.index("## Conclusion")


def test_a_section_sent_again_does_not_stand_there_twice(tool, tmp_path):
    tool(file="a.docx", text=f"## One\n{LONG} It is old and it is a longer sentence.\n\n## Two\nb\n\n## Conclusion\nEnd.")
    tool(file="a.docx", add=f"## One\n{LONG} It is new (NOAA, 2023) and that is right.\n\n## Two\nc\n\n## Three\nd")
    lines = [line for line in (tmp_path / "a.md").read_text().split("\n") if line.strip()]
    assert lines == ["## One", f"{LONG} It is new (NOAA, 2023) and that is right.", "## Two", "b", "c", "## Three", "d", "## Conclusion", "End."]


@pytest.mark.parametrize("sources", ["", "\n\n## References\n\nX. (2020). Y."])
def test_the_conclusion_stays_the_last_section(tool, tmp_path, sources):
    tool(file="a.docx", text=f"# Sky\n\n## One\na\n\n### Conclusion\nEnd.{sources}\n\n## Two\nb")
    lines = [line for line in (tmp_path / "a.md").read_text().split("\n") if line.strip()]
    assert lines == ["# Sky", "## One", "a", "## Two", "b", "## Conclusion", "End.", *(["## References", "X. (2020). Y."] if sources else [])]
    before = (tmp_path / "a.md").read_text()
    assert not tool(file="a.docx")[1] and (tmp_path / "a.md").read_text() == before


def test_new_sections_given_as_the_whole_text_are_added(tool, tmp_path):
    tool(file="a.docx", text="## One\n" + "word " * 60, words=100)
    assert not tool(file="a.docx", text="## Two\n" + "more " * 20, words=100)[1]
    text = (tmp_path / "a.md").read_text()
    assert text.count("word") == 60 and text.count("more") == 20
    assert not tool(file="b.docx", text="## One\n" + "word " * 60)[1] and not tool(file="b.docx", text="## Two\nShort.")[1]
    assert "word" not in (tmp_path / "b.md").read_text()  # no length was asked for: it is the new text
