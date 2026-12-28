"""Where KOMET says a file is: never a path inside the engine, in the page or in the `komet` command.

A path under /workspace does not exist on the person's computer: who goes there finds nothing.
The page and the `komet` command read the same two routes (.../events and .../writing), so they are checked there.
"""
import contextlib
import re

import pytest
from test_hub_chat_look import SCRIPT, STYLE, function, rule
from test_hub_gateway import BROWSER, Hub, run
from test_hub_live import Feed, delta, settle

from komet.hub import accounts as accounts_module
from komet.hub.agent import persona
from komet.hub.live import Writing
from komet.hub.paths import ELSEWHERE, FILES, said, shown

MINE = "/workspace/hub/acc0unt/11111111-1111-4111-8111-111111111111"
SHOT = "/workspace/conversations/" + "ab" * 16 + "/observations/browser_screenshot_1a2b3c4d.png"


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


@pytest.mark.parametrize(("words", "given"), [
    (f"I saved it at {MINE}/report.docx.", "I saved it at report.docx."),
    (f"Saved: `{MINE}/notes/drafts/plan.md`", "Saved: `notes/drafts/plan.md`"),
    (f"**{MINE}/a file with spaces & (odd) name.txt**", "**a file with spaces & (odd) name.txt**"),
    (f"[report.docx](sandbox:{MINE}/report.docx) and file://{MINE}/b.pdf", "[report.docx](report.docx) and b.pdf"),
    (f"The PDF is in {MINE} too.", f"The PDF is in {FILES} too."),
    (f"Everything is in {MINE}/.", f"Everything is in {FILES}."),
    (f"Location: {MINE}", f"Location: {FILES}"),
    (f"{MINE}/a.txt, {MINE}/b.txt; {MINE}/c.txt", "a.txt, b.txt; c.txt"),
    ("It is under Files: report.docx (12 KB).", "It is under Files: report.docx (12 KB)."),
])
def test_a_file_of_the_conversation_is_named_as_files_lists_it(words, given):
    assert said(words, MINE) == given


@pytest.mark.parametrize("path", [
    SHOT,  # the engine's own records
    "/workspace/hub/acc0unt/22222222-2222-4222-8222-222222222222/draft.docx",  # another conversation of the same account
    "/workspace/hub/0ther/11111111-1111-4111-8111-111111111111/draft.docx",  # another account
    MINE + "-other/draft.docx", MINE + "x",  # a folder whose name only begins like this one's
    MINE + "/../22222222-2222-4222-8222-222222222222/draft.docx", MINE + "/..",  # a way out of the folder
    "/workspace/hub", "/workspace", "/workspace/", "file:///workspace/hub/x", "sandbox:/workspace/x.png",
])
def test_any_other_engine_path_is_not_given_as_a_place(path):
    for words in (f"It is at {path}.", f"`{path}`", f"({path})", f"See {path}, then go on", path):
        given = said(words, MINE)
        assert "/workspace" not in given and ELSEWHERE in given, given
        assert ".." not in given and "draft.docx" not in given and "browser_screenshot" not in given
    if ".." not in path:  # after a way out, the sentence's own full stop cannot be told from the path's dots and goes with them
        assert said(f"It is at {path}.", MINE) == f"It is at {ELSEWHERE}."
    assert said(path, "") == ELSEWHERE  # a hub that knows no folder still gives no engine path


@pytest.mark.parametrize("words", [
    "my/workspace/notes.txt", "~/workspace/x", "/workspaces/x", "/workspace-old/x", "/workspace.bak", "the workspace is tidy",
    "/home/someone/report.docx", "C:\\workspace\\x", "https://example.org/workspace/page", "a/b/c.txt",
])
def test_words_that_are_not_an_engine_path_are_left_alone(words):
    assert said(words, MINE) == words and said(words, MINE, unfinished=True) == words


def test_a_path_still_being_written_is_held_back_until_it_is_whole():
    # The page asks for the words several times a second: half a path must not show as a place and then turn into a name.
    whole = f"The file is {MINE}/report.docx and it has two pages."
    for end in range(len(whole) + 1):
        given = said(whole[:end], MINE, unfinished=True)
        assert "/w" not in given and ELSEWHERE not in given and FILES not in given, (end, given)
        assert whole.replace(MINE + "/", "").startswith(given)
    assert said(whole, MINE, unfinished=True) == "The file is report.docx and it has two pages."
    assert said(f"It is in {MINE}", MINE, unfinished=True) == "It is in "  # more may follow
    assert said(f"It is in {MINE}", MINE) == f"It is in {FILES}"  # the finished answer: nothing follows


def test_a_step_is_shown_as_the_terminal_shows_it():
    assert shown(f"cd {MINE} && cat {MINE}/a.py", MINE, command=True) == "cat a.py"
    assert shown(f"cd {MINE} && ls", MINE) == "cd . && ls"  # only a command starts with going to the folder
    assert shown(f"{MINE}\n{MINE}/out", MINE) == ".\nout"
    assert shown("ls /workspace/hub", MINE) == "ls /workspace/hub"  # what the agent typed is shown as typed
    assert shown(f"cat {MINE}/a.py", "") == f"cat {MINE}/a.py"


def answers(folder):
    other = folder.rsplit("/", 1)[0] + "/22222222-2222-4222-8222-222222222222"
    return (f"Done. The document is at {folder}/report.docx and the PDF is in {folder} too. An older draft is in "
            f"{other}/draft.docx, and the picture of the page is {SHOT}."), other


