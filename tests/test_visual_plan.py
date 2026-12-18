"""The planner cannot post input, grant more actions or finish a task by itself."""

import asyncio
import json

import pytest

from brain_host import as_brain_host
from freefall.providers.fake import FakeProvider
from freefall.server.visual_plan import VisualPlan
from freefall.tasks.execution import StepResult
from test_interactive_agent import VISUAL, browser_step
from test_server import ack, client, send, until

TASK = "Selectează taburile 5 și 6 în ordine"
STEPS = ["Selectează tabul 5", "Selectează tabul 6"]


@pytest.mark.parametrize("steps", [[], "text", [2], [" "], ["a\nb"], ["x" * 201], ["x"] * 9])
def test_bad_plan(steps):
    with pytest.raises(ValueError):
        VisualPlan.parse(json.dumps({"steps": steps}))


def test_unexpected_plan_fields():
    with pytest.raises(ValueError):
        VisualPlan.parse('{"steps":["ok"],"commands":["press return"]}')


@pytest.fixture
def visual(monkeypatch):
    as_brain_host(monkeypatch, "linux")
    model = FakeProvider()
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: model)
    monkeypatch.setenv("FREEFALL_HERMES", "1")

    async def plan(task, limit, model):
        assert task == TASK and limit == 2
        return VisualPlan.parse(json.dumps({"steps": STEPS}))

    monkeypatch.setattr("freefall.server.dispatch.request_plan", plan)
    return model


def test_progress_is_per_milestone_and_final_requires_ack(visual):
    visual.scripts = [
        'click 24 24\ndone "1: premature"',
        'done "2: wrong step"',
        'done "1: active tab 5"',
        "click 55 24",
        'done "2: visible evidence"',
        'done "2: active tab 6"',
    ]

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2)
            assert (await until(ws, "visual.plan")) == {"steps": [], "completed": 0}
            assert (await until(ws, "visual.plan")) == {"steps": STEPS, "completed": 0}
            execution = session.planning.execution
            await browser_step(ws, "click 24 24", 0)
            await until(ws, "visual.plan", completed=1)
            assert execution.remaining == 1
            assert execution.current == STEPS[1]
            await browser_step(ws, "click 55 24", 1)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"] == 'done "2: active tab 6"'
            await ack(ws, done)
            await until(ws, "visual.plan", completed=2)
            await until(ws, "task.updated", state="done")
            assert execution.results == (StepResult(1, "model"), StepResult(1, "model"))
            assert execution.objective == TASK and execution.remaining == 0
            assert len(visual.calls) == 6
            for index, call in enumerate(visual.calls):
                system, context = call["messages"]
                assert context.content.startswith("Task: " + STEPS[int(index >= 3)])
                assert TASK in context.content
                assert system.single_command
            assert "Read-only visual verification" in system.content

    asyncio.run(run())


def test_no_budget_reset(visual):
    visual.scripts = ["click 24 24", 'done "1: tab 5"', "click 55 24", "click 85 24"]

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2)
            await browser_step(ws, "click 24 24", 0)
            await until(ws, "visual.plan", completed=1)
            await browser_step(ws, "click 55 24", 1)
            assert "action limit" in (await until(ws, "error"))["message"]
            assert len(session.acted) == 2

    asyncio.run(run())


def test_planning_failure_does_not_fall_through(visual, monkeypatch):
    async def fail(*args):
        raise ValueError("private data")

    monkeypatch.setattr("freefall.server.dispatch.request_plan", fail)

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2)
            error = (await until(ws, "error"))["message"]
            assert "Hermes" in error and "private data" not in error
            await until(ws, "computer.label.updated", label="Listening")
            assert not visual.calls
            await send(ws, "input.text.append", text="Apasă Ctrl+T", visual_action_limit=2)
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            assert cmd["line"] == "press control+t"
            await ack(ws, cmd)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_cancel_during_planning(visual, monkeypatch):
    waiting = asyncio.Event()
    cancelled = asyncio.Event()

    async def plan(*args):
        waiting.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    monkeypatch.setattr("freefall.server.dispatch.request_plan", plan)

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2)
            await asyncio.wait_for(waiting.wait(), 2)
            await send(ws, "computer.input.nack", scope="user-input", cmd_ids=[])
            await until(ws, "task.updated", state="stopped")
            assert cancelled.is_set() and not visual.calls and not session.acted

    asyncio.run(run())


def test_unreadable_final_call_retries_without_reposting(visual, monkeypatch):
    from freefall.providers.base import ProviderError
    from test_unreadable_reply_retry import Planner, turn_of

    model = Planner(
        "click 24 24",
        'done "1: Tab 5 selected"',
        "click 55 24",
        ProviderError("Qwen tool call parsing failed"),
        'done "2: Tab 6 selected"',
    )
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: model)

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2)
            await browser_step(ws, "click 24 24", 0)
            await browser_step(ws, "click 55 24", 1)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"] == 'done "2: Tab 6 selected"'
            await ack(ws, done)
            await until(ws, "visual.plan", completed=2)
            assert len(session.acted) == 2
            assert turn_of(model.calls[-1]) == turn_of(model.calls[-2])
            assert "No command ran this turn" in model.calls[-1]["messages"][1].content

    asyncio.run(run())


def test_local_qwen_profiles_share_one_model():
    from freefall.server.visual_plan import planner_model

    for tag in ("qwen3-vl:8b-instruct", "qwen3-vl:30b-a3b-instruct"):
        assert planner_model(f"ollama:{tag}") == tag
    with pytest.raises(ValueError):
        planner_model("ollama:other")


def test_legacy_client_runs_without_plan_events(visual, monkeypatch):
    visual.scripts = ['done "1: Tab 5 active"', 'done "2: Tab 6 active"']

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            emitted = []
            original = session.emit

            async def collect(kind, **data):
                emitted.append(kind)
                await original(kind, **data)

            monkeypatch.setattr(session, "emit", collect)
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"] == 'done "2: Tab 6 active"'
            await ack(ws, done)
            await until(ws, "task.updated", state="done")
            assert "visual.plan" not in emitted

    asyncio.run(run())
