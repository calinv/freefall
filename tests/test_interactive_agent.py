"""Exercise the private Linux element planner over the real session protocol."""

import asyncio
import json

import pytest

from brain_host import as_brain_host
from freefall.providers.fake import FakeProvider
from freefall.elements import ElementTable
from freefall.server.interactive import ElementRequest
from freefall.tasks.execution import StepResult
from test_elements import payload
from test_server import ack, client, send, until
from test_settle_race import frame

PLUS = dict(n=1, role="button", title="Plus", x=4, y=8, w=44, h=20)
MINUS = dict(n=2, role="button", title="Minus", x=60, y=8, w=44, h=20)
LABEL = dict(n=3, role="text", x=4, y=48, w=100, h=20)
PRIVATE = dict(mode="background", platform="linux", target_app="Counter", capture="app")


@pytest.fixture
def planner(monkeypatch):
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setattr("freefall.server.interactive.OBSERVATION_TIMEOUT", 0.3)
    provider = FakeProvider(script=['press #1\npress #2\ndone "finished"\n', 'press #4\ndone "finished"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: provider)
    return provider


async def counter(ws, seq, value, *, minus=2, field="title", captured=1.5):
    if seq != 17:  # client() already sent the initial frame.
        await frame(ws, seq, captured, "red" if seq == 18 else "blue", captured=captured)
    label = {**LABEL, field: f"Valoare {value}"}
    await send(ws, "ax.elements", **payload(PLUS, dict(MINUS, n=minus), label, table=f"t{seq}", seq=seq))


async def press(ws, seq, number):
    (command,) = (await until(ws, "computer.commands"))["cmds"]
    assert command["mode"] == "background"
    assert command["line"] == f"press #{number}"
    assert command["seq"] == seq
    assert command["element"] == dict(table=f"t{seq}", n=number)
    return command


@pytest.mark.parametrize("field", ["title", "value"])
def test_replans_each_press_from_the_verified_table(planner, field):
    async def run():
        async with client(**PRIVATE) as (ws, session):
            await counter(ws, 17, 0)
            task = "Apasă Plus și verifică «Valoare 1», apoi Minus și verifică «Valoare 0»"
            await send(ws, "input.text.append", text=task, element_action_limit=2)
            await ack(ws, await press(ws, 17, 1))
            execution = session.planning.execution
            # The second press and done in the first response must be discarded.
            await counter(ws, 18, 1, minus=4, field=field)
            await ack(ws, await press(ws, 18, 4))
            await counter(ws, 19, 0, minus=4, field=field)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"].startswith("done")
            await ack(ws, done)
            await until(ws, "task.updated", state="done")
            assert execution.results == (StepResult(2, "accessibility"),)
            assert execution.remaining == 0
            assert len(planner.calls) == 2
            context = planner.calls[1]["messages"][1].content
            assert '#4 button "Minus"' in context and "Valoare 1" in context

    asyncio.run(run())


@pytest.mark.parametrize("expected,actual", [(2, 1), (0, 1), (1, 10)])
def test_missing_checkpoint_stops_without_another_press(planner, expected, actual):
    async def run():
        async with client(**PRIVATE) as (ws, session):
            await counter(ws, 17, 0)  # A match before the action cannot satisfy the check.
            task = f"Apasă Plus și verifică «Valoare {expected}»"
            await send(ws, "input.text.append", text=task, element_action_limit=1)
            command = await press(ws, 17, 1)
            # The table was captured before the press (ack posts at 1.0).
            await counter(ws, 18, expected, captured=0.75)
            assert (await session.elements.wait_for(18, 128, 96, timeout=1)).frame_seq == 18
            await ack(ws, command)
            await counter(ws, 19, actual, minus=4)
            # until() rejects any intervening computer.commands.
            await until(ws, "task.updated", state="stopped")
            assert len(planner.calls) == 1

    asyncio.run(run())


def test_new_frame_cannot_reuse_a_stale_table(planner):
    async def run():
        async with client(**PRIVATE) as (ws, _):
            await counter(ws, 17, 0)
            await send(ws, "input.text.append", text="Apasă Plus apoi Minus", element_action_limit=2)
            await ack(ws, await press(ws, 17, 1))
            await frame(ws, 18, 1.5, "red", captured=1.5)
            await until(ws, "task.updated", state="stopped")
            assert len(planner.calls) == 1

    asyncio.run(run())


@pytest.mark.parametrize(
    "session,request_fields",
    [
        *[({}, {"element_action_limit": limit}) for limit in (0, 13, True, 1.5, "2", None)],
        ({"capture": "screen"}, {}),
        ({"target_app": None}, {}),
        ({"mode": "drive", "drive_consent": True}, {}),
        ({}, {"spoken": True}),
        ({}, {"replay": True}),
        ({}, {"routine_only": True}),
    ],
)
def test_invalid_agent_request_is_refused_before_planning(planner, session, request_fields):
    async def run():
        async with client(**{**PRIVATE, **session}) as (ws, _):
            fields = {"element_action_limit": 2, **request_fields}
            await send(ws, "input.text.append", text="Apasă Plus și verifică «Valoare 1»", **fields)
            await until(ws, "error")
            assert not planner.calls

    asyncio.run(run())


def test_user_checkpoints_and_remaining_task():
    task = "Apasă Plus și verifică dacă apare Valoare 1, apoi scrie Maria și verifică „Maria”."
    request = ElementRequest.parse(task, 2)
    assert request.checks == ("Valoare 1", "Maria")
    request.passed = 1
    assert request.remaining_task(task) == "apoi scrie Maria și verifică „Maria”"
    request.passed = 2
    assert not request.remaining_task(task)
    assert ElementRequest.parse('check "A" check «B»', 2).checks == ("A", "B")
    assert ElementRequest.parse("verifica daca apare 3.14.", 1).checks == ("3.14",)
    assert not ElementRequest.parse("Apasă Plus", 1).checks


@pytest.mark.parametrize("bad", ["«»", "«A", '""', "«A» verifică «B»", "«" + "x" * 161 + "»", "dacă apare"])
def test_malformed_check_is_not_ignored(bad):
    with pytest.raises(ValueError):
        ElementRequest.parse("apasă și verifică " + bad, 1)


def test_field_title_or_description_does_not_confirm_a_value():
    field = dict(role="field", title="Maria", description="Maria", value="Marian")
    table = ElementTable("t", 1, 200, 200, {1: field})
    assert not ElementRequest.visible(table, "Maria")
    assert ElementRequest.visible(table, "Marian")


@pytest.mark.parametrize("task", ["Apasă Plus", "Apasă Plus și verifică dacă apare Valoare 1."])
def test_single_action_can_finish_without_another_model_call(planner, task):
    planner.scripts = ["press #1\n"]

    async def run():
        async with client(**PRIVATE) as (ws, _):
            await counter(ws, 17, 0)
            await send(ws, "input.text.append", text=task, element_action_limit=1)
            await ack(ws, await press(ws, 17, 1))
            await counter(ws, 18, 1)
            await until(ws, "task.updated", state="done")
            assert len(planner.calls) == 1

    asyncio.run(run())


def test_planner_cannot_complete_a_check_from_the_initial_screen(planner):
    planner.scripts = ['done "Verified Valoare 1"\n']

    async def run():
        async with client(**PRIVATE) as (ws, _):
            await counter(ws, 17, 1)
            await send(ws, "input.text.append", text="Apasă Plus și verifică «Valoare 1»", element_action_limit=1)
            error = await until(ws, "error", code="stopped")
            assert "verified 0/1" in error["message"]
            await until(ws, "task.updated", state="stopped")
            assert len(planner.calls) == 1

    asyncio.run(run())


VISUAL = dict(mode="drive", platform="linux", drive_consent=True, capture="screen")


@pytest.mark.parametrize("limit", [0, -1, 13, True, None, "4"])
def test_visual_invalid_limit_stops_before_model(planner, limit):
    async def run():
        async with client(**VISUAL) as (ws, _):
            await send(ws, "input.text.append", text="Click", visual_action_limit=limit)
            await until(ws, "error")
            assert not planner.calls

    asyncio.run(run())


def test_visual_does_not_run_tail_or_duplicate_from_next_plan(planner):
    planner.scripts = ["click 24 24\npress a\n", "click 24 24\n", 'done "OK"\n']

    async def run():
        async with client(**VISUAL) as (ws, session):
            # Real Drive sessions refuse fake: demos. Mock the local provider in
            # this socket-only test without enabling scripted desktop control.
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text="Apasă butonul albastru", visual_action_limit=3)
            (click,) = (await until(ws, "computer.commands"))["cmds"]
            assert click["line"] == "click 24 24" and click["mode"] == "drive"
            execution = session.planning.execution
            await ack(ws, click)
            await frame(ws, 18, 1.5, "red", captured=1.5)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"].startswith("done")
            await ack(ws, done)
            await until(ws, "task.updated", state="done")
            assert execution.results == (StepResult(1, "model"),)
            assert execution.remaining == 2
            assert len(planner.calls) == 3

    asyncio.run(run())


def test_visual_move_uses_one_action_and_waits_for_a_new_frame(planner, monkeypatch):
    classify(planner, "general")
    monkeypatch.setenv("FREEFALL_DESKTOP_TRACE", "1")
    planner.scripts = ["move 24 30\nclick 24 30\n", "move 24 30\n", "move 50 40\n"]

    async def run():
        async with client(**VISUAL) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text="Move onto the player then click the icon", visual_action_limit=1)
            proposal = await until(ws, "visual.trace")
            assert proposal["verb"] == "move" and (proposal["x"], proposal["y"]) == (24, 30)
            safety = await until(ws, "computer.safety.started")
            (move,) = (await until(ws, "computer.commands"))["cmds"]
            assert move["cmd_id"] == safety["cmd_id"] == proposal["cmd_id"]
            assert move["target"] == safety["target"]
            assert move["line"] == "move 24 30" and move["seq"] == 17
            await ack(ws, move)
            tail = await until(ws, "visual.trace")
            assert tail["verb"] == "click" and tail["reason"] == "tail"
            await frame(ws, 18, 1.5, "red", captured=1.5)
            duplicate = await until(ws, "visual.trace")
            assert duplicate["seq"] == 18 and duplicate["reason"] == "duplicate"
            limit = await until(ws, "visual.trace")
            assert limit["verb"] == "move" and limit["reason"] == "limit"
            await until(ws, "task.updated", state="stopped")
            assert [verb for _, verb, _ in session.acted] == ["move"]
            assert "move X Y" in planner.calls[0]["messages"][0].content

    asyncio.run(run())


