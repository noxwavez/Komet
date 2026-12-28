"""Export as Markdown (komet/hub/export.py): what was said, as a file to keep."""
import pytest
from test_hub_forks import API, read, talk
from test_hub_gateway import KEY, Hub, run
from test_komet_cli import cli

from komet.hub.export import as_markdown, file_name


@pytest.fixture
def hub(tmp_path):
    made = Hub(tmp_path)
    yield made
    made.accounts.close()
    made.conversations.close()


def test_a_conversation_is_given_as_a_file_in_the_shape_the_terminal_writes(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await talk(hub, client, "Make a file")
            answer = await client.get(f"{API}/{one}/export")
            assert answer.status_code == 200 and answer.headers["content-type"] == "text/markdown; charset=utf-8"
            assert answer.headers["content-disposition"] == "attachment; filename*=utf-8''Make%20a%20file.md"
            assert answer.text == cli.as_markdown(await read(client, one))
            assert "## You\n\nMake a file\n" in answer.text and "- command: `ls /work`" in answer.text
            assert KEY not in answer.text and "a.py\nb.py" not in answer.text  # neither the engine's words nor what a step printed
            client.cookies.clear()
            assert (await client.get(f"{API}/{one}/export")).status_code == 401
    run(scenario())


def test_nobody_exports_a_conversation_that_is_not_theirs(hub):
    async def scenario():
        async with hub.signed() as client:
            assert (await client.get(f"{API}/00000000-0000-4000-8000-000000000000/export")).status_code == 404
    run(scenario())


@pytest.mark.parametrize(("title", "name"), [("Plan: a/b?", "Plan a b.md"), ("../../etc", "etc.md"), ("  ", "KOMET conversation.md"),
                                             ("x" * 200, "x" * 80 + ".md"), ("two\nlines\u202e", "two lines.md")])
def test_the_file_is_named_after_the_conversation_as_every_file_system_takes_it(title, name):
    assert file_name(title) == name


def test_what_drives_a_terminal_is_left_out_and_a_specialist_is_named():
    text = as_markdown("A\x1b[2J", [{"kind": "assistant", "text": "Hi\x07", "who": "coder"}, {"kind": "command", "text": "echo `date`\nls"},
                                    {"kind": "output", "text": "printed"}])
    assert text == "# A[2J\n\n## KOMET's coder\n\nHi\n\n- command: `echo 'date' ls`\n"


def test_the_terminal_exports_a_long_conversation_whole():
    items = [{"kind": "user", "text": str(n)} for n in range(1200)]

    class Paged:
        def call(self, method, path):
            after = int(path.rsplit("=", 1)[1])
            return {"title": "Long", "items": items[after:after + 500], "next": min(len(items), after + 500)}
    assert cli.whole(Paged(), "c1") == {"title": "Long", "items": items, "next": 1200}
