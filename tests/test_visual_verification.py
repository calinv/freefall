"""A client-only expectation gates both instant and planned visual completion."""

import asyncio

import pytest

from brain_host import as_brain_host
from freefall.providers.fake import FakeProvider
from freefall.server.visual_plan import VisualPlan
from freefall.tasks.execution import StepResult
from test_interactive_agent import VISUAL, browser_step
from test_server import ack, client, send, until
from test_settle_race import frame

CHECKED = dict(**VISUAL, capabilities=["visual.plan", "visual.verify"], confirmations=False)


@pytest.fixture
def model(monkeypatch):
    as_brain_host(monkeypatch, "linux")
    model = FakeProvider()
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: model)
    monkeypatch.setenv("FREEFALL_HERMES", "1")

    async def plan(*args):
        return VisualPlan(("Press the button",))

    monkeypatch.setattr("freefall.server.visual_plan.HermesPlanner.plan", plan)
    return model


@pytest.mark.parametrize(
    "case", ["match", "mismatch", "stale", "old_capture", "same_capture", "missing_meta", "hold", "timeout"]
)
def test_completion_requires_matching_result_and_new_frame(model, case, monkeypatch):
    model.scripts = ["click 24 24", 'done "1: message appeared"']
    if case == "timeout":
        monkeypatch.setattr("freefall.server.session.VISUAL_VERIFY_TIMEOUT", 0.1)

    async def run():
        async with client(**CHECKED) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text="Press the button", visual_action_limit=2, visual_verify=True)
            await until(ws, "visual.plan", completed=0, steps=["Press the button"])
            logged = []
            monkeypatch.setattr(session.planning, "_log", lambda kind, **data: logged.append((kind, data)))
            execution = session.planning.execution
            await browser_step(ws, "click 24 24", 0)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            await ack(ws, done)
            req = await until(ws, "visual.verify")
            assert set(req) == {"request_id"} and execution.completed == 0
            assert len(req["request_id"]) == 32
            assert all(kind != "run_done" for kind, _ in logged)
            await send(ws, "visual.verified", request_id="0" * 32, matched=True, frame_seq=18)
            if case == "hold":
                session.note_frames_held("paused")
                session.note_frames_held(None)
            if case != "timeout":
                captured = {"old_capture": 0.1, "same_capture": 1.5, "missing_meta": None}.get(case, 2.0)
                await frame(ws, 19, 2.0, "red", captured=captured)
                await send(
                    ws, "visual.verified", **req, matched=case != "mismatch", frame_seq=18 if case == "stale" else 19
                )
            if case == "match":
                await until(ws, "visual.plan", completed=1)
                await until(ws, "task.updated", state="done")
                assert execution.results == (StepResult(1, "accessibility"),)
            else:
                await until(ws, "error", code="unverified")
                await until(ws, "task.updated", state="stopped")
                assert execution.completed == 0
            assert [data["status"] for kind, data in logged if kind == "run_done"] == [
                "done" if case == "match" else "unverified"
            ]
            assert execution.actions == 1 and len(model.calls) == 2
            assert not session.pending
            await until(ws, "computer.label.updated", label="Listening")
            # A late reply cannot resurrect a task or trigger another input.
            await send(ws, "visual.verified", **req, matched=True, frame_seq=19)
            await send(ws, "input.text.append", text="press ctrl+t", visual_action_limit=1)
            (key,) = (await until(ws, "computer.commands"))["cmds"]
            await ack(ws, key)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


@pytest.mark.parametrize("match", [True, False])
def test_browser_shortcut_is_also_verified(model, match):
    async def run():
        async with client(**CHECKED) as (ws, session):
            await send(
                ws,
                "input.text.append",
                text="press ctrl+t",
                visual_action_limit=1,
                visual_browser=True,
                visual_verify=True,
            )
            (key,) = (await until(ws, "computer.commands"))["cmds"]
            await ack(ws, key)
            req = await until(ws, "visual.verify")
            await frame(ws, 18, 1.5, "red", captured=1.5)
            await send(ws, "visual.verified", **req, matched=match, frame_seq=18)
            await until(ws, "task.updated", state="done" if match else "stopped")
            assert len(session.acted) == 1 and not model.calls

    asyncio.run(run())


def test_no_input_cannot_confirm_a_change(model):
    model.scripts = ['done "1: message appeared"']

    async def run():
        async with client(**CHECKED) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text="Press the button", visual_action_limit=2, visual_verify=True)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            await ack(ws, done)
            await until(ws, "error", code="unverified")
            await until(ws, "task.updated", state="stopped")
            assert not session.acted

    asyncio.run(run())


def test_verification_requires_negotiation(model):
    async def run():
        async with client(**VISUAL) as (ws, session):
            await send(ws, "input.text.append", text="press ctrl+t", visual_action_limit=1, visual_verify=True)
            await until(ws, "error", code="bad_event")
            assert not session.acted

    asyncio.run(run())


def test_positive_verification_requires_nonzero_frame(model):
    async def run():
        async with client(**CHECKED) as (ws, session):
            await send(ws, "visual.verified", request_id="0" * 32, matched=True, frame_seq=0)
            await until(ws, "error", code="bad_event")
            assert not session.acted

    asyncio.run(run())
