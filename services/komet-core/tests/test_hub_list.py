"""The side list of conversations: which one KOMET is working in, which has something new, the days, and the page's own script run for real."""
import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest
from test_hub_find import begin
from test_hub_gateway import BROWSER, KEY, Hub

import komet.hub
from komet.hub.store import TURNS, ConversationStore

STATIC = Path(komet.hub.__file__).resolve().parent / "static"
STAND_IN = Path(__file__).resolve().parent / "page" / "stand_in.js"
STYLE = (STATIC / "hub.css").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    from komet.hub import accounts as accounts_module
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


@pytest.fixture
def hub(tmp_path):
    made = Hub(tmp_path, keep=True)
    yield made
    made.accounts.close()
    made.conversations.close()


def run(coroutine):
    return asyncio.run(coroutine)


async def turns(client):
    answer = await client.get("/hub/api/turns")
    assert answer.status_code == 200, answer.text
    assert KEY not in answer.text
    return answer.json()


def asked(hub):
    return [call for call in hub.engine.calls if call[:2] == ("GET", "/api/conversations")]


# --- the hub's notes

def test_a_turn_is_working_then_new_until_the_conversation_is_looked_at(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await begin(hub, client)
            assert await turns(client) == {"working": [one], "new": []}
            hub.engine.conversations[one]["status"] = "finished"
            assert await turns(client) == {"working": [], "new": [one]}
            assert await turns(client) == {"working": [], "new": [one]}
            await client.get(f"/hub/api/conversations/{one}/events")
            assert await turns(client) == {"working": [], "new": []}
            sent = await client.post(f"/hub/api/conversations/{one}/messages", json={"text": "More."}, headers=BROWSER)
            assert sent.status_code == 202 and (await turns(client))["working"] == [one]
    run(scenario())


def test_looking_while_komet_works_does_not_end_the_note(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await begin(hub, client)
            await client.get(f"/hub/api/conversations/{one}/events")
            assert await turns(client) == {"working": [one], "new": []}
            hub.engine.conversations[one]["status"] = "waiting_for_confirmation"
            assert await turns(client) == {"working": [one], "new": []}
    run(scenario())


def test_the_engine_is_asked_once_for_all_and_not_at_all_when_nothing_is_under_way(hub):
    async def scenario():
        async with hub.signed() as client:
            await begin(hub, client, send=False)  # made, nothing asked of KOMET yet
            assert await turns(client) == {"working": [], "new": []} and asked(hub) == []
            made = [await begin(hub, client, f"Work {n}") for n in range(5)]
            before = len(hub.engine.calls)
            assert set((await turns(client))["working"]) == set(made)
            assert len(asked(hub)) == 1 and len(hub.engine.calls) == before + 1
            for one in made:
                hub.engine.conversations[one]["status"] = "finished"
            await turns(client)
            before = len(hub.engine.calls)
            assert set((await turns(client))["new"]) == set(made) and len(hub.engine.calls) == before
    run(scenario())


def test_another_accounts_turns_are_never_told(hub):
    async def scenario():
        async with hub.signed() as owner, hub.signed("guest@example.org") as member:
            mine, theirs = await begin(hub, owner), await begin(hub, member)
            assert await turns(owner) == {"working": [mine], "new": []}
            assert await turns(member) == {"working": [theirs], "new": []}
            hub.engine.conversations[theirs]["status"] = "finished"
            await turns(member)
            await owner.get(f"/hub/api/conversations/{theirs}/events")  # refused, so it is no look at it
            assert await turns(member) == {"working": [], "new": [theirs]}
            assert await turns(owner) == {"working": [mine], "new": []}
        async with hub.client() as nobody:
            assert (await nobody.get("/hub/api/turns")).status_code == 401
    run(scenario())


@pytest.mark.parametrize("failure", ["down", "timeout", 500])
def test_when_the_engine_does_not_answer_the_notes_stand(hub, failure):
    async def scenario():
        async with hub.signed() as client:
            one = await begin(hub, client)
            hub.engine.conversations[one]["status"] = "finished"
            hub.engine.fail[("GET", "conversations")] = failure
            assert await turns(client) == {"working": [one], "new": []}
            hub.engine.fail.clear()
            assert await turns(client) == {"working": [], "new": [one]}
    run(scenario())


def test_a_conversation_the_engine_has_lost_is_neither_working_nor_new(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await begin(hub, client)
            del hub.engine.conversations[one]
            assert await turns(client) == {"working": [], "new": []}
    run(scenario())


def test_a_turn_begun_while_the_engine_was_asked_keeps_its_note(tmp_path):
    times = iter(range(1, 100))
    store = ConversationStore(tmp_path / "c.sqlite", clock=lambda: float(next(times)))
    one = store.create("account", "One")
    store.turn_begins(one)
    turned = store.turn(one)[1]
    store.turn_begins(one)  # another message, before the answer about the first turn is written down
    store.turn_ends(one, turned, seen=False)
    store.turn_ends(one, turned, seen=True)
    assert store.turn(one)[0] == "working"
    store.turn_ends(one, store.turn(one)[1], seen=True)
    store.turn_ends(one, store.turn(one)[1], seen=False)  # looked at in the meantime: not new again
    assert store.turn(one)[0] is None
    store.close()


def test_the_notes_are_kept_over_a_restart_and_an_old_store_gains_them(tmp_path):
    path = tmp_path / "c.sqlite"
    with sqlite3.connect(path) as old:
        old.execute("CREATE TABLE conversations (id TEXT PRIMARY KEY, account TEXT NOT NULL, title TEXT NOT NULL, "
                    "created REAL NOT NULL, state TEXT NOT NULL)")
        old.execute("INSERT INTO conversations VALUES ('a', 'account', 'One', 1.0, 'ready')")
    old.close()
    store = ConversationStore(path)
    assert store.turns("account") == {}
    store.turn_begins("a")
    store.close()
    store = ConversationStore(path)
    assert store.turns("account")["a"][0] == "working"
    store.close()


def test_no_more_is_asked_than_the_engine_takes_at_once(tmp_path):
    store = ConversationStore(tmp_path / "c.sqlite")
    for _ in range(TURNS + 5):
        store.turn_begins(store.create("account", "One"))
    assert len(store.turns("account")) == TURNS == 99
    store.close()


# --- the page's own script, in node with the stand-in document of tests/page

node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not on this computer")
BEGIN = """const {world,page,queries,settle,tick,$,begin,key,rows}=kit;
const row=(id,created,more)=>Object.assign({id,title:"About "+id,created,pinned:false,project:null,state:"ready"},more);
let listed=[],notes={working:[],new:[]};
const answers={"api/me":{name:"owner",role:"admin",listen:false},"api/projects":{projects:[]},
  "api/conversations":()=>({conversations:listed}),"api/turns":()=>notes,"api/search":{conversations:[],projects:[]}};
"""


def page(scenario, script=STATIC / "hub.js", zone="UTC"):
    done = subprocess.run(["node", str(STAND_IN), str(script), BEGIN + scenario],
                          capture_output=True, text=True, timeout=60, env={**os.environ, "TZ": zone})
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


PALETTE = """
await begin(answers);
key("k",{ctrlKey:true});await settle();
const first=$("find-list").children.length;
key("k",{ctrlKey:true});          /* closes it; the browser's word about that is still on its way */
key("k",{ctrlKey:true});await settle();
return {first,open:$("find").open,then:$("find-list").children.length};
"""


@node
def test_the_palette_opened_again_right_after_closing_still_has_its_rows():
    found = page(PALETTE)
    assert found["open"] and found["first"] > 0 and found["then"] == found["first"]


@node
def test_that_check_does_find_the_fault_it_is_for(tmp_path):
    script = (STATIC / "hub.js").read_text(encoding="utf-8")
    right = '$("find").addEventListener("close",()=>{if(!$("find").open)findClear()});'
    assert script.count(right) == 1
    (tmp_path / "hub.js").write_text(script.replace(right, '$("find").addEventListener("close",findClear);'), encoding="utf-8")
    shutil.copy(STATIC / "index.html", tmp_path)
    found = page(PALETTE, tmp_path / "hub.js")
    assert found["open"] and found["first"] > 0 and found["then"] == 0


@node
@pytest.mark.parametrize("zone", ["UTC", "America/Chicago", "Asia/Kolkata", "Pacific/Auckland"])
def test_the_days_are_those_of_the_persons_own_clock(zone):
    found = page("""
    const now=new Date(),at=(days,hour,minute,second)=>new Date(now.getFullYear(),now.getMonth(),now.getDate()+days,hour,minute,second).getTime()/1000;
    listed=[row("a",at(0,0,0,0)),row("b",at(-1,23,59,59)),row("c",at(-1,0,0,0)),row("d",at(-2,23,59,59)),row("e",at(-400,12,0,0),{pinned:true})];
    await begin(answers);return rows();""", zone=zone)
    assert found == ["# Pinned", "About e", "# Today", "About a", "# Yesterday", "About b", "About c", "# Earlier", "About d"]


@node
def test_the_day_after_the_clocks_change_is_still_yesterday():
    # Chicago, 2 November 2026, half past midnight: the day before had 25 hours, and it began more than 24 hours ago
    found = page("""
    const Real=Date,now=new Real(2026,10,2,0,30).getTime();
    world.Date=class extends Real{constructor(...all){if(all.length)super(...all);else super(now)} static now(){return now}};
    listed=[row("a",new Real(2026,10,1,0,10).getTime()/1000),row("b",new Real(2026,9,31,23,50).getTime()/1000)];
    await begin(answers);return rows();""", zone="America/Chicago")
    assert found == ["# Yesterday", "About a", "# Earlier", "About b"]


@node
def test_an_empty_list_has_no_headings():
    assert page("await begin(answers);return rows();") == []


@node
def test_the_marks_are_said_in_words_and_the_open_conversation_has_none():
    found = page("""
    listed=[row("a",3),row("b",2),row("c",1)];notes={working:["a"],new:["b","c"]};
    answers["api/conversations/c/events"]={items:[],next:0,status:"idle",working:false};
    await begin(answers);
    const has=(b,name)=>b.parentElement.classList.contains(name);
    const told=()=>$("list").querySelectorAll("button[data-id]").map(b=>[has(b,"at-work"),has(b,"news"),b.getAttribute("aria-label")]);
    const before=told();$("list").querySelectorAll("button[data-id]")[2].click();const at=told()[2];await settle();
    const waits=world.timers.filter(Boolean).map(t=>t.wait);
    return {before,at,waits,title:$("title").textContent};""")
    assert found["before"] == [[True, False, "About a, KOMET is working in it"],
                               [False, True, "About b, something new in it"],
                               [False, True, "About c, something new in it"]]
    assert found["at"] == [False, False, None] and found["title"] == "About c"
    assert 3000 in found["waits"]  # often while there is work


@node
def test_with_nothing_under_way_the_page_asks_seldom():
    waits = page("listed=[row('a',1)];await begin(answers);return world.timers.filter(Boolean).map(t=>t.wait)")
    assert 3000 not in waits and 15000 in waits


@node
def test_the_side_list_comes_back_when_the_window_is_wide_again_unless_the_person_hid_it():
    found = page("""
    await begin(answers);
    const small=queries["(max-width:760px)"],wide=async is=>{small.matches=!is;small.fire("change");return !$("app").classList.contains("narrow")};
    const out=[await wide(false),await wide(true)];
    $("side-close").click();out.push(await wide(false),await wide(true));
    $("side-open").click();out.push(await wide(false));$("side-open").click();$("side-close").click();
      /* put away on the narrow page: that is not a word about the wide one */
    out.push(await wide(true));return out;""")
    assert found == [False, True, False, False, False, True]


@node
def test_the_menu_opens_by_right_click_and_from_the_head_and_not_over_the_name_field():
    found = page("""
    listed=[row("a",1,{pinned:true})];answers["api/conversations/a/events"]={items:[],next:0,status:"idle",working:false};await begin(answers);
    const button=$("list").querySelector("button[data-id]"),out={};
    out.home=$("head-more").hidden;
    const pressed=button.fire("contextmenu",{clientX:300,clientY:200});
    out.row=[pressed.defaultPrevented,!$("row-menu").hidden,$("row-menu").style.left,$("row-pin").textContent];
    $("row-rename").click();out.own=button.parentElement.children[2].fire("contextmenu",{clientX:300,clientY:200}).defaultPrevented;
    key("Escape");button.click();await settle();
    $("head-more").click();out.head=[$("head-more").hidden,!$("row-menu").hidden,$("head-more").getAttribute("aria-expanded"),$("row-pin").textContent];
    $("head-more").click();out.shut=$("row-menu").hidden;$("new").click();out.after=$("head-more").hidden;
    return out;""")
    assert found == {"home": True, "row": [True, True, "300px", "Unpin"], "own": False,
                     "head": [False, True, "true", "Unpin"], "shut": True, "after": True}


def test_the_marks_keep_still_for_whoever_asked_for_less_movement():
    assert "html.motion-off .talks li.at-work::after,html.motion-calm .talks li.at-work::after{animation:none}" in STYLE
    assert "@media (prefers-reduced-motion:reduce){.talks li.at-work::after{animation:none}}" in STYLE
# --- projects and conversations apart, and the terminal's cards

@node
def test_a_projects_conversations_stand_in_the_project_and_the_list_holds_the_others():
    found = page("""
    listed=[row("a",3),row("b",2,{project:"p1"}),row("c",1)];
    answers["api/projects"]={projects:[{id:"p1",name:"Coast",about:""}]};notes={working:["b"],new:[]};
    for(const id of ["a","b"])answers["api/conversations/"+id+"/events"]={items:[],next:0,status:"idle",working:false};
    answers["api/settings"]={settings:{}};
    await begin(answers);
    const names=id=>$(id).querySelectorAll("button[data-id]").map(b=>b.textContent),folder=()=>$("project").querySelector("button[data-id]");
    const out={list:names("list"),folders:names("project"),
      busy:folder().parentElement.classList.contains("at-work"),said:folder().getAttribute("aria-label")};
    folder().click();await settle();
    out.inside=names("ph-list");out.still=names("list");out.on=folder().getAttribute("aria-current");
    $("ph-list").querySelector("button[data-id]").click();await settle();
    out.crumb=[$("crumb").hidden,$("crumb").textContent];out.title=$("title").textContent;
    $("list").querySelector("button[data-id]").click();await settle();     /* a conversation of no project leaves it */
    out.left=[folder().getAttribute("aria-current"),$("crumb").hidden,$("title").textContent];
    folder().click();await settle();$("new").click();await settle();out.new=[folder().getAttribute("aria-current"),$("in-project").hidden];
    return out;""")
    assert found["list"] == found["still"] == ["About a", "About c"] and found["folders"] == ["Coast"] and found["inside"] == ["About b"]
    assert found["busy"] is True and found["said"] == "Coast, KOMET is working in it" and found["on"] == "true"
    assert found["crumb"] == [False, "Coast"] and found["title"] == "About b"
    assert found["left"] == ["false", True, "About a"] and found["new"] == ["false", True]


@node
def test_the_terminal_shows_each_step_as_a_card_of_its_own_with_its_thinking_its_code_and_what_came_back():
    found = page("""
    listed=[row("a",1)];const at=n=>"2026-12-27T10:00:0"+n+".000000";
    const long=Array.from({length:40},(_,n)=>"line "+(n+1)).join("\\n");
    answers["api/conversations/a/events"]={next:9,status:"idle",working:false,items:[
      {kind:"user",text:"Make it.",at:at(0)},
      {kind:"command",text:"cat > a.py <<'EOF'\\nprint(1)  # one\\n<b>no</b>\\nEOF",title:"Write the script",why:"I need a script.",at:at(1)},
      {kind:"output",text:long,failed:false,exit:0,at:at(3)},
      {kind:"file",text:"edit notes.md",was:"one\\ntwo",now:"one\\nthree",at:at(4)},
      {kind:"result",text:"No such file",failed:true,at:at(5)},
      {kind:"command",text:"ls",who:"researcher",why:"I need a script.",at:at(6)}]};
    await begin(answers);$("list").querySelector("button[data-id]").click();await settle();
    const all=$("terminal").children,cards=all.filter(c=>c.is(".t-act")),of=(c,what)=>{const hit=c.querySelector(what);return hit&&hit.textContent};
    const more=cards[0].querySelectorAll(".t-more"),shut=cards[0].children[2].querySelector("pre").textContent;
    more[more.length-1].click();const open=cards[0].children[2].querySelector("pre").textContent;
    return {kinds:all.map(c=>c.className),turn:all[0].textContent,think:all[1].textContent,names:cards.map(c=>of(c,"b")),
      states:cards.map(c=>of(c,".t-state")),
      lines:cards[0].querySelectorAll(".ln").map(l=>l.textContent),shut,open,
      change:cards[1].querySelectorAll(".ln").map(l=>[l.className,l.textContent]),who:of(cards[2],"em"),
      tags:$("terminal").querySelectorAll("b").length};""")
    assert found["kinds"][:2] == ["t-turn", "t-think"] and found["turn"] == "You askedMake it." and "I need a script." in found["think"]
    assert len(found["kinds"]) == 5, "the same thinking is not said twice"
    assert found["names"] == ["Write the script", "Changes notes.md", "Runs a command"]
    assert found["states"] == ["done · 2.0 s", "failed · 1.0 s", "stopped"]
    assert found["lines"] == ["cat > a.py <<'EOF'", "print(1)  # one", "<b>no</b>", "EOF"]  # as text: the page made no element of it
    assert found["tags"] == 4  # the names of the three cards and what was asked
    assert found["shut"].startswith("…\n") and found["shut"].endswith("line 40") and "line 20\n" not in found["shut"]
    assert found["open"].startswith("line 1\n") and found["open"].endswith("line 40")
    assert found["change"] == [["ln", "one"], ["ln gone", "two"], ["ln came", "three"]] and found["who"] == "Researcher"
