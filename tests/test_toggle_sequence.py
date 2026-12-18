"""Reciprocal actions in a plan are independently checked against the selected control."""

import asyncio
import json

import pytest

from brain_host import as_brain_host
from freefall.providers.fake import FakeProvider
from freefall.server.interactive import FixedClick, identify_step_inputs, paired_toggles
from freefall.server.visual_plan import VisualPlan
from freefall.tasks.execution import StepResult
from test_interactive_agent import VISUAL, browser_step
from test_server import client, send, until

GOALS = ("Mute audio", "Select second source", "Unmute audio")
PAIR = [
    dict(action="mute", reverse="unmute"),
    dict(action="select", reverse=""),
    dict(action="unmute", reverse="mute"),
]


@pytest.mark.parametrize("valid", [True, False])
def test_one_local_metadata_correction_before_input(valid):
    task = "Click twice on Apply, then select another item"
    invalid = json.dumps(dict(clicks=[dict(step=1, target="Invented", count=2, quantity="twice")]))
    corrected = invalid.replace("Invented", "Apply")
    reader = FakeProvider(script=[invalid, corrected if valid else invalid])
    reader.vendor = "ollama"
    result = identify_step_inputs(reader, task, ("Click Apply twice", "Choose another item"))
    if valid:
        assert asyncio.run(result) == {0: FixedClick("Apply", 2)}
    else:
        with pytest.raises(ValueError):
            asyncio.run(result)
    assert len(reader.calls) == 2 and not any(call["images"] for call in reader.calls)
    assert all("Invented" not in msg.content for msg in reader.calls[-1]["messages"])


@pytest.mark.parametrize(
    "entries",
    [
        PAIR[:2],
        PAIR[:2] + [PAIR[0]],
        [dict(action="click", reverse="click")] * 3,
        [dict(action="mute", reverse="unknown"), PAIR[1], dict(action="unknown", reverse="mute")],
    ],
)
def test_unaligned_or_nonreciprocal_metadata_cannot_constrain_a_plan(entries):
    reader = FakeProvider(script=json.dumps(dict(actions=entries)))
    assert not asyncio.run(paired_toggles(reader, ", ".join(GOALS), 3))


@pytest.mark.parametrize(
    "observations,expected,complete",
    [
        (["mute", "unmute", "unmute", "mute"], [24, 55, 24], True),
        (["unmute", "mute"], [55], True),
        (["unknown"], [], False),
        (["mute", "mute"], [24], False),
        (["mute", "unmute", "unknown"], [24, 55], False),
    ],
)
def test_toggle_pair(monkeypatch, observations, expected, complete):
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("FREEFALL_HERMES", "1")
    task = "If sound is on, " + ", ".join(GOALS)
    model = FakeProvider(script=["click 24 24", "click 55 24", 'done "2: second source selected"', "click 24 24"])
    intent = FakeProvider(script=['{"kind":"conditional"}', json.dumps(dict(actions=GOALS))])
    intent.vendor = "ollama"
    model.intent_reader = lambda: intent
    reader = FakeProvider(script=['{"fields":[]}', json.dumps(dict(actions=PAIR)), *observations])
    reader.vendor = "ollama"
    model.target_reader = lambda: reader
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: model)

    async def plan(self, objective, limit, model):
        assert objective == task and limit == 6
        return VisualPlan(GOALS)

    monkeypatch.setattr("freefall.server.visual_plan.HermesPlanner.plan", plan)

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=task, visual_action_limit=6)
            await until(ws, "visual.plan", steps=list(GOALS))
            execution = session.planning.execution
            for index, x in enumerate(expected):
                await browser_step(ws, f"click {x} 24", index)
            if complete:
                await until(ws, "task.updated", state="done")
                assert execution.results == (
                    StepResult(int(len(expected) == 3), "visual"),
                    StepResult(1, "model"),
                    StepResult(int(len(expected) == 3), "visual"),
                )
            else:
                await until(ws, "error", code="unverified")
                await until(ws, "task.updated", state="stopped")
            assert len(session.acted) == len(expected)
            assert [call["images"] for call in reader.calls] == [0, 0] + [1] * len(observations)

    asyncio.run(run())
