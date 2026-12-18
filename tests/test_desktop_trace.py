"""Desktop diagnostics over the test socket. No real desktop or input."""

import asyncio
import json

import pytest

from brain_host import as_brain_host
from freefall.providers.fake import FakeProvider
from test_interactive_agent import SEARCH, VISUAL, navigation
from test_server import ack, client, send, until
from test_settle_race import frame


@pytest.fixture(autouse=True)
def desktop(monkeypatch):
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("FREEFALL_DESKTOP_TRACE", "1")


def test_trace_identifies_commands_and_redacts_skipped_text(monkeypatch):
    planner = FakeProvider(script=['click 24 30\ntype "secret"\n', "click 24 30\n", 'done "secret"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client(**VISUAL) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text="Click the blue button", visual_action_limit=3)
            proposal = await until(ws, "visual.trace")
            assert proposal["phase"] == "proposed" and proposal["source"] == "model"
            assert proposal["seq"] == 17 and (proposal["x"], proposal["y"]) == (24, 30)
            assert isinstance(proposal["ms"], int) and proposal["ms"] >= 0
            safety = await until(ws, "computer.safety.started")
            (click,) = (await until(ws, "computer.commands"))["cmds"]
            assert click["cmd_id"] == safety["cmd_id"] == proposal["cmd_id"]
            await ack(ws, click)
            await frame(ws, 18, 1.5, "red", captured=1.5)
            tail = await until(ws, "visual.trace")
            duplicate = await until(ws, "visual.trace")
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
        async with client(**VISUAL) as (ws, _):
            await send(ws, "input.text.append", text="press ctrl+w", visual_action_limit=2)
            proposal = await until(ws, "visual.trace")
            assert proposal["source"] == "instant" and proposal["keys"] == "control+w"
            assert proposal["ms"] == 0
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
