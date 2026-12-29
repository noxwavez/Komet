"""web-pictures, the agent's command (services/komet-engine/web-pictures), against a stand-in for Wikimedia Commons."""
import importlib.util
import io
import json
import urllib.error
import urllib.parse
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

Image = pytest.importorskip("PIL.Image")
FILE = Path(__file__).resolve().parents[2] / "komet-engine" / "web-pictures"
loader = SourceFileLoader("web_pictures", str(FILE))
tool = importlib.util.module_from_spec(importlib.util.spec_from_loader("web_pictures", loader))
loader.exec_module(tool)


def drawn(kind="PNG", size=(640, 480)):
    made = io.BytesIO()
    Image.new("RGB", size, "blue").save(made, kind)
    return made.getvalue()


def page(number, title, address):
    about = {"Artist": {"value": "<a href='x'>Ann &amp; Bo</a>"}, "LicenseShortName": {"value": "CC0"}, "ImageDescription": {"value": "<b>A sky</b>"}}
    info = {"url": address, "thumburl": address, "descriptionurl": "https://c.example.org/" + title, "extmetadata": about}
    return {"index": number, "title": "File:" + title, "imageinfo": [info]}


@pytest.fixture
def commons(monkeypatch, tmp_path):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy:3128")
    monkeypatch.setattr(tool.time, "sleep", lambda seconds: None)
    monkeypatch.chdir(tmp_path)
    asked = []

    def set_up(answers, files):
        """`answers`: what the search says, call by call (the last one stays); `files`: address to bytes."""
        def urlopen(request, timeout):
            assert "github.com/noxwavez/Komet" in request.get_header("User-agent")
            if request.full_url.startswith(tool.SERVICE):
                asked.append(urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)["gsrsearch"][0].split(" filetype:")[0])
                told = answers[min(len(asked), len(answers)) - 1]
                if isinstance(told, Exception):
                    raise told
                return io.BytesIO(json.dumps(told).encode())
            return io.BytesIO(files[request.full_url])
        monkeypatch.setattr(tool.urllib.request, "urlopen", urlopen)
        return asked
    return set_up


BUSY = {"error": {"code": "busy", "info": "Search is currently too busy."}}


def found(*pages):
    return {"query": {"pages": {str(i): each for i, each in enumerate(pages)}}}


def test_it_saves_real_pictures_and_says_whose_they_are(commons, tmp_path, capsys):
    commons([found(page(2, "Sky two.webp", "https://u/2"), page(1, "Blue Sky!.png", "https://u/1"), page(3, "Broken.png", "https://u/3"),
                   page(4, "Tiny.png", "https://u/4"))],
            {"https://u/1": drawn(), "https://u/2": drawn("WEBP"), "https://u/3": b"<html>no</html>", "https://u/4": drawn(size=(40, 40))})
    (tmp_path / "blue-sky.png").write_text("mine")
    assert tool.main(["blue", "sky", "4"]) == 0
    out = capsys.readouterr().out
    assert sorted(p.name for p in tmp_path.iterdir()) == ["blue-sky-2.png", "blue-sky.png", "sky-two.jpg"]
    assert (tmp_path / "blue-sky.png").read_text() == "mine"
    assert out.startswith("1. blue-sky-2.png (640 x 480)\n   Shows: Blue Sky!. A sky\n   Credit: Ann & Bo, CC0, Wikimedia Commons\n")
    assert "2 saved in the current folder, 4 were asked for" in out and "![what it shows](blue-sky-2.png)" in out
    assert Image.open(tmp_path / "sky-two.jpg").format == "JPEG"


def test_busy_is_tried_again_and_is_not_nothing_found(commons, tmp_path, capsys):
    asked = commons([BUSY, BUSY, found(page(1, "Sky.png", "https://u/1"))], {"https://u/1": drawn()})
    assert tool.main(["Rayleigh scattering", "1"]) == 0 and asked == ["Rayleigh scattering"] * 3
    asked = commons([BUSY], {})
    asked.clear()
    assert tool.main(["Rayleigh scattering"]) == 1 and asked == ["Rayleigh scattering"] * 5
    assert "too busy" in capsys.readouterr().out and [p.name for p in tmp_path.iterdir()] == ["sky.png"]


def test_fewer_words_are_tried_but_never_one_of_several(commons, tmp_path, capsys):
    asked = commons([{}], {})
    assert tool.main(["pictures of the blue sky at noon"]) == 1 and asked == ["blue sky noon", "blue sky"]
    assert "none was saved" in capsys.readouterr().out and list(tmp_path.iterdir()) == []