def test_an_answer_reaches_the_page_and_the_komet_command_without_an_engine_path(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with hub.signed() as client:
            conversation = (await client.post("/hub/api/conversations", json={"text": "Make a report."}, headers=BROWSER)).json()["id"]
            held = hub.engine.conversations[conversation]
            folder = held["start"]["workspace"]["working_dir"]
            answer, other = answers(folder)
            event = hub.engine._event
            held["events"] += [
                event("ActionEvent", "agent", thought=[{"type": "text", "text": f"I will write {folder}/report.docx, in {folder}."}],
                      tool_name="terminal", action={"command": f"cd {folder} && python make.py && ls {folder} {other}"}),
                event("ObservationEvent", "environment", tool_name="terminal",
                      observation={"content": [{"type": "text", "text": f"{folder}/report.docx"}], "is_error": False, "exit_code": 0}),
                event("ActionEvent", "agent", thought=[], tool_name="finish", action={"message": answer}),
                event("MessageEvent", "agent", llm_message={"role": "assistant", "content": [{"type": "text", "text": f"Also at {SHOT}"}]}),
            ]
            held["status"] = "finished"
            got = await client.get(f"/hub/api/conversations/{conversation}/events")
            items = {(item["n"], item["kind"]): item["text"] for item in got.json()["items"]}
            assert items[(1, "thought")] == f"I will write report.docx, in {FILES}."
            assert items[(4, "assistant")] == (f"Done. The document is at report.docx and the PDF is in {FILES} too. An older draft is in "
                                               f"{ELSEWHERE}, and the picture of the page is {ELSEWHERE}.")
            assert items[(5, "assistant")] == f"Also at {ELSEWHERE}"
            # The steps are the terminal's own view: the folder is "." there, and what the agent typed is shown as typed.
            assert items[(2, "command")] == f"python make.py && ls . {other}" and items[(3, "output")] == "report.docx"
            said_to_the_person = " ".join(text for (_, kind), text in items.items() if kind in ("assistant", "thought"))
            assert "/workspace" not in said_to_the_person and folder not in got.text
        async with hub.signed("guest@example.org") as guest:
            assert (await guest.get(f"/hub/api/conversations/{conversation}/events")).status_code == 404  # another account's conversation
        with contextlib.suppress(Exception):
            hub.accounts.close()
            hub.conversations.close()

    run(scenario())


def test_the_words_so_far_have_no_engine_path_either(tmp_path):
    async def scenario():
        feed = Feed()
        hub = Hub(tmp_path, writing=Writing(feed))
        async with hub.signed() as client:
            conversation = (await client.post("/hub/api/conversations", json={"text": "Make a report."}, headers=BROWSER)).json()["id"]
            await settle()
            folder = hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
            path = f"/hub/api/conversations/{conversation}/writing"
            feed.put(conversation, delta(f"It is in {folder} and the picture is {SHOT} and the document is {folder}/rep",
                                         thinking=f"I put it in {folder}/out, not in /workspace"))
            await settle()
            assert (await client.get(path)).json() == {"writing": {
                "text": f"It is in {FILES} and the picture is {ELSEWHERE} and the document is ", "thinking": "I put it in out, not in "}}
            feed.put(conversation, delta("ort.docx. Open it there."), delta(thinking="/hub at all."))
            await settle()
            assert (await client.get(path)).json() == {"writing": {
                "text": f"It is in {FILES} and the picture is {ELSEWHERE} and the document is report.docx. Open it there.",
                "thinking": f"I put it in out, not in {ELSEWHERE} at all."}}
        with contextlib.suppress(Exception):
            hub.accounts.close()
            hub.conversations.close()

    run(scenario())


def test_komet_is_told_to_name_the_file_and_say_it_is_under_files():
    for text in (persona(), persona(True, True)):
        for phrase in ("belongs in the current folder", "give the file's name and say it is under Files",
                       "Never give a path that begins with /workspace as the place of anything",
                       "Name no folder on their computer either: you do not know it"):
            assert phrase in " ".join(text.split()), phrase


def test_an_answer_that_names_a_file_has_its_open_under_it():
    # With the Work panel shut, Files was three presses away. What a browser does with this is not seen by a unit test.
    offer, names = function("offer"), function("names")
    assert offer and names and "place.paths=(data.files||[]).map(file=>file.path);\n    offer();" in SCRIPT  # offered when the list of files is known
    assert "place.id!==current" in offer  # only files of the open conversation, and only ones that are there now
    assert "place.paths.map(path=>[names(words,path),path])" in offer
    # the same press as in the Files panel, with the same address: nothing here opens what the panel cannot
    assert "act(started(path)?" in offer and "openAddress(current,path,true)" in offer and "fetch(" not in offer and "window/" not in offer
    assert "found.slice(0,3)" in offer and 'tab("files")' in offer  # three at most, then the way to the list
    assert "answers.set(box,value)" in function("render") and "toldAt=under||null" in function("pressed")
    assert "toldAt&&toldAt.isConnected?[toldAt]:[]" in function("told")  # what became of the file is said under the answer too
    assert '!edge.test(before)&&before!=="/"&&!edge.test(after)' in names  # not inside a longer name
    assert "dot<=0)return -1" in names  # a file called "notes" is also a word
    for selector in (".msg .made", ".msg .made .act", ".msg .saved", ".saved .does"):
        assert rule(selector), selector
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgb\(|hsl\(", rule(selector)), selector  # the look's colours come from the theme
    # KOMET's own small buttons under an answer (Copy) are dim; the Open again and Show in folder of a saved file must not be
    assert ".msg .acts button" in STYLE and 'row.className="does"' in SCRIPT
