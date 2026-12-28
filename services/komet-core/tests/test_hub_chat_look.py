"""The conversation reads like a chat: the person's messages are bubbles on the right, KOMET's turn is on the left
under a line with its mark and name, and thoughts are visibly secondary.

What a person typed must be told at a glance from what the model answered. These tests read the page's three
files, so the heading coming back, the name line going missing or the mark reaching outside the hub fails here.
What the page looks like in a browser is not something a unit test sees.
"""
import re
from pathlib import Path

import komet.hub

STATIC = Path(komet.hub.__file__).resolve().parent / "static"
STYLE = (STATIC / "hub.css").read_text(encoding="utf-8")
SCRIPT = (STATIC / "hub.js").read_text(encoding="utf-8")
PAGE = (STATIC / "index.html").read_text(encoding="utf-8")


def rule(selector: str, style: str = STYLE) -> str:
    """What the stylesheet says for exactly this selector outside any width-specific block, or nothing."""
    plain = re.sub(r"@media[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", re.sub(r"/\*.*?\*/", "", style, flags=re.S))
    return ";".join(body for found, body in re.findall(r"(?:^|\})\s*([^{}]+)\{([^{}]*)", plain) if found.strip() == selector)


def function(name: str, script: str = SCRIPT) -> str:
    """The text of one top-level function of the page's script, up to the next top-level statement."""
    found = re.search(r"^function " + re.escape(name) + r"\(.*?(?=^\}$)", script, re.S | re.M)
    return found.group(0) if found else ""


def test_the_helpers_read_one_rule_and_one_function_and_nothing_else():
    made = "/* why */\n.a{color:red}\n@media (max-width:9px){\n .a{left:0}\n}\n.b .a{top:0}\n.a{gap:1px}"
    assert rule(".a", made) == "color:red;gap:1px" and rule(".c", made) == ""
    code = "function one(){\n  first();\n}\nfunction two(a){\n  second();\n}\n"
    assert "first()" in function("one", code) and "second()" not in function("one", code) and function("three", code) == ""


def test_the_persons_message_is_a_compact_bubble_on_the_right():
    said = rule(".msg.user")
    assert "align-self:flex-end" in said and "background:var(--raise)" in said and "border-radius:" in said
    assert re.search(r"max-width:min\(\d+%,\d+rem\)", said), "a long message must not run the width of the column"
    assert "white-space:pre-wrap" in said  # the line breaks a person typed are kept
    assert "font-size" not in said and "font-weight" not in said, "the message was a heading before; it is body text now"
    assert 'add(transcript,"msg user",value)' in SCRIPT  # still one text node, so a message can never be markup


def test_the_old_heading_style_message_is_gone():
    # Before, the person's words were a 1.45rem heading with a rule under it and the answer flowed on as plain text.
    assert "font-size:1.45rem" not in STYLE and "margin-top:1.6rem" not in rule(".msg.user")
    assert "border-bottom" not in rule(".msg.user") and "border-top" not in rule(".msg.user")


def test_komets_turn_begins_with_its_mark_and_name_put_in_once():
    body = function("komet")
    assert body, "the function that writes the line is gone"
    # Since KOMET can hand work to a specialist there can be a second speaker in a turn: the line is put in once for
    # each change of speaker, so the search ends at a line of the same speaker and a new one is written after another's.
    once = 'classList.contains("who")){if((node.dataset.by||"")===by)return;break}'
    assert once in body, "a second line for the same speaker would look like another one"
    assert 'classList.contains("user"))break' in body, "the search for a line must stop at the person's last message"
    assert 'orbMark(Boolean(by))' in body and 'name.textContent=by?titled(by):"KOMET"' in body
    assert "innerHTML" not in body and "createElementNS" not in body  # no markup from text


def test_the_line_is_written_for_what_komet_draws_and_never_for_the_person_or_a_note():
    kinds = re.search(r"const KOMETS=new Set\(\[([^\]]*)\]\)", SCRIPT)
    assert kinds, "the list of kinds that are KOMET's is gone"
    named = set(re.findall(r'"([a-z]+)"', kinds.group(1)))
    assert named == {"assistant", "thought", "error", "command", "file", "tool"}
    assert "user" not in named and "note" not in named  # a note is the hub speaking about the conversation, in the middle
    assert "output" not in named and "result" not in named  # these only add to a step that already has the line above it
    render = function("render")
    # `by` is the specialist an item is from, or nothing for KOMET itself (the line then says who speaks)
    assert render.index("if(KOMETS.has(item.kind))komet(by);") < render.index('if(item.kind==="assistant")')