def test_visual_shortcut_is_exact_and_uses_the_normal_input_gate(planner):
    async def run():
        async with client(**VISUAL) as (ws, _):
            await send(ws, "input.text.append", text="press 8", visual_action_limit=2)
            (press,) = (await until(ws, "computer.commands"))["cmds"]
            assert press["line"] == "press 8" and press["mode"] == "drive"
            await ack(ws, press)
            await until(ws, "task.updated", state="done")
            assert not planner.calls

    asyncio.run(run())


@pytest.mark.parametrize("cfg", [PRIVATE, dict(platform="linux"), dict(VISUAL, capture="app", target_app="App")])
def test_visual_mode_requires_full_screen_linux_drive(planner, cfg):
    async def run():
        async with client(**cfg) as (ws, _):
            await send(ws, "input.text.append", text="Click", visual_action_limit=2)
            await until(ws, "error")
            assert not planner.calls

    asyncio.run(run())


def test_visual_browser_search_observes_each_input_before_finishing(planner):
    planner.focus_reader = lambda: FakeProvider(script="focused")
    task = "navigheaza la google.com si cauta comparatie intre Tesla si BYD"
    lines = [
        "press ctrl+l",
        'type "google.com"',
        "press return",
        "click 53 53",
        'type "comparatie intre Tesla si BYD"',
        "press return",
    ]
    planner.scripts = [line + '\ndone "too early"\n' for line in lines] + ['done "Search results visible"\n']

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=task, visual_action_limit=6)
            for i, line in enumerate(lines):
                (command,) = (await until(ws, "computer.commands"))["cmds"]
                assert command["line"] == line
                assert command["seq"] == 17 + i
                await ack(ws, command)
                await frame(ws, 18 + i, 1.5 + i, "blue" if i % 2 else "red", captured=1.5 + i)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"] == 'done "Search results visible"'
            assert done["seq"] == 23
            await ack(ws, done)
            await until(ws, "task.updated", state="done")
            assert len(planner.calls) == 7
            prompt = planner.calls[0]["messages"][0].content
            assert "exactly ONE command" in prompt and "at most 6" not in prompt
            assert "Check focus before typing" in prompt
            assert "Read-only visual verification" in planner.calls[-1]["messages"][0].content

    asyncio.run(run())


