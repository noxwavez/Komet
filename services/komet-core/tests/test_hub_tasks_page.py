"""The page's part of tasks, read as text: what must be there, and what must never be (the gateway's own page test bans
markup made from strings, stored state and outside addresses for the whole of hub.js; this adds what is particular to tasks)."""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "komet" / "hub" / "static"
PAGE, SCRIPT, LOOK = ((STATIC / name).read_text(encoding="utf-8") for name in ("index.html", "hub.js", "hub.css"))


def block(text: str, start: str, end: str) -> str:
    assert text.count(start) == 1 and end in text[text.index(start):]
    return text[text.index(start):text.index(end, text.index(start))]


TASKS_SCRIPT = block(SCRIPT, "/* Tasks: what KOMET is to do later", "function bytes(")
TASKS_LOOK = block(LOOK, "/* Tasks: the list, the form", "/* The side list has two parts")


def test_the_menu_the_panel_the_form_and_both_places_of_the_switch_are_in_the_page():
    for marker in ('role="menuitem" id="tasks-open">Tasks<', '<dialog id="tasks" aria-labelledby="tasks-title">', 'id="tasks-state" role="status"',
                   'id="tasks-auto"> Let KOMET run my tasks by itself<', 'id="tasks-list"', 'id="tasks-add"',
                   'id="tasks-text" rows="2" maxlength="2000"', 'id="tasks-kind"', 'id="tasks-date"', 'id="tasks-days"', 'id="tasks-every"',
                   'id="tasks-time"', 'id="tasks-place"', 'id="tasks-note" role="status"', '<span>Let KOMET run my tasks by itself<small',
                   'id="set-tasks-auto"></label>', '<dt>Tasks</dt><dd id="sys-tasks">', 'id="task-news" role="status" hidden'):
        assert marker in PAGE, marker
    assert PAGE.index('id="memory-open"') < PAGE.index('id="tasks-open"') < PAGE.index('id="system-open"')
    assert [int(n) for n in re.findall(r'<option value="(\d+)">every', PAGE)] == [1, 2, 3, 4, 6, 8, 12]  # the same as komet/hub/when.py's EVERY


def test_the_accounts_switch_in_settings_is_not_one_of_the_look_settings():
    """Controls with data-key are sent to /api/settings, which keeps how the page looks. Whether tasks run is not a look:
    it has its own route, and a page that sent it with the look settings would be refused and show the switch wrongly."""
    row = PAGE[PAGE.index('id="set-tasks-auto"') - 10:PAGE.index('id="set-tasks-auto"') + 40]
    assert "data-key" not in row
    assert '$("set-tasks-auto").addEventListener("change",event=>setTasksAuto(event.target.checked))' in SCRIPT
    assert 'call("PUT","api/tasks/settings"' in TASKS_SCRIPT


def test_the_page_says_plainly_which_switch_is_off():
    assert "Tasks are switched off on this KOMET, so nothing runs" in TASKS_SCRIPT and "komet-hub.sh tasks on" in TASKS_SCRIPT
    assert "KOMET does not run your tasks by itself: they are kept, and none runs at its time." in TASKS_SCRIPT
    assert 'data.tasks===false?"Off: tasks are kept, none runs"' in SCRIPT  # the System panel


def test_what_a_task_sent_is_labelled_from_the_gateways_mark_and_never_from_its_words():
    assert 'if(item.task===true){const label=document.createElement("span");label.className="task-label";label.textContent="Task"' in SCRIPT
    assert "RUN_LINE" not in SCRIPT and "Run by KOMET as a scheduled task" not in SCRIPT


def test_the_notice_is_asked_for_only_while_the_page_is_looked_at_and_makes_no_sound():
    news = block(SCRIPT, "async function taskNews(){", "function bytes(")
    assert news.index("if(app.hidden||document.hidden)return;") < news.index('call("GET","api/tasks/news"')
    assert "if(!app.hidden&&!document.hidden)newsTimer=setTimeout(taskNews,30000);" in news
    assert 'if(document.hidden){clearTimeout(newsTimer);newsTimer=null;clearTimeout(tasksTimer)}else{taskNews()' in SCRIPT
    for banned in ("Audio", "play(", "Notification", "vibrate", "speechSynthesis"):
        assert banned not in TASKS_SCRIPT, banned


def test_the_tasks_list_is_not_read_on_a_timer_of_its_own_while_nothing_is_due():
    assert TASKS_SCRIPT.count("setTimeout(") == 3  # the list's one look ahead, the delete button's second thought, the notice
    assert "setInterval" not in SCRIPT


def test_everything_tasks_show_is_made_from_text_and_asks_only_this_hub():
    for banned in ("innerHTML", "insertAdjacentHTML", "outerHTML", "document.write", "http:", "https:", "localStorage", "sessionStorage", "eval(",
                   "//"):
        assert banned not in TASKS_SCRIPT, banned
    assert set(re.findall(r'call\("[A-Z]+","([^"]+)"', TASKS_SCRIPT)) == {"api/tasks", "api/tasks/", "api/tasks/settings", "api/tasks/news"}


def test_the_look_of_tasks_takes_its_colours_from_the_look_variables_only():
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(|url\(|@import", re.sub(r"(^|\})[^{}]*\{", r"\1{", TASKS_LOOK))  # selectors aside
    colours = re.findall(r"(?:color|background|border(?:-color)?):([^;}]+)", TASKS_LOOK)
    assert colours and all("var(--" in value or value in ("none", "transparent") for value in colours), colours