def test_the_answer_being_written_sits_under_komets_line_and_takes_an_empty_line_away_with_it():
    # the words are under the line of whoever writes them: KOMET, or the specialist the hub names (`data.who`)
    assert re.search(r"komet\(data\.who\);\s*transcript\.appendChild\(draft\)", SCRIPT), "the draft must not appear with no speaker"
    drop = function("dropDraft")
    assert 'classList.contains("who"))end.remove()' in drop, "a name with nothing under it must not stay behind"
    assert 'draft.className="msg "+kind+" writing"' in SCRIPT and ".msg.writing>:last-child::after" in STYLE  # the caret still works


def test_the_copy_action_still_copies_the_answers_own_text():
    render = function("render")
    assert 'copy.textContent="Copy"' in render and "navigator.clipboard.writeText(value)" in render


def test_the_mark_is_the_moving_figure_in_small_and_still_for_whoever_asked_for_less_movement():
    # The orb beside the name is animated, not a still drawing.
    assert '<template id="mark">' not in PAGE
    made, drawn = function("orbMark"), function("drawMarks")
    assert 'createElement("canvas")' in made and 'setAttribute("aria-hidden","true")' in made
    assert "if(!made.inView)continue;" in drawn, "a long conversation has many marks: only those in view are drawn"
    assert "made.second?orbSecond:orbTint" in drawn and "busy?angle*2.4:angle" in drawn  # a specialist's colour; quicker where the work is
    assert 'reduced.matches||prefs.motion==="off"' in SCRIPT and "if(still()&&!app.hidden)drawMarks(0)" in SCRIPT
    assert "display:flex" in rule(".who") and "font-weight:600" in rule(".who")


def test_everything_of_komets_is_set_in_under_its_name_and_the_persons_bubble_is_not():
    inset = rule("#transcript>:not(.user):not(.note):not(.who)")
    assert re.fullmatch(r"margin-left:[\d.]+rem", inset), inset
    # Pictures of a page are still plain children of the conversation, so they are set in with the rest of the turn.
    assert 'add(transcript,"msg shot","")' in SCRIPT and "steps" in function("step")
    narrow = STYLE[STYLE.index("@media (max-width:760px)"):]
    assert "#transcript>:not(.user):not(.note):not(.who){margin-left:0}" in narrow, "a narrow window has no room to give away"


def test_a_thought_is_smaller_and_dimmer_than_an_answer_and_a_long_one_is_folded():
    said = rule(".msg.thought")
    assert "color:var(--dim)" in said and "border-left:" in said
    size = re.search(r"font-size:\.(\d+)rem", said)
    assert size and int(size.group(1).ljust(2, "0")) < 95, "a thought must be smaller than the answer's text"
    assert "-webkit-line-clamp:3" in rule(".msg.thought.folded span")
    body = function("thought")
    assert "words.textContent=value" in body and "innerHTML" not in body
    assert 'box.classList.add("folded")' in body and "value.length<=280" in body, "a short thought needs no button"
    assert '"Show all"' in body and '"Show less"' in body and 'setAttribute("aria-expanded"' in body
    assert 'more.type="button"' in body  # never a submit: the command bar's form is on the same page
    assert "html.no-thoughts .msg.thought{display:none}" in STYLE  # the setting that hides thoughts still does


def test_the_answer_keeps_a_comfortable_width_and_line():
    assert re.search(r"--column:\d+(px|rem)", STYLE) and "max-width:var(--column)" in rule("#transcript")
    assert "flex-direction:column" in rule("#transcript") and re.search(r"gap:[\d.]+rem", rule("#transcript"))
    height = re.search(r"line-height:([\d.]+)", rule(".msg.assistant"))
    assert height and 1.5 <= float(height.group(1)) <= 1.8