@pytest.mark.parametrize("reply", ["click 24 24", "wait 500", "this is not a command"])
def test_visual_stall_stops_only_the_request_and_keeps_console_ready(planner, reply):
    planner.scripts = ["click 24 24\n"] + [reply + "\n"] * 9

    async def run():
        async with client(**VISUAL) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text="Deschide pagina", visual_action_limit=6)
            (click,) = (await until(ws, "computer.commands"))["cmds"]
            await ack(ws, click)
            await frame(ws, 18, 1.5, "red", captured=1.5)
            error = await until(ws, "error", code="stopped")
            assert "no progress" in error["message"] and reply not in error["message"]
            await until(ws, "task.updated", state="stopped")
            assert len(planner.calls) == 4
            await send(ws, "input.text.append", text="press ctrl+t", visual_action_limit=6)
            (next_command,) = (await until(ws, "computer.commands"))["cmds"]
            assert next_command["line"] == "press control+t"
            await ack(ws, next_command)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


SEARCH = "navigheaza la google.com si pe urma cauta comparatie intre Tesla si BYD"
ADDRESS = ["press ctrl+l", 'type "https://google.com"', "press return"]


def classify(planner, kind, **fields):
    planner.intent_reader = lambda: FakeProvider(script=json.dumps({"kind": kind, **fields}))


