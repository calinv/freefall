"""Check exactly what the local planner receives, without launching a model."""

import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from freefall.server import hermes_worker, visual_plan
from freefall.tasks.execution import Execution


def test_revision_sends_only_task_plan_and_remaining_budget(monkeypatch):
    run = Execution("Review order", 3, ("Open cart", "Check order"))
    run.record_action(12)
    run.observed(13)
    run.complete_step("visual")
    model = "qwen3-vl:8b-instruct"
    expected = {
        "objective": "Review order",
        "action_limit": 2,
        "confirmed": ["Open cart"],
        "unstarted": ["Check order"],
    }

    class FakeAgent:
        tools = []

        def __init__(self, **options):
            assert options["model"] == model
            assert options["enabled_toolsets"] == []

        def run_conversation(self, message, system_message):
            assert json.loads(message) == expected
            assert "at most 2 steps" in system_message
            return {"final_response": '{"steps":["Check total"]}'}

        def close(self):
            pass

    async def request(arguments):
        assert arguments == {**expected, "model": model}
        return visual_plan.VisualPlan.parse(hermes_worker.plan_visual_task(**arguments))

    monkeypatch.setitem(sys.modules, "run_agent", SimpleNamespace(AIAgent=FakeAgent))
    planner = visual_plan.HermesPlanner()
    monkeypatch.setattr(planner, "_request", request)
    revision = asyncio.run(planner.revise(run, model))
    assert run.current == "Check order"
    run.revise_remaining(revision.steps)
    assert run.current == "Check total"
    with pytest.raises(ValueError):
        asyncio.run(planner.revise(run, model))
