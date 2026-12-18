"""A named field needs a visual focus step before any text reaches Drive."""

import asyncio
import json

import pytest

from brain_host import as_brain_host
from freefall.providers.fake import FakeProvider
from freefall.server.interactive import parse_step_inputs
from freefall.tasks.execution import StepResult
from test_interactive_agent import VISUAL, browser_step
from test_server import ack, client, send, until
from test_settle_race import frame

TASK = "Scrie Ionut in campul Nume"
CLICK = "click 53 53"
TYPE = 'type "Ionut"'
DONE = 'done "Visible"'


def assignment(label, value):
    return FakeProvider(script=json.dumps({"fields": [{"step": 1, "label": label, "value": value}]}))


@pytest.fixture
def planner(monkeypatch):
    as_brain_host(monkeypatch, "linux")
    provider = FakeProvider(script=[CLICK, TYPE, DONE])
    provider.target_reader = lambda: assignment("Nume", "Ionut")
    provider.focus_reader = lambda: FakeProvider(script="focused")
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: provider)
    return provider


@pytest.mark.parametrize(
    "task,browser,typing,label",
    [
        (TASK, True, TYPE, "Nume"),
        ("Scrie Maria în câmpul Prenume", False, 'type "Maria"', "Prenume"),
        ("Scrie textul „Ana și Dan” în câmpul „Nume complet”.", False, 'type "Ana și Dan"', "Nume complet"),
        ('Type "Ionut" into the Name field', True, TYPE, "Name"),
        ("氏名欄にIonutを入力", True, TYPE, "氏名"),
    ],
)
def test_named_field_replans_early_typing_without_spending_an_action(planner, task, browser, typing, label):
    reader = assignment(label, json.loads(typing.removeprefix("type ")))
    planner.target_reader = lambda: reader
    planner.scripts = [typing, CLICK, typing, DONE]

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=task, visual_action_limit=2, visual_browser=browser)
            await browser_step(ws, CLICK, 0)
            execution = session.planning.execution
            await browser_step(ws, typing, 1)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"] == DONE and done["seq"] == 19
            await ack(ws, done)
            await until(ws, "task.updated", state="done")
            assert execution.results == (StepResult(2, "model"),)
            assert execution.remaining == 0
            assert len(planner.calls) == 4
            assert len(reader.calls) == 1 and reader.calls[0]["images"] == 0

    asyncio.run(run())


@pytest.mark.parametrize(
    "allowed,rejected",
    [
        ([], [TYPE, DONE]),
        ([], ["click 53 53 right"]),
        ([], ["click 53 53 x2"]),
        ([CLICK], [DONE]),
        ([CLICK], ['type "Ion"']),
        ([CLICK], ["press return"]),
        ([CLICK, TYPE], [TYPE]),
    ],
)
def test_named_field_stops_on_repeated_invalid_plans_even_with_spare_budget(planner, allowed, rejected):
    # FakeProvider repeats the last reply. Any extra command, including done,
    # fails until() while it waits for the stopped event.
    planner.scripts = allowed + rejected

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=6, visual_browser=True)
            for i, line in enumerate(allowed):
                await browser_step(ws, line, i)
            await until(ws, "task.updated", state="stopped")
            assert len(planner.calls) >= len(planner.scripts)

    asyncio.run(run())


@pytest.mark.parametrize("ok", [False, True])
def test_named_field_requires_successful_click_and_fresh_frame(planner, monkeypatch, ok):
    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2, visual_browser=True)
            (click,) = (await until(ws, "computer.commands"))["cmds"]
            assert click["line"] == CLICK
            wait = session.ring.wait_for

            async def short_wait(predicate, timeout):
                return await wait(predicate, min(timeout, 0.1))

            monkeypatch.setattr(session.ring, "wait_for", short_wait)
            await ack(ws, click, ok=ok)
            # A higher sequence captured before the click (posted at 1.0)
            # cannot establish focus. A failed click gets a fresh frame.
            await frame(ws, 18, 1.5, "red", captured=0.75 if ok else 1.5)
            await until(ws, "task.updated", state="stopped")
            assert len(planner.calls) == 1

    asyncio.run(run())


def test_unchanged_frame_after_typing_cannot_confirm_field_entry(planner):
    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            session.cfg.app_response_timeout_s = 0.1
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2, visual_browser=True)
            await browser_step(ws, CLICK, 0)
            (typing,) = (await until(ws, "computer.commands"))["cmds"]
            assert typing["line"] == TYPE and typing["seq"] == 18
            # The type timestamp must be later than the changed click frame at 1.5.
            await send(ws, "computer.command.results", results=[dict(cmd_id=typing["cmd_id"], at=2, ok=True, error="")])
            await frame(ws, 19, 2.5, "red", captured=2.5)  # Same pixels as frame 18.
            await until(ws, "task.updated", state="stopped")
            assert len(planner.calls) == 2

    asyncio.run(run())


def test_named_field_requires_budget_for_both_actions(planner):
    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=1, visual_browser=True)
            await until(ws, "task.updated", state="stopped")
            assert not planner.calls

    asyncio.run(run())


@pytest.mark.parametrize("task", ["Scrie „Ionut”", 'type "Ionut"', "Insère «Ionut» ici"])
def test_quoted_text_cannot_bypass_focus(planner, task):
    planner.target_reader = lambda: FakeProvider(script='{"fields":[]}')
    planner.scripts = [TYPE, DONE, TYPE]

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=task, visual_action_limit=2, visual_browser=True)
            await until(ws, "task.updated", state="stopped")
            assert planner.calls and not session.acted

    asyncio.run(run())


@pytest.mark.parametrize(
    "reply",
    [
        '{"fields":[{"step":1,"label":"Nume","value":"Other"}]}',
        '{"fields":[{"step":1,"label":"Other","value":"Ionut"}]}',
        '{"fields":[{"step":true,"label":"Nume","value":"Ionut"}]}',
        '{"fields":[{"step":2,"label":"Nume","value":"Ionut"}]}',
        '{"fields":[{"step":1,"label":"Nume","value":"Ionut","action":"click"}]}',
        '{"fields":[],"fields":[]}',
        "type Ionut",
    ],
)
def test_field_metadata_cannot_invent_a_literal_or_assign_to_another_step(reply):
    with pytest.raises(ValueError):
        parse_step_inputs(reply, TASK, 1)


@pytest.mark.parametrize("answer", ["unknown", "focused\nclick 1 2", "button", ""])
def test_failed_focus_inspection_prevents_typing(planner, answer):
    reader = FakeProvider(script=[answer])
    planner.focus_reader = lambda: reader

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=6)
            await browser_step(ws, CLICK, 0)
            await until(ws, "error", code="unverified")
            await until(ws, "task.updated", state="stopped")
            assert [v for _, v, _ in session.acted] == ["click"]
            assert len(reader.calls) == 1 and reader.calls[0]["images"] == 1
            assert reader.calls[0]["messages"][-1].content == "Nume"

    asyncio.run(run())