def test_a_whole_question_finds_the_pictures_of_the_article_that_answers_it(monkeypatch):
    def ask(service, asked):
        if asked["generator"] == "search":
            assert asked["gsrsearch"] == "Rayleigh scattering sky blue"
            return [{"title": "Blue sky catastrophe"}, {"title": "Sky"}, {"title": "Rayleigh scattering"}]
        assert asked["titles"] == "Rayleigh scattering"
        at = "https://upload.example.org/wikipedia/commons/"
        logo, sunset, best = (page(1, name, at + name) for name in ("Logo.png", "Sunset sky.png", "Rayleigh sky.png"))
        logo["imageinfo"][0]["extmetadata"] = {}
        for one in (logo, sunset, best):
            one["imageinfo"][0]["mime"] = "image/png"
        return [logo, sunset, best]
    monkeypatch.setattr(tool, "ask", ask)
    words = "diagram of Rayleigh scattering explaining why the sky is blue"
    looks = list(tool.places(words))
    assert looks[:2] == [(tool.find, "Rayleigh scattering sky blue"), (tool.article, "Rayleigh scattering sky blue")]
    assert next(tool.places("Rayleigh scattering sky blue vs sunset red"))[0] is tool.article  # a thought: the article first
    assert [title for title, _ in tool.article(looks[1][1])] == ["Rayleigh sky.png", "Sunset sky.png"]


def test_without_the_internet_or_with_unfit_words_nothing_is_sent(commons, monkeypatch, capsys):
    asked = commons([OSError("no route")], {})
    assert [tool.main(words) for words in ([], ["--help"], ["sky", "0"], ["sky", "9"], ["x" * 201])] == [2] * 5 and asked == []
    assert tool.main(["sky"]) == 1 and "did not answer" in capsys.readouterr().out
    asked.clear()
    monkeypatch.setenv("HTTPS_PROXY", "")
    monkeypatch.delenv("https_proxy", raising=False)
    assert tool.main(["sky"]) == 1 and "no internet" in capsys.readouterr().out and asked == []


def test_an_address_gives_its_picture_or_the_pictures_of_its_page(commons, tmp_path, capsys):
    page = (b'<meta property="og:image" content="/top.png"><img src="data:image/gif;base64,xx">'
            b'<img src="s.png" srcset="s.png 300w, big.png 900w" alt="The big one">'
            b'<img src="/top.png"><img src="icon.png">')
    asked = commons([{}], {"https://a.example.org/x/page": page, "https://a.example.org/top.png": drawn(),
                           "https://a.example.org/x/big.png": drawn("JPEG"),
                           "https://a.example.org/x/icon.png": drawn(size=(16, 16))})
    assert tool.main(["https://a.example.org/x/page", "5"]) == 0 and asked == []
    out = capsys.readouterr().out
    assert sorted(p.name for p in tmp_path.iterdir()) == ["the-big-one.jpg", "top.png"] and "2 saved" in out and "Credit: a.example.org" in out
    assert tool.main(["https://a.example.org/top.png"]) == 0 and (tmp_path / "top-png-2.png").exists() is False and (tmp_path / "top-2.png").exists()


def test_an_address_that_gives_nothing_is_said(commons, monkeypatch, tmp_path, capsys):
    commons([{}], {"https://a.example.org/": b"<p>words</p>"})
    assert tool.main(["https://a.example.org/"]) == 1 and "no picture that can be saved" in capsys.readouterr().out

    def refused(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 403, "no", {}, None)
    monkeypatch.setattr(tool.urllib.request, "urlopen", refused)
    assert tool.main(["https://a.example.org/made-up.png"]) == 1 and "error 403" in capsys.readouterr().out and list(tmp_path.iterdir()) == []


def test_what_it_says_about_using_them_works_in_each_kind_of_file(tmp_path, monkeypatch):
    docx, pptx, openpyxl = pytest.importorskip("docx"), pytest.importorskip("pptx"), pytest.importorskip("openpyxl")
    from openpyxl.drawing.image import Image as Cell
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sky.png").write_bytes(drawn())
    document, slides, book = docx.Document(), pptx.Presentation(), openpyxl.Workbook()
    document.add_picture("sky.png", width=docx.shared.Inches(5.5))
    slides.slides.add_slide(slides.slide_layouts[6]).shapes.add_picture("sky.png", 0, 0, width=pptx.util.Inches(5))
    book.active.add_image(Cell("sky.png"), "E2")
    for made, name in ((document, "a.docx"), (slides, "a.pptx"), (book, "a.xlsx")):
        made.save(name)
    assert len(docx.Document("a.docx").inline_shapes) == 1 and len(pptx.Presentation("a.pptx").slides[0].shapes) == 1
    assert len(openpyxl.load_workbook("a.xlsx").active._images) == 1
    for part in ("doc.add_picture(", "shapes.add_picture(", "sheet.add_image(", "reportlab.platypus.Image(", "<img src="):
        assert part in tool.USE
