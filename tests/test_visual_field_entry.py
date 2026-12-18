"""A named field needs a visual focus step before any text reaches Drive."""

import asyncio

import pytest

from brain_host import as_brain_host
from freefall.providers.fake import FakeProvider
from freefall.tasks.execution import StepResult
from test_interactive_agent import VISUAL, browser_step
from test_server import ack, client, send, until
from test_settle_race import frame

TASK = "Scrie Ionut in campul Nume"
CLICK = "click 53 53"
TYPE = 'type "Ionut"'
DONE = 'done "Visible"'


@pytest.fixture
def planner(monkeypatch):
    as_brain_host(monkeypatch, "linux")
    provider = FakeProvider(script=[CLICK, TYPE, DONE])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: provider)
    return provider


@pytest.mark.parametrize(
    "task,browser,typing",
    [
        (TASK, True, TYPE),
        ("Scrie Maria în câmpul Prenume", False, 'type "Maria"'),
        ("Scrie textul „Ana și Dan” în câmpul „Nume complet”.", False, 'type "Ana și Dan"'),
        ('Type "Ionut" into the Name field', True, TYPE),
    ],
)
def test_named_field_replans_early_typing_without_spending_an_action(planner, task, browser, typing):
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


def test_direct_quoted_text_uses_current_focus(planner):
    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text="Scrie „Ionut”", visual_action_limit=1, visual_browser=True)
            (command,) = (await until(ws, "computer.commands"))["cmds"]
            assert command["line"] == TYPE and command["mode"] == "drive"
            await ack(ws, command)
            await until(ws, "task.updated", state="done")
            assert not planner.calls

    asyncio.run(run())
