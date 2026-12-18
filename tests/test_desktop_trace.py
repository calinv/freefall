"""Desktop diagnostics over the test socket. No real desktop or input."""

import asyncio
import json

import pytest

from brain_host import as_brain_host
from freefall.providers.fake import FakeProvider
from freefall.server.hermes_transport import HermesTransport
from test_interactive_agent import SEARCH, VISUAL, navigation
from test_server import ack, client, send, until
from test_settle_race import frame


@pytest.fixture(autouse=True)
def desktop(monkeypatch):
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("FREEFALL_DESKTOP_TRACE", "1")
    monkeypatch.setenv("FREEFALL_DESKTOP_DEBUG_EVENTS", "1")


@pytest.mark.parametrize("debug", [False, True])
def test_trace_identifies_commands_and_redacts_skipped_text(monkeypatch, debug):
    if not debug:
        monkeypatch.delenv("FREEFALL_DESKTOP_DEBUG_EVENTS")
    planner = FakeProvider(script=['click 24 30\ntype "secret"\n', "click 24 30\n", 'done "secret"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client(**VISUAL) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text="Click the blue button", visual_action_limit=3)
            proposal = await until(ws, "visual.trace")
            assert proposal["phase"] == "proposed" and proposal["source"] == "model"
            assert proposal["seq"] == 17 and (proposal["x"], proposal["y"]) == (24, 30)
            if debug:
                assert (proposal["width"], proposal["height"], proposal["display"]) == (128, 96, 7)
                assert (proposal["button"], proposal["count"]) == ("left", 1)
                assert proposal["turn"] == 1 and proposal["task_id"] == session.current
            else:
                assert proposal.keys() == {"phase", "seq", "cmd_id", "verb", "source", "ms", "x", "y"}
            assert isinstance(proposal["ms"], int) and proposal["ms"] >= 0
            safety = await until(ws, "computer.safety.started")
            (click,) = (await until(ws, "computer.commands"))["cmds"]
            assert click["cmd_id"] == safety["cmd_id"] == proposal["cmd_id"]
            await ack(ws, click)
            await frame(ws, 18, 1.5, "red", captured=1.5)
            tail = await until(ws, "visual.trace")
            if debug:
                observed = await until(ws, "visual.trace")
                assert observed == dict(proposal, phase="observed", after_seq=18)
            duplicate = await until(ws, "visual.trace")
            if debug:
                assert duplicate["turn"] == 2 and duplicate["task_id"] == proposal["task_id"]
            assert tail["phase"] == duplicate["phase"] == "blocked"
            assert tail["chars"] == 6 and tail["reason"] == "tail"
            assert duplicate["reason"] == "duplicate" and duplicate["seq"] == 18
            assert tail["cmd_id"] != duplicate["cmd_id"]
            assert all(t["cmd_id"].startswith("skip_") for t in (tail, duplicate))
            finish = await until(ws, "visual.trace")
            assert finish["verb"] == "done" and "secret" not in repr([tail, finish])
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["cmd_id"] == finish["cmd_id"] == "c_000000000002"
            await ack(ws, done)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_declined_instant_chord_is_blocked_with_same_id():
    async def run():
        async with client(**VISUAL) as (ws, session):
            await send(ws, "input.text.append", text="press ctrl+w", visual_action_limit=2)
            proposal = await until(ws, "visual.trace")
            assert proposal["source"] == "instant" and proposal["keys"] == "control+w"
            assert proposal["ms"] == 0 and proposal["task_id"] == session.current
            confirmation = await until(ws, "confirm.request")
            await send(ws, "confirm.reply", confirm_id=confirmation["confirm_id"], approved=False)
            blocked = await until(ws, "visual.trace")
            assert blocked == dict(proposal, phase="blocked", reason="denied")
            await until(ws, "task.updated", state="stopped")

    asyncio.run(run())


def test_prepared_keyboard_step_is_distinct_from_model(monkeypatch):
    planner = FakeProvider()
    navigation(planner)
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client(**VISUAL) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=SEARCH, visual_action_limit=5, visual_browser=True)
            proposal = await until(ws, "visual.trace")
            assert proposal["source"] == "keyboard" and proposal["keys"] == "control+l"
            (command,) = (await until(ws, "computer.commands"))["cmds"]
            await ack(ws, command, ok=False)
            await frame(ws, 18, 1.5, "red", captured=1.5)
            await until(ws, "task.updated", state="stopped")

    asyncio.run(run())


@pytest.mark.parametrize("env,options,owner", [("0", VISUAL, True), ("1", VISUAL, False), ("1", {}, True)])
def test_trace_needs_both_opt_in_and_visual_session(monkeypatch, env, options, owner):
    monkeypatch.setenv("FREEFALL_DESKTOP_TRACE", env)

    async def run():
        async with client(**options) as (ws, session):
            session.owner = owner
            await send(ws, "input.text.append", text="press ctrl+t")
            async with asyncio.timeout(3):
                while True:
                    event = json.loads(await ws.recv())
                    assert event["type"] != "visual.trace"
                    if event["type"] == "computer.commands":
                        await ack(ws, event["data"]["cmds"][0])
                    elif event["type"] == "task.updated" and event["data"]["state"] == "done":
                        break

    asyncio.run(run())


@pytest.mark.parametrize("debug", [False, True])
def test_hermes_keeps_initial_plan_and_reports_goal_per_attempt(monkeypatch, debug):
    async def execute(self, *, action, **kwargs):
        await action("observe", plan=["Selectează", "Verifică"], goal="Verifică fereastra")
        await action("click 500 500", goal="Selectează")
        await action("click 500 500", plan=["Alt plan"], goal="Verifică")
        return "Done"

    monkeypatch.setenv("FREEFALL_HERMES", "agent")
    monkeypatch.setenv("FREEFALL_DESKTOP_DEBUG_EVENTS", str(int(debug)))
    monkeypatch.setattr(HermesTransport, "run", execute)

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:qwen3-vl:8b-instruct"
            session.cfg.decider = "local"
            await send(ws, "input.text.append", text="Use the control", visual_action_limit=2)
            proposal = await until(ws, "visual.trace", phase="proposed")
            assert proposal["plan"] == ["Selectează", "Verifică"] and proposal["goal"] == "Selectează"
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            assert "goal" not in cmd and "plan" not in cmd
            await ack(ws, cmd)
            await frame(ws, 18, 1.5, "red", captured=1.5)
            blocked = await until(ws, "visual.trace", phase="blocked", reason="duplicate")
            assert blocked["plan"] == proposal["plan"] and blocked["goal"] == "Verifică"
            await until(ws, "task.updated", state="stopped")

    asyncio.run(run())


@pytest.mark.parametrize(
    "line,details",
    [
        ("drag 500 500 250 250", dict(x2=32, y2=24)),
        ("scroll 500 500 -2 5", dict(dx=-2, dy=5)),
        ("double 500 500", dict(button="left", count=2)),
        ("click 500 500 right x3", dict(button="right", count=3)),
    ],
)
def test_hermes_trace_uses_frame_pixels_and_preserves_input_details(monkeypatch, line, details):
    async def execute(self, *, action, **kwargs):
        await action(line)
        return "Complete"

    monkeypatch.setenv("FREEFALL_HERMES", "agent")
    monkeypatch.setattr(HermesTransport, "run", execute)

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:qwen3-vl:8b-instruct"
            session.cfg.decider = "local"
            await send(ws, "input.text.append", text="Use the control", visual_action_limit=1)
            proposal = await until(ws, "visual.trace")
            assert proposal.items() >= dict(details, phase="proposed", seq=17, x=64, y=48).items()
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            assert cmd["cmd_id"] == proposal["cmd_id"]
            await ack(ws, cmd)
            await frame(ws, 18, 1.5, "red", captured=1.5)
            assert await until(ws, "visual.trace") == dict(proposal, phase="observed", after_seq=18)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())
