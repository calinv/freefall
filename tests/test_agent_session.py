"""Drive a real Linux visual session over fake WebSocket input with a scripted Hermes peer."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import pytest

from brain_host import as_brain_host
from freefall.config import Config
from freefall.brain.loop import REFUSED_TURNS_LIMIT
from freefall.server.hermes_transport import CodexAuthRequired, HermesTransport
from test_interactive_agent import VISUAL, browser_step
from test_server import ack, client, send, until
from test_settle_race import frame

MODEL = "qwen3-vl:8b-instruct"
CLICK = "click 500 500"
WIRE_CLICK = "click 64 48 left"


@pytest.fixture
def peer(monkeypatch):
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("FREEFALL_HERMES", "agent")
    run = AsyncMock(return_value="Complete")
    monkeypatch.setattr(HermesTransport, "run", run)
    return run


@pytest.fixture
def agent(peer, monkeypatch):
    native = Mock(side_effect=AssertionError("unexpected native route"))
    monkeypatch.setattr("freefall.server.session.get_provider", native)
    monkeypatch.setattr("freefall.server.session.visual_shortcut", native)
    monkeypatch.setattr("freefall.server.dispatch.input_policy", native)
    yield peer
    native.assert_not_called()


@asynccontextmanager
async def desktop():
    async with client(**VISUAL, capabilities=["visual.verify"], confirmations=False) as (ws, session):
        session.cfg.provider = f"ollama:{MODEL}"
        session.cfg.decider = "local"
        yield ws, session


@pytest.mark.parametrize("over_limit", [False, True])
def test_agent_owns_first_action_and_sees_each_new_frame(agent, over_limit):
    results = []

    async def execute(*, action, **kwargs):
        for line in (CLICK, CLICK, 'type "Maria"'):
            results.append(await action(line))
        if over_limit:
            results.append(await action("click 60 24"))
        return "Maria visible"

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, session):
            task = "Click the name field and enter Maria"
            await send(ws, "input.text.append", text=task, visual_action_limit=2)
            await browser_step(ws, WIRE_CLICK, 0)
            await browser_step(ws, 'type "Maria"', 1)
            await until(ws, "task.updated", state="stopped" if over_limit else "done")
            agent.assert_awaited_once()
            request = agent.await_args.kwargs
            assert request["task"] == task and request["model"] == MODEL and request["limit"] == 2
            assert request["frame"].seq == 17
            expected = [
                ("ok", 1, 18),
                ("blocked", 1, 18),
                ("ok", 0, 19),
            ]
            if over_limit:
                expected.append(("blocked", 0, 19))
            assert [(r["status"], r["remaining"], r["seq"]) for r in results] == expected
            assert results[0]["image"] != results[2]["image"] == session.ring.newest().b64()

    asyncio.run(run())


@pytest.mark.parametrize("value", ["Luca", "450 430 Luca"])
def test_hermes_typing_rejects_stray_coordinates_and_preserves_literals(agent, monkeypatch, value):
    monkeypatch.setenv("FREEFALL_DESKTOP_TRACE", "1")
    monkeypatch.setenv("FREEFALL_DESKTOP_DEBUG_EVENTS", "1")
    invalid = ["type 450 430 Luca", 'type 450 430 "Luca"', 'type "Luca" 450 430']
    if value == "Luca":
        invalid.append('type "450 430 Luca"')

    async def execute(*, action, **kwargs):
        await action("click 450 430")
        for line in invalid:
            result = await action(line)
            assert result["status"] == "blocked" and result["remaining"] == 1
        await action(f'type "{value}"')
        return "Done"

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, session):
            await send(ws, "input.text.append", text=f"Enter {value} in the field", visual_action_limit=2)
            await browser_step(ws, "click 57 41 left", 0)
            for index in range(len(invalid)):
                blocked = await until(ws, "visual.trace", phase="blocked", reason="invalid_text")
                if index == 0:
                    assert blocked["chars"] == 12
                assert "Luca" not in str(blocked)
            proposal = await until(ws, "visual.trace", phase="proposed")
            assert proposal["chars"] == len(value) and proposal["literal_in_request"] is True
            await browser_step(ws, f'type "{value}"', 1)
            await until(ws, "task.updated", state="done")
            assert [v for _, v, _ in session.acted] == ["click", "type"]

    asyncio.run(run())


@pytest.mark.parametrize("final_color,restored", [("white", True), ("red", False), ("blue", False)])
def test_agent_reports_restored_click_area_without_changing_the_action_budget(agent, final_color, restored):
    results = []

    async def execute(*, action, **kwargs):
        results.append(await action(CLICK))
        results.append(await action("click 250 500"))
        return "Checked"

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, _):
            await send(ws, "input.text.append", text="Perform both actions", visual_action_limit=4)
            await browser_step(ws, WIRE_CLICK, 0)
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            await ack(ws, cmd)
            await frame(ws, 19, 2.5, final_color, captured=2.5)
            await until(ws, "task.updated", state="done")
            assert [(r["restored"], r["remaining"]) for r in results] == [(False, 3), (restored, 2)]

    asyncio.run(run())


def test_blocked_duplicate_click_returns_latest_frame_and_stops(agent):
    received = asyncio.Event()
    retry = asyncio.Event()
    results = []

    async def execute(*, action, **kwargs):
        results.append(await action(CLICK))
        received.set()
        await retry.wait()
        results.append(await action(CLICK))
        return "Complete"

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, session):
            await send(ws, "input.text.append", text="Click the button", visual_action_limit=2)
            await browser_step(ws, WIRE_CLICK, 0)
            await asyncio.wait_for(received.wait(), 2)
            first_id = session.sent_cmd_id
            await frame(ws, 19, 2.0, "blue", captured=2.0)
            assert await session.ring.wait_for(lambda f: f.seq == 19, timeout=1)
            retry.set()
            await until(ws, "error", code="unverified")
            await until(ws, "task.updated", state="stopped")
            assert session.sent_cmd_id == first_id
            assert [(r["status"], r["remaining"], r["seq"]) for r in results] == [
                ("ok", 1, 18),
                ("blocked", 1, 19),
            ]
            assert results[0]["image"] != results[1]["image"] == session.ring.newest().b64()
            assert "already" in results[1]["message"].lower()

    asyncio.run(run())


def test_duplicate_blocks_stop_the_task_after_the_final_trace(agent, monkeypatch):
    monkeypatch.setenv("FREEFALL_DESKTOP_TRACE", "1")
    attempts = []

    async def execute(*, action, **kwargs):
        await action(CLICK)
        for i in range(8):
            await action("observe")
            attempts.append(i)
            await action(CLICK)
        return "Complete"

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, session):
            await send(ws, "input.text.append", text="Click the button", visual_action_limit=2)
            await browser_step(ws, WIRE_CLICK, 0)
            first_id = session.sent_cmd_id
            for _ in range(REFUSED_TURNS_LIMIT):
                await until(ws, "visual.trace", phase="blocked", reason="duplicate")
            error = await until(ws, "error", code="unverified")
            assert "aceeași acțiune" in error["message"]
            await until(ws, "task.updated", state="stopped")
            assert session.sent_cmd_id == first_id
            assert len(attempts) == REFUSED_TURNS_LIMIT

    asyncio.run(run())


def test_acknowledged_input_resets_duplicate_blocks(agent):
    async def execute(*, action, **kwargs):
        for line in (CLICK, "click 250 500"):
            await action(line)
            for _ in range(REFUSED_TURNS_LIMIT - 1):
                await action(line)
        await action("press tab")
        return "Complete"

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, _):
            await send(ws, "input.text.append", text="Click both buttons and press tab", visual_action_limit=3)
            await browser_step(ws, WIRE_CLICK, 0)
            await browser_step(ws, "click 32 48 left", 1)
            await browser_step(ws, "press tab", 2)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


async def _click(*, action, **kwargs):
    await action(CLICK)
    return "Button pressed"


def test_failed_ack_stops_before_another_tool(agent):
    results = []

    async def execute(*, action, **kwargs):
        results.append(await action(CLICK))
        await action("click 42 24")
        return "Complete"

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, session):
            await send(ws, "input.text.append", text="Click twice", visual_action_limit=2)
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            await ack(ws, cmd, ok=False)
            await frame(ws, 18, 1.5, "red", captured=1.5)
            await until(ws, "task.updated", state="stopped")
            assert not results and not session.pending
            agent.assert_awaited_once()

    asyncio.run(run())


def test_stop_cancels_pending_model_call(agent):
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def execute(**kwargs):
        started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, session):
            await send(ws, "input.text.append", text="press ctrl+t", visual_action_limit=1)
            await asyncio.wait_for(started.wait(), 2)
            await send(ws, "computer.input.nack", scope="user-input", cmd_ids=[])
            await until(ws, "task.updated", state="stopped")
            assert cancelled.is_set() and not session.pending

    asyncio.run(run())


def test_missing_runtime_stops_only_current_request(agent):
    agent.side_effect = FileNotFoundError("private path")

    async def run():
        async with desktop() as (ws, _):
            await send(ws, "input.text.append", text="press ctrl+t", visual_action_limit=1)
            error = await until(ws, "error")
            assert "private path" not in error["message"]
            await until(ws, "task.updated", state="stopped")
            await until(ws, "computer.label.updated", label="Listening")
            agent.assert_awaited_once()
            agent.side_effect = _click
            await send(ws, "input.text.append", text="Click the field", visual_action_limit=1)
            await browser_step(ws, WIRE_CLICK, 0)
            await until(ws, "task.updated", state="done")
            assert agent.await_count == 2

    asyncio.run(run())


@pytest.mark.parametrize("matched", [False, True])
def test_agent_summary_requires_client_verification(agent, matched):
    agent.side_effect = _click

    async def run():
        async with desktop() as (ws, _):
            await send(ws, "input.text.append", text="Click the button", visual_action_limit=1, visual_verify=True)
            await browser_step(ws, WIRE_CLICK, 0)
            req = await until(ws, "visual.verify")
            await frame(ws, 19, 2.0, "red", captured=2.0)
            await send(ws, "visual.verified", **req, matched=matched, frame_seq=19)
            if not matched:
                await until(ws, "error", code="unverified")
            await until(ws, "task.updated", state="done" if matched else "stopped")
            agent.assert_awaited_once()

    asyncio.run(run())


def test_native_shortcut_never_invokes_agent(peer, monkeypatch):
    monkeypatch.setenv("FREEFALL_HERMES", "0")

    async def run():
        async with desktop() as (ws, _):
            await send(ws, "input.text.append", text="press ctrl+t", visual_action_limit=1)
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            assert cmd["line"] == "press control+t"
            await ack(ws, cmd)
            await until(ws, "task.updated", state="done")
            peer.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("provider", "fields"),
    [
        (f"ollama:{MODEL}", {}),
        ("chatgpt:", {}),
        ("chatgpt:other", {"visual_action_limit": 1}),
        ("codex:", {"visual_action_limit": 1}),
        ("ollama:chatgpt:", {"visual_action_limit": 1}),
        ("ollama:other", {"visual_action_limit": 1}),
        ("openai:other", {"visual_action_limit": 1}),
    ],
)
def test_agent_requires_supported_profile_and_explicit_budget(agent, provider, fields):
    async def run():
        async with desktop() as (ws, session):
            session.cfg.provider = provider
            await send(ws, "input.text.append", text="press ctrl+t", **fields)
            await until(ws, "error")
            agent.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("refresh", [None, "observe", CLICK])
def test_agent_waits_for_capture_timestamp_and_rejects_changed_field(agent, refresh):
    received = asyncio.Event()
    proceed = asyncio.Event()
    results = []

    async def execute(*, action, **kwargs):
        results.append(await action(CLICK))
        received.set()
        await proceed.wait()
        if refresh:
            results.append(await action(refresh))
        await action('type "private"')
        return "Done"

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, session):
            await send(ws, "input.text.append", text="Fill field", visual_action_limit=2)
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            await ack(ws, cmd)
            # Pixels that arrive after acknowledgement but were captured before the click.
            await frame(ws, 18, 1.4, "white", captured=0.9, meta_delay=0.05)
            await frame(ws, 19, 1.5, "red", captured=1.5)
            await asyncio.wait_for(received.wait(), 2)
            assert results[0]["seq"] == 19
            await frame(ws, 20, 2.0, "blue", captured=2.0)
            assert await session.ring.wait_for(lambda f: f.seq == 20, timeout=1)
            proceed.set()
            await until(ws, "task.updated", state="stopped")
            if refresh:
                assert results[1]["seq"] == 20
            assert [verb for _, verb, _ in session.acted] == ["click"]

    asyncio.run(run())


def test_observation_zoom_and_unsupported_input_do_not_post(agent):
    results = []

    async def execute(*, action, **kwargs):
        for line in ("observe", "inspect 200 200 250 250", "hold alt", 'type "private"'):
            results.append(await action(line))
        return "Done"

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, session):
            await send(ws, "input.text.append", text="Inspect", visual_action_limit=1)
            await until(ws, "error", code="unverified")
            assert not session.acted
            assert [r["remaining"] for r in results] == [1, 1, 1, 1]
            assert results[1]["zoom"] != results[1]["image"]
            assert [r["status"] for r in results] == ["ok", "ok", "blocked", "blocked"]

    asyncio.run(run())


@pytest.mark.parametrize(
    "failure,hint",
    [(CodexAuthRequired(), "scripts/login-hermes-codex.sh"), (RuntimeError("private"), "Codex")],
)
def test_codex_errors_never_fall_back_to_native(agent, monkeypatch, failure, hint):
    monkeypatch.setattr("test_server.Config", lambda **kw: Config(**(kw | {"provider": "chatgpt:"})))
    agent.side_effect = failure

    async def run():
        async with client(**VISUAL) as (ws, session):
            assert session.warming is None
            await send(ws, "input.text.append", text="press ctrl+t", visual_action_limit=1)
            message = (await until(ws, "error"))["message"]
            assert hint in message and "Ollama" not in message and "private" not in message
            await until(ws, "task.updated", state="stopped")
            agent.assert_awaited_once()
            assert agent.await_args.kwargs["model"] == "chatgpt:"

    asyncio.run(run())


def test_hermes_codex_without_visual_consent_never_warms_or_plans(agent, monkeypatch):
    monkeypatch.setattr("test_server.Config", lambda **kw: Config(**(kw | {"provider": "chatgpt:"})))

    async def run():
        async with client(platform="linux") as (ws, session):
            assert session.warming is None
            await send(ws, "input.text.append", text="Describe this window")
            await until(ws, "error")
            agent.assert_not_awaited()

    asyncio.run(run())
