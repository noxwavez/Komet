"""Looking at a conversation's files in the hub page: a picture as a picture, a text as text, a page only in a closed box."""
import asyncio
import json
import re
import shlex

import pytest
from test_hub_gateway import BROWSER, KEY, Hub

from komet.hub.preview import (
    BOXED,
    CUT,
    MAX_PAGE,
    MAX_PICTURE,
    MAX_TEXT,
    STILL,
    UNLAID,
    UNREAD,
    Laid,
    Sheets,
    as_text,
    document,
    kind_of,
    pages,
    pdf_name,
    picture_type,
    saved,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
SVG = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script><circle r="4"/></svg>'
PAGE = b"<!doctype html><title>Report</title><script>document.title='ran'</script><p>Hello</p>"


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    from komet.hub import accounts as accounts_module
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


@pytest.fixture
def hub(tmp_path):
    made = Hub(tmp_path)
    yield made
    made.accounts.close()
    made.conversations.close()


def run(coroutine):
    return asyncio.run(coroutine)


async def begin(hub, client, files):
    conversation = (await client.post("/hub/api/conversations", json={"text": "Make a report."}, headers=BROWSER)).json()["id"]
    folder = hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
    hub.engine.files = {f"{folder}/{name}": data for name, data in files.items()}
    return conversation, f"/hub/api/conversations/{conversation}/files/view"


@pytest.mark.parametrize("path, look", [
    ("chart.png", "picture"), ("out/Photo.JPG", "picture"), ("logo.svg", "picture"), ("index.html", "page"), ("a/b/page.HTM", "page"),
    ("notes.md", "text"), ("main.py", "text"), ("archive.tar.gz", None), ("Makefile", None),
    # A csv was only a text; it is laid out as a table too now, with its text under it. The kinds after it were downloads only.
    ("data.csv", "document"), ("data.tsv", "text"), ("old.doc", "document"), ("sums.XLS", "document"), ("talk.ppt", "document"),
    ("letter.odt", "document"), ("sums.ods", "document"), ("talk.odp", "document"), ("letter.rtf", "document"),
    ("letter.dot", None), ("sums.xlt", None),
    # Documents are shown as their text since the engine has a reader for them; before, report.docx was a download only.
    ("report.docx", "document"), ("Budget.XLSX", "document"), ("deck.pptx", "document"), ("out/paper.pdf", "document"),
    (".gitignore", None), ("picture.png.exe", None), ("noending.", None), ("", None), (None, None),
])
def test_how_a_file_is_looked_at_is_decided_by_its_ending_alone(path, look):
    assert kind_of(path) == look


def test_a_picture_must_begin_as_its_ending_says():
    assert picture_type("a.png", PNG) == "image/png" and picture_type("a.jpg", b"\xff\xd8\xff\xe0") == "image/jpeg"
    assert picture_type("a.gif", b"GIF89a") == "image/gif" and picture_type("a.svg", SVG) == "image/svg+xml"
    assert picture_type("a.png", b"<html>") is None and picture_type("a.svg", b"<html><body>") is None and picture_type("a.txt", PNG) is None
    assert as_text(b"abc\xff", 10) == ("abc\ufffd", False) and as_text(b"x" * 11, 10) == ("x" * 10, True)


def test_a_picture_is_served_as_that_picture_and_can_run_nothing(hub):
    async def scenario():
        async with hub.signed() as client:
            _, view = await begin(hub, client, {"chart.png": PNG, "logo.svg": SVG, "fake.png": PAGE})
            picture = await client.get(view, params={"path": "chart.png"})
            assert picture.status_code == 200 and picture.content == PNG and picture.headers["content-type"] == "image/png"
            assert picture.headers["x-content-type-options"] == "nosniff" and picture.headers["content-security-policy"] == STILL
            drawing = await client.get(view, params={"path": "logo.svg"})
            assert drawing.headers["content-type"] == "image/svg+xml" and drawing.headers["content-security-policy"] == STILL
            assert "sandbox" in STILL and "script-src" not in STILL and "default-src 'none'" in STILL  # the script in it never runs
            fake = await client.get(view, params={"path": "fake.png"})
            assert fake.status_code == 415 and b"<script>" not in fake.content

    run(scenario())


def test_a_text_and_a_page_come_as_text_and_only_the_beginning_of_a_long_one(hub):
    async def scenario():
        async with hub.signed() as client:
            _, view = await begin(hub, client, {"notes.md": b"# Title\n<script>x</script>", "index.html": PAGE, "big.log": b"y" * (MAX_TEXT + 500)})
            notes = await client.get(view, params={"path": "notes.md"})
            assert notes.headers["content-type"].startswith("application/json")
            assert notes.json() == {"kind": "text", "text": "# Title\n<script>x</script>", "cut": False}
            page = (await client.get(view, params={"path": "index.html"})).json()
            assert page["kind"] == "page" and page["text"] == PAGE.decode() and page["cut"] is False  # a page is text until asked for
            big = (await client.get(view, params={"path": "big.log"})).json()
            assert big["cut"] is True and len(big["text"]) == MAX_TEXT

    run(scenario())


def test_a_page_is_rendered_only_on_request_and_only_in_a_box_without_origin_or_network(hub):
    async def scenario():
        async with hub.signed() as client:
            _, view = await begin(hub, client, {"index.html": PAGE, "notes.md": b"# x", "huge.html": b"<p>" * MAX_PAGE})
            shown = await client.get(view, params={"path": "index.html", "page": "1"})
            assert shown.status_code == 200 and shown.content == PAGE and shown.headers["content-type"] == "text/html; charset=utf-8"
            policy = shown.headers["content-security-policy"]
            assert policy == BOXED and policy.startswith("sandbox allow-scripts;") and "allow-same-origin" not in policy
            assert "default-src 'none'" in policy and "connect-src" not in policy and "form-action 'none'" in policy
            assert "frame-ancestors 'self'" in policy and "http" not in policy and "'self'" not in policy.replace("frame-ancestors 'self'", "")
            assert shown.headers["x-content-type-options"] == "nosniff" and shown.headers["cache-control"] == "no-store"
            only_text = await client.get(view, params={"path": "notes.md", "page": "1"})
            assert only_text.headers["content-type"].startswith("application/json")  # `page` means nothing for a file that is not a page
            assert (await client.get(view, params={"path": "huge.html", "page": "1"})).status_code == 413

    run(scenario())


def test_other_files_are_not_shown_and_another_account_sees_nothing(hub):
    async def scenario():
        async with hub.signed() as client, hub.signed("guest@example.org") as guest:
            # archive.zip stands for a file that is only a download; report.docx stood here until documents got a reader.
            conversation, view = await begin(hub, client, {"archive.zip": b"PK\x03\x04", "chart.png": PNG, "big.png": PNG + b"\x00" * MAX_PICTURE})
            assert (await client.get(view, params={"path": "archive.zip"})).status_code == 415
            assert (await client.get(view, params={"path": "missing.png"})).status_code == 404
            assert (await client.get(view, params={"path": "../chart.png"})).status_code == 400
            assert (await client.get(view, params={"path": "big.png"})).status_code == 413
            assert (await guest.get(view, params={"path": "chart.png"})).status_code == 404
            elsewhere = await client.get(view, params={"path": "chart.png"}, headers={"sec-fetch-site": "cross-site"})
            assert elsewhere.status_code == 403  # another site cannot put KOMET's pictures in its own page
            listed = (await client.get(f"/hub/api/conversations/{conversation}/files")).json()["files"]
            assert {item["path"]: item["look"] for item in listed} == {"archive.zip": None, "chart.png": "picture", "big.png": "picture"}
        async with hub.client() as nobody:
            assert (await nobody.get(view, params={"path": "chart.png"})).status_code == 401
        assert KEY not in "".join(str(call) for call in hub.engine.calls if "view" in str(call))

    run(scenario())


def test_the_page_puts_text_in_as_text_and_frames_a_page_without_same_origin(hub):
    async def scenario():
        async with hub.client() as client:
            page, script = (await client.get("/hub/")).text, (await client.get("/hub/hub.js")).text
        assert 'id="preview"' in page and 'id="preview-page" hidden' in page
        assert 'frame.setAttribute("sandbox","allow-scripts")' in script and "allow-same-origin" not in script and "srcdoc" not in script
        assert "lines.textContent=data.text" in script
        # "Open it" where this said "Download it": the preview has an Open beside the text, which in KOMET's window starts the
        # program for the document (the person could not find how to see a document's layout).
        # A document has a function of its own since it is shown as pages too (sheets), chosen by the look the list of
        # files gave it; the sentence stays for a document whose pages could not be laid out.
        assert 'file.look==="document"' in script and "The document's text. Open it for its layout." in script

    run(scenario())


def test_a_document_is_shown_as_the_text_the_engines_reader_finds_in_it(hub):
    async def scenario():
        async with hub.signed() as client, hub.signed("guest@example.org") as guest:
            files = {"report.docx": b"PK\x03\x04", "long.pdf": b"%PDF-1.4", "locked.pdf": b"%PDF-1.4", "odd.xlsx": b"PK", "notes.md": b"# Notes"}
            conversation, view = await begin(hub, client, files)
            folder = hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
            hub.engine.documents = {f"{folder}/report.docx": (0, "Shopping List\n\nItem\tPrice\nMilk\t3.50\n"),
                                    f"{folder}/long.pdf": (0, "Page 1\n\nwords\n" + CUT + "\n"),
                                    f"{folder}/locked.pdf": (3, "This PDF is locked with a password.\n"),
                                    f"{folder}/odd.xlsx": (3, "<script>alert(1)</script> anything a strange reader might print " + KEY)}
            shown = await client.get(view, params={"path": "report.docx"})
            assert shown.status_code == 200 and shown.json() == {"kind": "document", "text": "Shopping List\n\nItem\tPrice\nMilk\t3.50", "cut": False}
            assert shown.headers["x-content-type-options"] == "nosniff" and shown.headers["content-type"].startswith("application/json")
            assert (await client.get(view, params={"path": "long.pdf"})).json() == {"kind": "document", "text": "Page 1\n\nwords", "cut": True}
            locked = await client.get(view, params={"path": "locked.pdf"})
            assert locked.status_code == 415 and locked.json()["error"] == "This PDF is locked with a password."
            odd = await client.get(view, params={"path": "odd.xlsx"})  # only a sentence the reader is known to say is passed on
            assert odd.status_code == 415 and odd.json()["error"] == UNREAD and KEY not in odd.text
            assert (await client.get(view, params={"path": "missing.docx"})).status_code == 404
            assert (await client.get(view, params={"path": "../report.docx"})).status_code == 400
            assert (await guest.get(view, params={"path": "report.docx"})).status_code == 404
            hub.engine.links = {f"{folder}/out.docx": "/etc/passwd"}
            assert (await client.get(view, params={"path": "out.docx"})).status_code == 404  # a link that leads out of the folder
            sent = [call[2]["command"] for call in hub.engine.calls if call[1].endswith("execute_bash_command") and "doctext" in call[2]["command"]]
            # the reader is asked for real files of the folder only
            assert sent[0] == f"python3 /opt/komet/doctext.py {folder}/report.docx" and len(sent) == 4
            listed = (await client.get(f"/hub/api/conversations/{conversation}/files")).json()["files"]
            assert {item["path"]: item["look"] for item in listed}["report.docx"] == "document"

    run(scenario())


def test_an_engine_without_the_reader_says_so_and_a_long_text_is_held_to_the_pages_size():
    with pytest.raises(ValueError, match="cannot show documents yet"):
        document(127, "python3: can't open file")
    with pytest.raises(ValueError, match="cannot show documents yet"):
        document(-1, "")
    assert document(0, "x" * (MAX_TEXT + 50)) == ("x" * MAX_TEXT, False)
    assert document(0, "") == ("", False)


# A document as it looks: its first pages as pictures (komet/hub/preview.py, services/komet-engine/docpages.py).
def laid(stamp="18f4-9121", count=2, more=False):
    return 0, json.dumps({"stamp": stamp, "pages": count, "more": more}) + "\n", [PNG + bytes([number]) for number in range(1, count + 1)]


def sent(hub, word):
    return [call[2]["command"] for call in hub.engine.calls if call[1].endswith("execute_bash_command") and word in call[2]["command"]]


def test_a_documents_pages_are_laid_out_in_the_engine_and_served_as_png_pictures_that_run_nothing(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, view = await begin(hub, client, {"report.docx": b"PK\x03\x04", "my trip's plan.pptx": b"PK"})
            folder = hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
            hub.engine.layouts = {f"{folder}/report.docx": laid(more=True), f"{folder}/my trip's plan.pptx": laid("aa-1", 1)}
            listed, one = view.replace("/view", "/pages"), view.replace("/view", "/page")
            said = await client.get(listed, params={"path": "report.docx"})
            assert said.status_code == 200 and said.json() == {"pages": 2, "more": True, "stamp": "18f4-9121"}
            for number in (1, 2):
                picture = await client.get(one, params={"path": "report.docx", "number": str(number), "stamp": "18f4-9121"})
                assert picture.status_code == 200 and picture.content == PNG + bytes([number])
                assert picture.headers["content-type"] == "image/png" and picture.headers["content-security-policy"] == STILL
                assert picture.headers["x-content-type-options"] == "nosniff" and picture.headers["content-disposition"] == "inline"
                assert picture.headers["cache-control"] == "no-store"
            # The command is komet-core's own: the program, the real file, a folder under /tmp it named itself, nothing else.
            commands = sent(hub, "docpages")
            assert len(commands) == 1 and len(hub.engine.laid) == 1  # the pictures were kept: one layout for the list and both pages
            words = commands[0].split(" ")
            assert words[:3] == ["python3", "/opt/komet/docpages.py", f"{folder}/report.docx"] and len(words) == 4
            assert re.fullmatch(r"/tmp/komet-pages/[0-9a-f]{32}", words[3]) and not words[3].startswith(folder)
            # and that folder is removed in the engine at once, with the work folder beside it
            assert sent(hub, "rm -rf")[-1] == f"rm -rf -- {words[3]} {words[3]}.work"
            assert not [name for name in hub.engine.files if name.startswith("/tmp/komet-pages")]
            # Asked again, the engine is told which pictures are kept and draws nothing; a changed file is drawn anew.
            assert (await client.get(listed, params={"path": "report.docx"})).json()["stamp"] == "18f4-9121"
            assert hub.engine.laid[-1][2:] == ["18f4-9121"] and len(hub.engine.laid) == 2
            hub.engine.layouts[f"{folder}/report.docx"] = laid("18f5-9200", 1)
            assert (await client.get(listed, params={"path": "report.docx"})).json() == {"pages": 1, "more": False, "stamp": "18f5-9200"}
            stale = await client.get(one, params={"path": "report.docx", "number": "1", "stamp": "18f4-9121"})
            assert stale.status_code == 409 and stale.headers["content-type"].startswith("application/json")
            # A name with a quote and spaces reaches the engine as one quoted word.
            assert (await client.get(listed, params={"path": "my trip's plan.pptx"})).json()["pages"] == 1
            assert shlex.split(sent(hub, "docpages")[-1])[2] == f"{folder}/my trip's plan.pptx"

    run(scenario())


def test_pages_are_only_for_the_owner_of_a_real_document_of_the_folder(hub):
    async def scenario():
        async with hub.signed() as client, hub.signed("guest@example.org") as guest:
            conversation, view = await begin(hub, client, {"report.docx": b"PK\x03\x04", "notes.md": b"# x", "chart.png": PNG, "out/a.pdf": b"%PDF-"})
            folder = hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
            hub.engine.layouts = {f"{folder}/report.docx": laid(), f"{folder}/out/a.pdf": laid("b-2", 1), "/etc/secret.docx": laid("c-3", 1)}
            listed, one = view.replace("/view", "/pages"), view.replace("/view", "/page")
            good = {"path": "report.docx", "number": "1", "stamp": "18f4-9121"}
            assert (await client.get(listed, params={"path": "report.docx"})).status_code == 200  # kept from here on
            for address, params in ((listed, {"path": "report.docx"}), (one, good)):
                assert (await guest.get(address, params=params)).status_code == 404  # another account: not even from what is kept
                elsewhere = await client.get(address, params=params, headers={"sec-fetch-site": "cross-site"})
                assert elsewhere.status_code == 403  # another site cannot put a document's pages in its own page
            before = len(hub.engine.laid)
            for path in ("../report.docx", "/etc/secret.docx", "out/../report.docx", "a\\b.docx", "", ".git/x.docx", "x" * 2000 + ".docx"):
                assert (await client.get(listed, params={"path": path})).status_code == 400, path
                assert (await client.get(one, params={"path": path, "number": "1", "stamp": "c-3"})).status_code == 400, path
            for path in ("notes.md", "chart.png", "archive.zip", "old.dot", "report.docm"):  # only a document has pages
                assert (await client.get(listed, params={"path": path})).status_code == 415
                assert (await client.get(one, params={"path": path, "number": "1", "stamp": "c-3"})).status_code == 415
            assert (await client.get(listed, params={"path": "missing.docx"})).status_code == 404
            hub.engine.links = {f"{folder}/link.docx": "/etc/secret.docx"}
            assert (await client.get(listed, params={"path": "link.docx"})).status_code == 404  # a link that leads out of the folder
            assert len(hub.engine.laid) == before  # none of these reached the engine's program
            assert (await client.get(listed, params={"path": "out/a.pdf"})).json() == {"pages": 1, "more": False, "stamp": "b-2"}
            for number in ("0", "3", "-1", "1.0", "one", "", "99", "100", "１"):
                assert (await client.get(one, params={**good, "number": number})).status_code == 404, number
            assert (await client.get(one, params={**good, "stamp": ""})).status_code == 409
            assert (await client.get(one, params={**good, "stamp": "x; rm -rf /"})).status_code == 409
            assert "rm -rf /" not in " ".join(command for command in sent(hub, "docpages"))  # a stamp of the page's never reaches a command
        async with hub.client() as nobody:
            assert (await nobody.get(listed, params={"path": "report.docx"})).status_code == 401
            assert (await nobody.get(one, params=good)).status_code == 401
        assert KEY not in "".join(str(call) for call in hub.engine.calls if "pages" in str(call))

    run(scenario())


def test_what_the_engine_hands_back_is_served_only_when_it_is_a_small_png_and_as_many_as_it_said(hub):
    async def scenario():
        async with hub.signed() as client:
            names = ("html.docx", "huge.docx", "few.docx", "many.docx", "odd.docx", "macro.docx", "slow.docx", "old.docx", "junk.docx", "none.docx")
            conversation, view = await begin(hub, client, {name: b"PK" for name in names})
            folder = hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
            said = json.dumps({"stamp": "a-1", "pages": 2, "more": False})
            hub.engine.layouts = {
                f"{folder}/html.docx": (0, said, [PNG, b"<html><script>alert(1)</script></html>"]),   # not a picture
                f"{folder}/huge.docx": (0, said, [PNG, PNG + b"0" * (3 * 1024 * 1024)]),               # a picture too large
                f"{folder}/few.docx": (0, said, [PNG]),                                                  # fewer than it said
                f"{folder}/many.docx": (0, json.dumps({"stamp": "a-1", "pages": 11, "more": False}), [PNG] * 11),
                f"{folder}/odd.docx": (3, "<script>alert(1)</script> " + KEY, []),
                f"{folder}/macro.docx": (3, "This document carries macros, so KOMET does not lay it out.\n", []),
                f"{folder}/slow.docx": (3, "This document takes too long to lay out.\n", []),
                f"{folder}/old.docx": (2, "python3: can't open file '/opt/komet/docpages.py'", []),
                f"{folder}/junk.docx": (0, "not json at all", [PNG]),
                f"{folder}/none.docx": (-1, "", []),
            }
            listed, one = view.replace("/view", "/pages"), view.replace("/view", "/page")
            for name, sentence in (("html.docx", UNLAID), ("huge.docx", UNLAID), ("few.docx", UNLAID), ("many.docx", UNLAID), ("odd.docx", UNLAID),
                                   ("macro.docx", "This document carries macros, so KOMET does not lay it out."),
                                   ("slow.docx", "This document takes too long to lay out."),
                                   ("old.docx", "This KOMET cannot show a document's pages yet."), ("junk.docx", UNLAID), ("none.docx", UNLAID)):
                answer = await client.get(listed, params={"path": name})
                assert answer.status_code == 415 and answer.json() == {"error": sentence}, name
                assert KEY not in answer.text and "<script>" not in answer.text
                picture = await client.get(one, params={"path": name, "number": "2", "stamp": "a-1"})
                assert picture.status_code == 415 and picture.headers["content-type"].startswith("application/json"), name
            # every one of them was cleared away in the engine all the same
            assert len(sent(hub, "rm -rf -- /tmp/komet-pages/")) == len(sent(hub, "docpages")) == 20
            assert not [name for name in hub.engine.files if name.startswith("/tmp/komet-pages")]
            hub.engine.fail = {("POST", "execute_bash_command"): "timeout"}
            assert (await client.get(listed, params={"path": "few.docx"})).status_code == 502

    run(scenario())


def test_a_projects_own_documents_have_pages_the_same_way_and_only_for_its_account(hub):
    async def scenario():
        async with hub.signed() as client, hub.signed("guest@example.org") as guest:
            project = (await client.post("/hub/api/projects", json={"name": "Trip"}, headers=BROWSER)).json()["id"]
            put = await client.post(f"/hub/api/projects/{project}/files", params={"name": "plan.docx"}, content=b"PK\x03\x04",
                                    headers={**BROWSER, "content-type": "application/octet-stream"})
            assert put.status_code == 201
            real = next(name for name in hub.engine.files if name.endswith("/plan.docx"))
            assert f"/project-{project}/" in real
            hub.engine.layouts = {real: laid("d-4", 1)}
            listed, one = f"/hub/api/projects/{project}/files/pages", f"/hub/api/projects/{project}/files/page"
            assert (await client.get(listed, params={"path": "plan.docx"})).json() == {"pages": 1, "more": False, "stamp": "d-4"}
            picture = await client.get(one, params={"path": "plan.docx", "number": "1", "stamp": "d-4"})
            assert picture.status_code == 200 and picture.content == PNG + b"\x01" and picture.headers["content-type"] == "image/png"
            assert picture.headers["content-security-policy"] == STILL
            assert (await guest.get(listed, params={"path": "plan.docx"})).status_code == 404
            assert (await guest.get(one, params={"path": "plan.docx", "number": "1", "stamp": "d-4"})).status_code == 404
            assert (await client.get(listed, params={"path": "../plan.docx"})).status_code == 400
            assert (await client.get("/hub/api/projects/nope/files/pages", params={"path": "plan.docx"})).status_code == 404
            elsewhere = await client.get(one, params={"path": "plan.docx", "number": "1", "stamp": "d-4"}, headers={"sec-fetch-site": "cross-site"})
            assert elsewhere.status_code == 403

    run(scenario())


def test_the_pages_kept_of_a_document_go_when_the_document_or_its_conversation_is_removed(hub):
    # Removing a file from the page came while this was built: what was kept of a removed document would have been
    # served, to its owner alone, until six other documents had been looked at. Removed is removed.
    async def scenario():
        async with hub.signed() as client:
            conversation, view = await begin(hub, client, {"report.docx": b"PK\x03\x04", "other.docx": b"PK\x03\x04"})
            folder = hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
            hub.engine.layouts = {f"{folder}/report.docx": laid(), f"{folder}/other.docx": laid("b-2", 1)}
            listed, one, files = view.replace("/view", "/pages"), view.replace("/view", "/page"), view.replace("/files/view", "/files")
            good = {"path": "report.docx", "number": "1", "stamp": "18f4-9121"}
            for path in ("report.docx", "other.docx"):
                assert (await client.get(listed, params={"path": path})).status_code == 200
            assert (await client.get(one, params=good)).status_code == 200
            assert (await client.delete(files, params={"path": "report.docx"}, headers=BROWSER)).status_code == 200
            assert (await client.get(one, params=good)).status_code == 404       # not from what was kept
            assert (await client.get(listed, params={"path": "report.docx"})).status_code == 404
            assert (await client.get(one, params={"path": "other.docx", "number": "1", "stamp": "b-2"})).status_code == 200  # the other one stays
            # A conversation KOMET is working in is not deleted unless the request says to stop it
            # (test_hub_find.py), so this one has finished first.
            hub.engine.conversations[conversation]["status"] = "finished"
            assert (await client.delete(f"/hub/api/conversations/{conversation}", headers=BROWSER)).status_code == 200
            assert (await client.get(one, params={"path": "other.docx", "number": "1", "stamp": "b-2"})).status_code == 404

    run(scenario())
    kept = Sheets()
    kept.put("/w/a/one", "x.docx", Laid("s-1", tuple([PNG]), False))
    kept.put("/w/a/one", "y.pdf", Laid("s-2", tuple([PNG]), False))
    kept.put("/w/a/one-more", "x.docx", Laid("s-3", tuple([PNG]), False))
    kept.forget("/w/a/one")
    assert kept.get("/w/a/one", "x.docx") is None and kept.get("/w/a/one", "y.pdf") is None
    assert kept.get("/w/a/one-more", "x.docx")[0] == "s-3"   # a folder whose name only begins the same keeps its own


def test_an_old_format_shows_what_its_drawn_pages_say_and_a_csv_its_own_text(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, view = await begin(hub, client, {"old.doc": b"\xd0\xcf", "bad.xls": b"\xd0\xcf", "wordless.ppt": b"\xd0\xcf",
                                                           "data.csv": "a,b\nTür,007\n".encode()})
            folder = hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
            code, printed, pictures = laid(more=True)
            printed = json.dumps({**json.loads(printed), "count": 88})
            untold = "KOMET cannot tell whether this document carries macros, so it does not lay it out."
            hub.engine.layouts = {f"{folder}/old.doc": (code, printed, pictures), f"{folder}/bad.xls": (3, untold + "\n", []),
                                  f"{folder}/wordless.ppt": laid("w-1", 1), f"{folder}/data.csv": laid("c-1", 1)}
            hub.engine.said = {f"{folder}/old.doc": "Page 1\n\nTür <b>".encode(), f"{folder}/data.csv": b"never fetched"}
            said = await client.get(view.replace("/view", "/pages"), params={"path": "old.doc"})
            assert said.json() == {"pages": 2, "more": True, "stamp": "18f4-9121", "count": 88}
            text = await client.get(view, params={"path": "old.doc"})
            assert text.json() == {"kind": "document", "text": "Page 1\n\nTür <b>", "cut": True}  # cut: the pages end before the document does
            assert hub.engine.laid[-1][2:] == ["18f4-9121"]  # the text came from what was kept, not from a second layout
            refused = await client.get(view, params={"path": "bad.xls"})
            assert refused.status_code == 415 and refused.json() == {"error": untold}
            assert (await client.get(view, params={"path": "wordless.ppt"})).json() == {"kind": "document", "text": "", "cut": False}
            before = len(hub.engine.laid)
            assert (await client.get(view, params={"path": "data.csv"})).json() == {"kind": "document", "text": "a,b\nTür,007\n", "cut": False}
            assert len(hub.engine.laid) == before and not sent(hub, "doctext")  # a csv's text needs no program
            assert not [name for name in hub.engine.files if name.startswith("/tmp/komet-pages")]

    run(scenario())


def pdf_of(stamp="p-1", data=b"%PDF-1.7 all of it", count=88):
    return 0, json.dumps({"stamp": stamp, "pages": count, "bytes": len(data)}) + "\n", data


def test_a_whole_document_is_saved_as_a_pdf_with_the_headers_of_every_download_and_is_kept_nowhere(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, view = await begin(hub, client, {"out/my report's.docx": b"PK\x03\x04", "b.ods": b"PK"})
            folder = hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
            hub.engine.pdfs = {f"{folder}/out/my report's.docx": pdf_of(), f"{folder}/b.ods": pdf_of("b-1", b"%PDF-b")}
            ready, get, path = view.replace("/view", "/pdf/ready"), view.replace("/view", "/pdf"), {"path": "out/my report's.docx"}
            said = await client.get(ready, params=path)
            assert said.json() == {"name": "my report's (docx).pdf", "size": 18, "pages": 88, "stamp": "p-1"}
            words = shlex.split(sent(hub, "--pdf")[0])
            assert words[:4] == ["python3", "/opt/komet/docpages.py", "--pdf", f"{folder}/out/my report's.docx"] and len(words) == 5
            assert re.fullmatch(r"/tmp/komet-pages/[0-9a-f]{32}", words[4])
            assert sent(hub, "rm -rf")[-1] == f"rm -rf -- {words[4]} {words[4]}.work"
            assert not [name for name in hub.engine.files if name.startswith("/tmp/komet-pages")]
            answer = await client.get(get, params={**path, "stamp": "p-1"})
            assert answer.status_code == 200 and answer.content == b"%PDF-1.7 all of it" and len(hub.engine.laid) == 1  # what was made is what is given
            assert answer.headers["content-disposition"] == "attachment; filename*=utf-8''my%20report%27s%20%28docx%29.pdf"
            assert answer.headers["content-type"] == "application/octet-stream" and answer.headers["x-content-type-options"] == "nosniff"
            assert answer.headers["cache-control"] == "no-store" and answer.headers["content-length"] == "18"
            # Given once, it is not kept: asked for again it is made again, and one made for a changed document is refused.
            assert (await client.get(get, params={**path, "stamp": "p-1"})).status_code == 200 and len(hub.engine.laid) == 2
            hub.engine.pdfs[f"{folder}/out/my report's.docx"] = pdf_of("p-2")
            assert (await client.get(get, params={**path, "stamp": "p-1"})).status_code == 409
            assert (await client.get(get, params=path)).status_code == 409
            # A second document's takes the first one's place, and the first is then made again rather than mixed up with it.
            for name in (path["path"], "b.ods"):
                assert (await client.get(ready, params={"path": name})).status_code == 200
            before = len(hub.engine.laid)
            assert (await client.get(get, params={**path, "stamp": "p-2"})).content == b"%PDF-1.7 all of it" and len(hub.engine.laid) == before + 1

    run(scenario())


def test_a_pdf_is_only_for_the_owner_of_a_real_document_and_goes_when_the_document_does(hub):
    async def scenario():
        async with hub.signed() as client, hub.signed("guest@example.org") as guest:
            conversation, view = await begin(hub, client, {"a.docx": b"PK", "b.docx": b"PK", "paper.pdf": b"%PDF-", "notes.md": b"x"})
            folder = hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
            hub.engine.pdfs = {f"{folder}/{name}.docx": pdf_of() for name in "ab"} | {"/etc/secret.docx": pdf_of()}
            hub.engine.links = {f"{folder}/link.docx": "/etc/secret.docx"}
            ready, get = view.replace("/view", "/pdf/ready"), view.replace("/view", "/pdf")
            assert (await client.get(ready, params={"path": "a.docx"})).status_code == 200  # in memory from here on
            for address in (ready, get):
                params = {"path": "a.docx", "stamp": "p-1"}
                assert (await guest.get(address, params=params)).status_code == 404
                assert (await client.get(address, params=params, headers={"sec-fetch-site": "cross-site"})).status_code == 403
                for path, code in (("../a.docx", 400), ("/etc/secret.docx", 400), ("", 400), ("link.docx", 404), ("gone.docx", 404), ("notes.md", 415),
                                   ("paper.pdf", 415), ("a.docm", 415)):
                    assert (await client.get(address, params={"path": path, "stamp": "p-1"})).status_code == code, path
            assert (await client.get(get, params={"path": "a.docx", "stamp": "p-1", "into": "Someone else"})).status_code == 400
            place = (await client.get(view.replace("/view", ""))).json()["folder"]
            assert len(hub.engine.laid) == 1  # none of these had anything made
            assert (await client.get(get, params={"path": "a.docx", "stamp": "p-1", "into": place})).status_code == 200
            for remove in (view.replace("/files/view", "/files?path=b.docx"), view.replace("/files/view", "")):
                hub.engine.files[f"{folder}/b.docx"] = b"PK"
                assert (await client.get(ready, params={"path": "b.docx"})).status_code == 200
                hub.engine.conversations[conversation]["status"] = "finished"  # one KOMET is working in is not deleted unasked (test_hub_find.py)
                assert (await client.delete(remove, headers=BROWSER)).status_code == 200
                assert (await client.get(get, params={"path": "b.docx", "stamp": "p-1"})).status_code == 404
        async with hub.client() as nobody:
            assert (await nobody.get(get, params={"path": "a.docx", "stamp": "p-1"})).status_code == 401
            assert (await nobody.get(ready, params={"path": "a.docx"})).status_code == 401

    run(scenario())


def test_a_projects_document_is_saved_as_a_pdf_the_same_way(hub):
    async def scenario():
        async with hub.signed() as client, hub.signed("guest@example.org") as guest:
            project = (await client.post("/hub/api/projects", json={"name": "Trip"}, headers=BROWSER)).json()["id"]
            base = f"/hub/api/projects/{project}/files"
            await client.post(base, params={"name": "plan.odt"}, content=b"PK", headers={**BROWSER, "content-type": "application/octet-stream"})
            hub.engine.pdfs = {next(name for name in hub.engine.files if name.endswith("/plan.odt")): pdf_of()}
            said = (await client.get(base + "/pdf/ready", params={"path": "plan.odt"})).json()
            place, good = (await client.get(base)).json()["folder"], {"path": "plan.odt", "stamp": said["stamp"]}
            assert said["name"] == "plan (odt).pdf" and (await guest.get(base + "/pdf", params=good)).status_code == 404
            assert (await guest.get(base + "/pdf/ready", params=good)).status_code == 404
            assert (await client.get(base + "/pdf", params={**good, "into": "Trip"})).status_code == 400
            assert (await client.get(base + "/pdf", params={**good, "into": place})).content.startswith(b"%PDF-")

    run(scenario())


def test_a_pdf_that_is_none_is_too_large_or_was_refused_is_said_in_words_and_never_served(hub):
    async def scenario():
        async with hub.signed() as client:
            names = ("html.docx", "short.docx", "macro.doc", "long.docx", "odd.docx", "old.docx")
            conversation, view = await begin(hub, client, {name: b"PK" for name in names})
            folder = hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
            many = "This document has more than 500 pages, so KOMET does not save it as a PDF."
            answers = {"html.docx": (pdf_of(data=b"<html>"), UNLAID), "short.docx": ((0, pdf_of()[1], b"%PDF-1.7"), UNLAID),
                       "macro.doc": ((3, "This document carries macros, so KOMET does not lay it out.\n", b""),
                                     "This document carries macros, so KOMET does not lay it out."),
                       "long.docx": ((3, many + "\n", b""), many), "odd.docx": ((3, KEY, b""), UNLAID),
                       "old.docx": ((2, "usage: docpages.py <file>\n", b""), "This KOMET cannot save PDFs yet.")}
            hub.engine.pdfs = {f"{folder}/{name}": answer for name, (answer, _) in answers.items()}
            for name in names:
                for address in (view.replace("/view", "/pdf/ready"), view.replace("/view", "/pdf")):
                    said = await client.get(address, params={"path": name, "stamp": "p-1"})
                    assert said.status_code == 415 and said.json() == {"error": answers[name][1]}, name
            assert not [name for name in hub.engine.files if name.startswith("/tmp/komet-pages")]

    run(scenario())
    for printed in ("", "[]", '{"stamp": "a", "pages": 501, "bytes": 9}', '{"stamp": "a", "pages": true, "bytes": 9}',
                    '{"stamp": "a", "pages": 2, "bytes": 67108865}',
                    '{"stamp": "", "pages": 2, "bytes": 9}', '{"stamp": "a", "pages": 2}'):
        with pytest.raises(ValueError, match="could not be laid out"):
            saved(0, printed)


def test_a_pdfs_name_says_what_it_was_made_of_so_that_it_never_takes_another_files_place():
    assert pdf_name("out/report.docx") == "report (docx).pdf" and pdf_name("v1.2 plan.ODT") == "v1.2 plan (odt).pdf"


def test_the_page_count_is_passed_on_only_when_it_fits_what_was_drawn():
    base = {"stamp": "a", "pages": 10, "more": True}
    assert pages(0, json.dumps({**base, "count": 88})) == {**base, "count": 88} and pages(0, json.dumps(base)) == base
    for wrong in (9, 10, True, "88", 1.5, 10**7, -1):
        with pytest.raises(ValueError, match="could not be laid out"):
            pages(0, json.dumps({**base, "count": wrong}))


def test_only_one_document_is_laid_out_at_a_time(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, view = await begin(hub, client, {"a.docx": b"PK", "b.docx": b"PK"})
            folder = hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
            hub.engine.layouts = {f"{folder}/a.docx": laid("a-1", 1), f"{folder}/b.docx": laid("b-1", 1)}
            listed = view.replace("/view", "/pages")
            answers = await asyncio.gather(*(client.get(listed, params={"path": name}) for name in ("a.docx", "b.docx", "a.docx", "b.docx", "a.docx")))
            assert [answer.status_code for answer in answers] == [200] * 5
            # Between a document's layout and the removal of its folder no other layout began, and the same document
            # asked for at the same moment was laid out once: the others were told "the same".
            order = [("lay" if "docpages" in command else "clear") for command in sent(hub, "/tmp/komet-pages/")]
            assert order == ["lay", "clear"] * 5 and [len(words) for words in hub.engine.laid].count(2) == 2

    run(scenario())


def test_the_kept_pages_are_bounded_in_number_and_size_and_the_oldest_go_first():
    kept = Sheets(documents=3, size=100)
    for name in ("a", "b", "c"):
        kept.put("/w/1/c", name, Laid("s-" + name, tuple([b"0" * 10, b"1" * 10]), False))
    assert len(kept) == 3 and kept.size() == 60 and kept.get("/w/1/c", "a") == Laid("s-a", (b"0" * 10, b"1" * 10), False)
    kept.put("/w/1/c", "d", Laid("s-d", tuple([b"0" * 10]), True))
    assert len(kept) == 3 and kept.get("/w/1/c", "b") is None and kept.get("/w/1/c", "a")[0] == "s-a"  # "a" was looked at since
    kept.put("/w/1/c", "e", Laid("s-e", tuple([b"0" * 80]), False))
    assert kept.size() <= 100 and kept.get("/w/1/c", "e") is not None and len(kept) == 2
    kept.put("/w/1/c", "f", Laid("s-f", tuple([b"0" * 101]), False))
    assert len(kept) == 0 and kept.size() == 0  # a document larger than all that is kept is not kept at all
    kept.put("/w/1/c", "a", Laid("s-1", tuple([b"x"]), False))
    kept.put("/w/1/c", "a", Laid("s-2", tuple([b"y"]), False))
    assert len(kept) == 1 and kept.get("/w/1/c", "a") == Laid("s-2", (b"y",), False)
    assert kept.get("/w/2/c", "a") is None  # the folder, which holds the account, is part of the key
    kept.drop("/w/1/c", "a")
    kept.drop("/w/1/c", "never there")
    assert len(kept) == 0
    assert Sheets()._documents == 6 and Sheets()._size == 48 * 1024 * 1024


def test_what_the_engines_page_maker_answers_is_read_strictly():
    assert pages(0, '{"stamp": "a-1", "pages": 3, "more": true}\n') == {"stamp": "a-1", "pages": 3, "more": True}
    assert pages(0, 'a warning line\n{"stamp": "a-1", "same": true}\n') == {"stamp": "a-1", "same": True}
    for printed in ("", "[]", '"text"', '{"stamp": "a-1"}', '{"stamp": 5, "pages": 1, "more": false}', '{"stamp": "a-1", "pages": 0, "more": false}',
                    '{"stamp": "a-1", "pages": 11, "more": false}', '{"stamp": "a-1", "pages": true, "more": false}',
                    '{"stamp": "a-1", "pages": "2", "more": false}', '{"stamp": "a-1", "pages": 2, "more": "yes"}',
                    '{"stamp": "", "pages": 2, "more": false}',
                    '{"stamp": "' + "a" * 65 + '", "pages": 2, "more": false}'):
        with pytest.raises(ValueError, match="could not be laid out"):
            pages(0, printed)
    with pytest.raises(ValueError, match="Try again in a moment"):
        pages(3, "KOMET is laying out another document. Try again in a moment.\n")
    with pytest.raises(ValueError, match="could not be laid out"):
        pages(3, "Anything else the program might print")
    for code in (2, 4, 126, 127):
        with pytest.raises(ValueError, match="cannot show a document's pages yet"):
            pages(code, "")
    for code in (-1, 1, 137, 142):
        with pytest.raises(ValueError, match="could not be laid out"):
            pages(code, "")


def test_the_page_shows_a_documents_pages_as_pictures_one_under_another_with_its_text_below(hub):
    async def scenario():
        async with hub.client() as client:
            script, style = (await client.get("/hub/hub.js")).text, (await client.get("/hub/hub.css")).text
        assert 'fileAddress(id,file.path,"pages")' in script
        assert 'fileAddress(id,file.path,"page")+"&number="+number+"&stamp="+encodeURIComponent(data.stamp)' in script
        assert 'picture.alt="Page "+number+" of "+fileName(file.path)' in script and 'fileAddress(id,file.path,"view")' in script
        assert "box.appendChild(pages);box.appendChild(lines)" in script  # the pages first, the text under them
        assert "as LibreOffice lays" in script and 'unlaid+(read?" Its text is below.":"")' in script  # said only when the text did come
        assert "#preview-body .sheet-list{display:flex;flex-direction:column" in style and "#preview-body .sheet-list img{width:100%" in style

    run(scenario())