def navigation(planner, address="google.com", query="comparatie intre Tesla si BYD"):
    classify(planner, "navigate", address=address, query=query)
    planner.focus_reader = lambda: FakeProvider(script="focused")


async def browser_step(ws, line, index):
    (cmd,) = (await until(ws, "computer.commands"))["cmds"]
    assert cmd["seq"] == 17 + index and cmd["line"] == line
    await ack(ws, cmd)
    await frame(ws, 18 + index, 1.5 + index, "blue" if index % 2 else "red", captured=1.5 + index)


def test_navigation_blocks_tab_click_before_and_after_search(planner):
    navigation(planner)
    planner.scripts = [
        "click 85 11\npress ctrl+tab\n",
        'type "comparatie intre Tesla si BYD"\n',
        "press return\n",
        "click 85 11\n",
        'done "Results visible"\n',
    ]

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=SEARCH, visual_action_limit=5, visual_browser=True)
            for i, line in enumerate([*ADDRESS, 'type "comparatie intre Tesla si BYD"', "press return"]):
                await browser_step(ws, line, i)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"] == 'done "Results visible"'
            await ack(ws, done)
            await until(ws, "task.updated", state="done")
            assert len(planner.calls) == 5
            assert "already submitted the address" in planner.calls[0]["messages"][1].content
            assert "Verification only" in planner.calls[-1]["messages"][1].content

    asyncio.run(run())


@pytest.mark.parametrize(
    "task,limit",
    [
        (SEARCH, 4),
        ("Mergi la javascript:alert(1)", 6),
        ("Accesează https://user:pass@example.com", 6),
        ("Deschide file:///tmp/a", 6),
    ],
)
def test_bad_navigation_stops_before_input_or_visual_planning(planner, task, limit):
    if task == SEARCH:
        navigation(planner)
    else:
        navigation(planner, address=task.split()[-1], query="")

    async def run():
        async with client(**VISUAL) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=task, visual_action_limit=limit, visual_browser=True)
            await until(ws, "task.updated", state="stopped")
            assert not planner.calls

    asyncio.run(run())


