"""An explicit click asks for input delivery, not a particular application state."""

import asyncio
import json

import pytest

from brain_host import as_brain_host
from freefall.providers.fake import FakeProvider
from freefall.server.interactive import FixedClick, parse_step_inputs
from freefall.server.visual_plan import VisualPlan
from freefall.tasks.execution import StepResult
from test_interactive_agent import VISUAL, browser_step
from test_server import ack, client, send, until
from test_settle_race import frame


def gesture(step=1, target="Minus", count=1, quantity=""):
    return dict(step=step, target=target, count=count, quantity=quantity)


def test_click_metadata_can_omit_empty_field_list():
    raw = json.dumps({"clicks": [gesture()]})
    assert parse_step_inputs(raw, "Click Minus", 1) == {0: FixedClick("Minus", 1)}


def planner(monkeypatch, replies, clicks, fields=()):
    as_brain_host(monkeypatch, "linux")
    model = FakeProvider(script=replies)
    model.target_reader = lambda: FakeProvider(script=json.dumps(dict(fields=fields, clicks=clicks)))
    model.focus_reader = lambda: FakeProvider(script="focused")
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: model)
    return model


@pytest.mark.parametrize(
    "task,count,quantity,expected",
    [
        ("Click Minus", 1, "", "click 24 24 left"),
        ("Dublu clic pe Minus", 2, "Dublu", "double 24 24"),
        ("Clique trois fois sur Minus", 3, "trois fois", "click 24 24 left x3"),
    ],
)
def test_wrong_count_is_blocked_then_static_screen_needs_no_more_commands(monkeypatch, task, count, quantity, expected):
    wrong = "double 24 24" if count == 1 else "click 24 24"
    model = planner(monkeypatch, [wrong, expected, "click 27 24"], [gesture(count=count, quantity=quantity)])

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=task, visual_action_limit=6)
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            assert cmd["line"] == expected
            execution = session.planning.execution
            await ack(ws, cmd)
            await frame(ws, 18, 1.5, "white", captured=1.5)
            await until(ws, "task.updated", state="done")
            assert len(session.acted) == 1 and len(model.calls) == 2
            assert execution.results == (StepResult(1, "acknowledgement"),)

    asyncio.run(run())


def test_hermes_only_reviews_the_form_value_when_clicks_are_fixed(monkeypatch):
    task = "Da clic de doua ori pe Plus, scrie Luca in Nume, apoi clic pe Minus"
    steps = ("Click Plus twice", "Enter Luca in Nume", "Click Minus")
    monkeypatch.setenv("FREEFALL_HERMES", "1")

    async def plan(*args):
        return VisualPlan(steps)

    monkeypatch.setattr("freefall.server.visual_plan.HermesPlanner.plan", plan)
    model = planner(
        monkeypatch,
        ["double 24 24", "click 55 24", 'type "Luca"', 'done "2: Nume contains Luca"', "click 86 24", "click 87 24"],
        [gesture(1, "Plus", 2, "de doua ori"), gesture(3)],
        [dict(step=2, label="Nume", value="Luca")],
    )

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=task, visual_action_limit=6)
            await until(ws, "visual.plan", steps=list(steps))
            execution = session.planning.execution
            for index, line in enumerate(["double 24 24", "click 55 24", 'type "Luca"', "click 86 24"]):
                await browser_step(ws, line, index)
            await until(ws, "visual.plan", completed=3)
            await until(ws, "task.updated", state="done")
            assert len(model.calls) == 5 and len(session.acted) == 4
            assert execution.results == (
                StepResult(1, "acknowledgement"),
                StepResult(2, "model"),
                StepResult(1, "acknowledgement"),
            )

    asyncio.run(run())


@pytest.mark.parametrize("acknowledged", [False, True])
def test_failure_or_failed_client_assertion_does_not_repeat(monkeypatch, acknowledged):
    model = planner(monkeypatch, ["click 24 24"], [gesture()])

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.verify"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text="Click Minus", visual_action_limit=6, visual_verify=True)
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            await ack(ws, cmd, ok=acknowledged)
            if acknowledged:
                await frame(ws, 18, 1.5, "red", captured=1.5)
                req = await until(ws, "visual.verify")
                await send(ws, "visual.verified", **req, matched=False, frame_seq=0)
                await until(ws, "error", code="unverified")
            await until(ws, "task.updated", state="stopped")
            assert len(model.calls) == 1

    asyncio.run(run())


@pytest.mark.parametrize(
    "entry",
    [
        gesture(count=2),
        gesture(count=2, quantity="twice"),
        gesture(count=True),
        gesture(target="Other"),
        gesture(count=4, quantity="4"),
        gesture(step=2),
        dict(gesture(), command="click 10 10"),
    ],
)
def test_untrusted_click_metadata_cannot_supply_extra_input(entry):
    with pytest.raises(ValueError):
        parse_step_inputs(json.dumps(dict(fields=[], clicks=[entry])), "Click Minus 4", 1)
