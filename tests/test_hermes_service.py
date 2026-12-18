"""Exercise the planner lifecycle without starting MCP or loading a model."""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from freefall.server import visual_plan
from freefall.tasks.execution import Execution


@pytest.fixture
def worker(monkeypatch):
    state = SimpleNamespace(opened=asyncio.Event(), blocked=asyncio.Event(), connections=[], closed=[])

    @asynccontextmanager
    async def connection():
        owner = asyncio.current_task()
        calls = []
        number = len(state.connections)
        state.connections.append(calls)
        state.opened.set()

        async def call_tool(name, arguments):
            assert name == "plan_visual_task"
            assert number not in state.closed
            calls.append(arguments)
            objective = arguments["objective"]
            if objective == "crash":
                raise BrokenPipeError("worker exited")
            if objective == "block":
                state.blocked.set()
                await asyncio.Future()
            text = json.dumps({"steps": ["revised" if "confirmed" in arguments else objective]})
            return SimpleNamespace(isError=False, content=[SimpleNamespace(type="text", text=text)])

        try:
            yield SimpleNamespace(call_tool=call_tool)
        finally:
            # The MCP context contains AnyIO cancel scopes owned by the entering task.
            assert asyncio.current_task() is owner
            state.closed.append(number)

    monkeypatch.setattr(visual_plan, "_connection", connection)
    return state


def test_warm_connection_serves_plans_and_revision(worker):
    async def scenario():
        planner = visual_plan.HermesPlanner()
        planner.start()
        try:
            await asyncio.wait_for(worker.opened.wait(), 2)
            assert worker.connections == [[]]
            assert (await planner.plan("first", 3, "a")).steps == ("first",)
            run = Execution("first", 3, ("open", "edit"))
            run.record_action(1)
            run.observed(2)
            run.complete_step("model")
            assert (await planner.revise(run, "a")).steps == ("revised",)
            assert (await planner.plan("second", 5, "b")).steps == ("second",)
            assert worker.closed == []
            assert worker.connections == [
                [
                    {"objective": "first", "action_limit": 3, "model": "a"},
                    {
                        "objective": "first",
                        "action_limit": 2,
                        "model": "a",
                        "confirmed": ["open"],
                        "unstarted": ["edit"],
                    },
                    {"objective": "second", "action_limit": 5, "model": "b"},
                ]
            ]
        finally:
            await planner.close()
        assert worker.closed == [0]

    asyncio.run(scenario())


def test_crash_recovers_on_next_request_without_replaying(worker):
    async def scenario():
        planner = visual_plan.HermesPlanner()
        try:
            with pytest.raises(RuntimeError, match="Hermes connection lost"):
                await planner.plan("crash", 2, "a")
            assert (await planner.plan("next", 2, "a")).steps == ("next",)
            assert [[call["objective"] for call in calls] for calls in worker.connections] == [["crash"], ["next"]]
        finally:
            await planner.close()
        assert worker.closed == [0, 1]

    asyncio.run(scenario())


def test_cancel_in_flight_request_releases_worker(worker):
    async def scenario():
        planner = visual_plan.HermesPlanner()
        request = asyncio.create_task(planner.plan("block", 3, "a"))
        try:
            await worker.blocked.wait()
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            assert (await planner.plan("next", 2, "a")).steps == ("next",)
        finally:
            await planner.close()
        assert worker.closed == [0, 1]

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_closing_one_planner_leaves_other_connection_intact(worker):
    async def scenario():
        first = visual_plan.HermesPlanner()
        second = visual_plan.HermesPlanner()
        try:
            try:
                await first.plan("one", 1, "a")
                await second.plan("two", 1, "a")
            finally:
                await first.close()
            assert worker.closed == [0]
            assert (await second.plan("three", 1, "a")).steps == ("three",)
            assert [[call["objective"] for call in calls] for calls in worker.connections] == [
                ["one"],
                ["two", "three"],
            ]
        finally:
            await second.close()
        assert worker.closed == [0, 1]

    asyncio.run(scenario())


def test_close_interrupts_busy_worker_and_prevents_restart(worker):
    async def scenario():
        planner = visual_plan.HermesPlanner()
        request = asyncio.create_task(planner.plan("block", 3, "a"))
        try:
            await worker.blocked.wait()
        finally:
            await planner.close()
        with pytest.raises(RuntimeError, match="Hermes session stopped"):
            await request
        await planner.close()
        with pytest.raises(RuntimeError, match="Hermes session closed"):
            await planner.plan("next", 2, "a")
        assert worker.closed == [0]
        assert len(worker.connections) == 1

    asyncio.run(asyncio.wait_for(scenario(), 3))


@pytest.mark.parametrize("enabled", [True, False])
def test_session_owns_optional_server_before_first_request(worker, monkeypatch, enabled):
    from unittest.mock import AsyncMock

    from freefall.config import Config
    from freefall.server.session import Session

    monkeypatch.setenv("FREEFALL_HERMES", "1" if enabled else "0")

    async def scenario():
        session = Session(Config(provider="ollama:qwen3-vl:8b-instruct", decider="local", stt="off"), ws=object())
        session.owner = True
        monkeypatch.setattr(session, "emit", AsyncMock())
        try:
            await session.create(
                dict(modes=["drive"], platform="linux", drive_consent=True, mode="drive", capture="screen")
            )
            if enabled:
                await asyncio.wait_for(worker.opened.wait(), 2)
                assert worker.connections == [[]]
            else:
                assert session.hermes is None and not worker.connections
        finally:
            await session.close()
        assert worker.closed == ([0] if enabled else [])

    asyncio.run(scenario())