def test_failed_address_does_not_press_return_or_retry(planner):
    navigation(planner)

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=SEARCH, visual_action_limit=6, visual_browser=True)
            await browser_step(ws, ADDRESS[0], 0)
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            assert cmd["line"] == ADDRESS[1]
            await ack(ws, cmd, ok=False)
            await until(ws, "task.updated", state="stopped")
            assert not planner.calls

    asyncio.run(run())


@pytest.mark.parametrize("fields", [{"visual_browser": True}, {"visual_browser": "false", "visual_action_limit": 6}])
def test_browser_marker_needs_a_visual_request_and_a_bool(planner, fields):
    async def run():
        async with client(**VISUAL) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=SEARCH, **fields)
            await until(ws, "error")
            assert not planner.calls

    asyncio.run(run())


def test_navigation_restricts_model_to_user_query_and_single_submit():
    from freefall.commands import parse_line
    from freefall.server.interactive import BrowserNavigation

    nav = BrowserNavigation.from_intent(
        "Navighează la google.com și pe urmă caută comparație între Tesla și BYD",
        "google.com",
        "comparație între Tesla și BYD",
    )
    assert nav.url == "https://google.com"
    assert nav.query == "comparație între Tesla și BYD"
    for count in range(6):
        for line in ["click 855 11", "press ctrl+tab", 'type "unrelated"']:
            assert not nav.permits(parse_line(line, width=1920, height=1080), count)
        enter = parse_line("press return", width=1920, height=1080)
        assert nav.permits(enter, count) == (count in (2, 4))


def test_visual_hover_rejects_even_a_first_click(planner):
    classify(planner, "hover")
    planner.scripts = ["click 24 30\n", "move 24 30\n", 'done "hovered"\n']

    async def run():
        async with client(**VISUAL) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text="Mută doar cursorul pe buton fără click", visual_action_limit=6)
            (move,) = (await until(ws, "computer.commands"))["cmds"]
            assert move["line"] == "move 24 30"
            execution = session.planning.execution
            await ack(ws, move)
            await frame(ws, 18, 1.5, "red", captured=1.5)
            await until(ws, "task.updated", state="done")
            assert execution.results == (StepResult(1, "acknowledgement"),)
            assert len(planner.calls) == 2
            assert [v for _, v, _ in session.acted] == ["move"]

    asyncio.run(run())


HOVER_PLUS = "muta cursorul in centrul butonului Plus fara clic"


def test_hover_with_followup_keeps_the_no_click_constraint(planner):
    classify(planner, "hover_check")
    planner.scripts = ["move 26 18", "click 26 18", 'done "Tooltip visible"']

    async def run():
        async with client(**VISUAL) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            text = "Mută cursorul pe buton, fără clic, apoi verifică dacă apare un indiciu."
            await send(ws, "input.text.append", text=text, visual_action_limit=6)
            await browser_step(ws, "move 26 18", 0)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"] == 'done "Tooltip visible"'
            await ack(ws, done)
            await until(ws, "task.updated", state="done")
            assert [v for _, v, _ in session.acted] == ["move"]
            assert len(planner.calls) == 3

    asyncio.run(run())


def test_visual_browser_hover_finishes_before_replanning_and_allows_next_click(planner):
    classify(planner, "hover")
    planner.scripts = ["move 26 18\nmove 26 18\nclick 26 18\n", "click 26 18\n", 'done "clicked"\n']

    async def run():
        async with client(**VISUAL) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=HOVER_PLUS, visual_action_limit=6, visual_browser=True)
            (move,) = (await until(ws, "computer.commands"))["cmds"]
            assert move["line"] == "move 26 18"
            execution = session.planning.execution
            await ack(ws, move)
            await frame(ws, 18, 1.5, "red", captured=1.5)
            await until(ws, "task.updated", state="done")
            assert execution.results == (StepResult(1, "acknowledgement"),)
            assert len(planner.calls) == 1
            assert [v for _, v, _ in session.acted] == ["move"]

            classify(planner, "general")
            await send(ws, "input.text.append", text="Apasă Plus", visual_action_limit=6)
            (click,) = (await until(ws, "computer.commands"))["cmds"]
            assert click["line"] == "click 26 18" and click["seq"] == 18
            next_execution = session.planning.execution
            await ack(ws, click)
            await frame(ws, 19, 2.0, "blue", captured=2.0)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"].startswith("done")
            await ack(ws, done)
            await until(ws, "task.updated", state="done")
            assert next_execution.results == (StepResult(1, "model"),)
            assert len(planner.calls) == 3

    asyncio.run(run())


@pytest.mark.parametrize("ok", [False, True], ids=["failed-move", "no-fresh-frame"])
def test_visual_hover_requires_success_and_fresh_frame(planner, monkeypatch, ok):
    classify(planner, "hover")
    planner.scripts = ["move 26 18\n"]

    async def run():
        async with client(**VISUAL) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=HOVER_PLUS, visual_action_limit=6, visual_browser=True)
            (move,) = (await until(ws, "computer.commands"))["cmds"]
            assert move["line"] == "move 26 18"
            execution = session.planning.execution
            wait = session.ring.wait_for

            async def short_wait(predicate, timeout):
                return await wait(predicate, min(timeout, 0.1))

            monkeypatch.setattr(session.ring, "wait_for", short_wait)
            await ack(ws, move, ok=ok)
            if not ok:
                await frame(ws, 18, 1.5, "red", captured=1.5)
            await until(ws, "task.updated", state="stopped")
            assert execution.results == ()
            assert len(planner.calls) == 1

    asyncio.run(run())


@pytest.mark.parametrize("final", ['done "Setting enabled"\n', "click 38 38\n"])
def test_final_retry_after_duplicate_clicks_cannot_toggle_again(planner, final):
    planner.scripts = ["click 24 24\n"] * 3 + [final]

    async def run():
        async with client(**VISUAL) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text="Activează opțiunea selectată", visual_action_limit=6)
            (click,) = (await until(ws, "computer.commands"))["cmds"]
            await ack(ws, click)
            await frame(ws, 18, 1.5, "red", captured=1.5)
            if final.startswith("done"):
                (done,) = (await until(ws, "computer.commands"))["cmds"]
                assert done["line"].startswith("done")
                await ack(ws, done)
                await until(ws, "task.updated", state="done")
            else:
                await until(ws, "task.updated", state="stopped")
            assert [v for _, v, _ in session.acted] == ["click"]
            assert "Read-only visual verification" in planner.calls[-1]["messages"][0].content
            assert "current state" in planner.calls[0]["messages"][0].content

    asyncio.run(run())


@pytest.mark.parametrize("task", ["Pune pauză la Spotify.", "Pause VLC", "Activează notificările"])
def test_state_changes_use_the_same_visual_path(planner, monkeypatch, task):
    monkeypatch.setenv("FREEFALL_DESKTOP_TRACE", "1")
    planner.scripts = ['click 53 31\nclick 60 40\ndone "early"\n', 'done "state changed"']

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=task, visual_action_limit=2)
            proposal = await until(ws, "visual.trace")
            assert (proposal["x"], proposal["y"]) == (53, 31)
            safety = await until(ws, "computer.safety.started")
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            assert cmd["target"] == safety["target"]
            assert cmd["line"] == "click 53 31"
            await ack(ws, cmd)
            await frame(ws, 18, 1.5, "red", captured=1.5)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"] == 'done "state changed"' and done["seq"] == 18
            await ack(ws, done)
            await until(ws, "task.updated", state="done")
            assert [v for _, v, _ in session.acted] == ["click"]
            assert len(planner.calls) == 2
            for call in planner.calls:
                prompt = call["messages"][0].content.lower()
                assert all(word not in prompt for word in ("spotify", "shuffle", "playback", "pause button"))

    asyncio.run(run())


@pytest.mark.parametrize(
    "task", ["Pune pauză la Spotify.", "Turn on notification alerts", "Apasă tasta 8 o singură dată.", "Scrie „Maria”"]
)
def test_natural_language_allows_the_planner_to_ask_before_input(planner, task):
    planner.scripts = ['say "Which control?"']

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=task, visual_action_limit=2)
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            assert cmd["line"] == 'say "Which control?"'
            await ack(ws, cmd)
            await until(ws, "task.updated", state="done")
            assert not session.acted

    asyncio.run(run())


@pytest.mark.parametrize("total", [5, 6, 12])
def test_tab_sequence_can_finish_after_ten_turns_without_repeating_clicks(planner, total):
    # Reproduce the desktop trace. Only turns 1, 3, 4, 7 and 9 of the
    # first ten had a usable action. A fresh observation must still fit.
    clicks = [f"click {10 + 9 * i} 32" for i in range(total)]
    a, b, c, d, e = clicks[:5]
    planner.scripts = [a, "Checking.", b, c, "Checking the tabs.", "Next.", d, "Checking.", e, "Checking the last tab."]
    planner.scripts.extend(clicks[5:])
    planner.scripts.append('done "Last tab selected"')

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "chatgpt:fixture"
            await send(
                ws,
                "input.text.append",
                text="Selectează pe rând taburile din aplicație",
                visual_action_limit=max(6, total),
                visual_browser=True,
            )
            for i, line in enumerate(clicks):
                await browser_step(ws, line, i)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"] == 'done "Last tab selected"'
            assert done["seq"] == 17 + total
            await ack(ws, done)
            await until(ws, "task.updated", state="done")
            assert [v for _, v, _ in session.acted] == ["click"] * total
            assert len(planner.calls) == total + 6
            assert all(call["messages"][0].single_command for call in planner.calls)
            system, context = planner.calls[-1]["messages"]
            if total >= 6:
                assert "Read-only visual verification" in system.content
            else:
                assert "Remaining physical actions: 1" in context.content
            assert all(line in context.content for line in clicks)

    asyncio.run(run())


def test_visual_explicit_turn_limit_still_wins(planner):
    planner.scripts = ["click 15 30", "Checking.", "click 30 30"]

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "chatgpt:fixture"
            session.cfg.max_turns = 2
            await send(ws, "input.text.append", text="Select all tabs in order", visual_action_limit=6)
            await browser_step(ws, "click 15 30", 0)
            error = await until(ws, "error", code="max_turns")
            assert "after 2 turns" in error["message"]
            await until(ws, "task.updated", state="stopped")
            assert len(planner.calls) == 2
            assert [v for _, v, _ in session.acted] == ["click"]

    asyncio.run(run())


def test_visual_initial_format_repair_is_bounded_and_never_replays_input(planner):
    invalid = "press invalid_key_name\nclick 22 17\n"
    planner.scripts = [invalid] * 3 + ["click 17 20", 'done "Visible"'] + [invalid] * 4

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text="Apasă butonul albastru", visual_action_limit=1)
            await browser_step(ws, "click 17 20", 0)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"] == 'done "Visible"'
            await ack(ws, done)
            await until(ws, "task.updated", state="done")
            assert "Correct the command format" in planner.calls[1]["messages"][1].content
            await send(ws, "input.text.append", text="Apasă alt buton", visual_action_limit=1)
            error = await until(ws, "error", code="stopped")
            assert "rejected command" in error["message"] and "invalid_key_name" not in error["message"]
            await until(ws, "task.updated", state="stopped")
            assert [v for _, v, _ in session.acted] == ["click"]
            assert len(planner.calls) == 9

    asyncio.run(run())


@pytest.mark.parametrize(
    "reply",
    [
        '{"kind":"general","kind":"conditional"}',
        '{"kind":"general","commands":["click 1 2"]}',
        '{"kind":"other"}',
        '{"kind":"navigate","address":"example.com","query":""}',
        '{"kind":"navigate","address":"not-example.com","query":"fabricated"}',
        '{"kind":"navigate","address":"not-example.com","query":null}',
        "click 1 2",
    ],
)
def test_invalid_classification_stops_before_visual_planning(planner, reply):
    reader = FakeProvider(script=reply)
    planner.intent_reader = lambda: reader

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(
                ws, "input.text.append", text="Visite not-example.com", visual_action_limit=6, visual_browser=True
            )
            await until(ws, "task.updated", state="stopped")
            assert not planner.calls and not session.acted
            assert len(reader.calls) == 1 and reader.calls[0]["images"] == 0

    asyncio.run(run())
