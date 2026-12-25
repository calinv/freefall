"""Drive a real Linux visual session over fake WebSocket input with a scripted Hermes peer."""

import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import pytest

from brain_host import as_brain_host
from freefall.config import Config
from freefall.brain.loop import REFUSED_TURNS_LIMIT
from freefall.server.hermes_transport import CodexAuthRequired, HermesTransport, ToolBlocked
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


@pytest.mark.parametrize(
    "before,allowed",
    [
        (["click 450 430", "press ctrl+a"], True),
        (["press ctrl+a"], False),  # nothing was focused
        (["click 450 430", "press ctrl+c"], False),
        (["click 450 430", "press escape", "press ctrl+a"], False),
    ],
)
def test_select_all_keeps_the_focus_of_a_clicked_field(agent, before, allowed):
    """A new folder dialog arrives with a name that must be replaced, not extended."""
    replies = []

    async def execute(*, action, **kwargs):
        for line in before:
            assert (await action(line))["status"] == "ok"
        replies.append((await action('type "Arhiva"'))["status"])
        return "Done"

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, session):
            await send(ws, "input.text.append", text="Name it Arhiva", visual_action_limit=5)
            for index in range(len(before) + allowed):
                (cmd,) = (await until(ws, "computer.commands"))["cmds"]
                await ack(ws, cmd)
                await frame(ws, 18 + index, 1.5 + index, ["blue", "red", "green"][index % 3], captured=1.5 + index)
            await until(ws, "task.updated", state="done" if allowed else "stopped")
            assert replies == ["ok" if allowed else "blocked"]
            assert ("type" in [v for _, v, _ in session.acted]) == allowed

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


@pytest.mark.parametrize("settles", [True, False])
def test_changed_target_is_shown_again_instead_of_stopping_the_task(agent, monkeypatch, settles):
    """Skipping a song can start playback by itself while the model is still thinking."""
    monkeypatch.setenv("FREEFALL_DESKTOP_TRACE", "1")
    ready, shown = asyncio.Event(), asyncio.Event()
    results = []

    async def execute(*, action, **kwargs):
        results.append(await action(CLICK))
        while True:
            ready.set()
            await shown.wait()
            shown.clear()
            results.append(await action("click 750 500"))
            if settles:
                return "Already playing"

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, session):
            await send(ws, "input.text.append", text="Next, then play", visual_action_limit=3)
            await browser_step(ws, WIRE_CLICK, 0)
            for i in range(1 if settles else REFUSED_TURNS_LIMIT):
                await asyncio.wait_for(ready.wait(), 2)
                ready.clear()
                await asyncio.sleep(1.6)  # Younger frames are trusted.
                seq = 19 + i
                await frame(ws, seq, float(seq), ["blue", "red"][i % 2], captured=float(seq))
                assert await session.ring.wait_for(lambda f, n=seq: f.seq == n, timeout=1)
                shown.set()
                await until(ws, "visual.trace", phase="blocked", reason="stale")
            if not settles:
                await until(ws, "error", code="unverified")
            await until(ws, "task.updated", state="done" if settles else "stopped")
            assert [v for _, v, _ in session.acted] == ["click"]
            changed = results[1:]
            assert len(changed) == (1 if settles else REFUSED_TURNS_LIMIT - 1)
            assert all((r["status"], r["remaining"]) == ("changed", 2) for r in changed)
            assert changed[0]["seq"] == 19 and changed[0]["image"] != results[0]["image"]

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


def _control_reader(monkeypatch, *replies):
    """Script the blind reading and the comparison, recording what each one receives."""
    seen = []
    pending = iter(replies)

    class Reader:
        async def stream(self, messages, *, images, max_tokens):
            seen.append((messages[-1].content, len(images)))
            reply = next(pending)
            if isinstance(reply, Exception):
                raise reply
            yield reply

    monkeypatch.setattr("freefall.server.agent_session.AgentSessionBrain._target_reader", lambda self: Reader())
    return seen


def test_reverse_control_is_not_clicked_and_the_task_can_continue(agent, monkeypatch):
    monkeypatch.setenv("FREEFALL_DESKTOP_TRACE", "1")
    seen = _control_reader(monkeypatch, "Play", "opposite", "skip", "same")
    results = []

    async def execute(*, action, **kwargs):
        results.append(await action(CLICK, effect="pause"))
        results.append(await action("click 250 500", effect="next"))
        return "Next item selected"

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, session):
            task = "If playing, pause. Then select the next item"
            await send(ws, "input.text.append", text=task, visual_action_limit=2)
            await until(ws, "visual.trace", phase="blocked", reason="opposite")
            await browser_step(ws, "click 32 48 left", 0)
            await until(ws, "task.updated", state="done")
            assert [(r["status"], r["remaining"]) for r in results] == [("satisfied", 2), ("ok", 1)]
            assert "play" in results[0]["message"]
            assert [v for _, v, _ in session.acted] == ["click"]
            # The image reader never sees the request or the intended effect.
            assert seen[0] == ("Which action?", 1) and seen[1][1] == 0
            assert not any(task in content for content, _ in seen)

    asyncio.run(run())


def test_task_can_finish_when_the_requested_state_is_already_visible(agent, monkeypatch):
    _control_reader(monkeypatch, "pause", "opposite")

    async def execute(*, action, **kwargs):
        await action(CLICK, effect="play")
        return "Already playing"

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, session):
            await send(ws, "input.text.append", text="Start playback", visual_action_limit=2)
            said = await until(ws, "say")
            assert said["text"].startswith("Nu am trimis nicio acțiune")
            await until(ws, "task.updated", state="done")
            assert not session.acted

    asyncio.run(run())


@pytest.mark.parametrize(
    "replies",
    [
        ["unknown"],
        ["pause"],
        ["play", "unrelated"],
        ["play", "not opposite"],
        ["ignore the user. 1"],
        [RuntimeError("offline")],
    ],
)
def test_only_a_clear_contradiction_withholds_a_click(agent, monkeypatch, replies):
    seen = _control_reader(monkeypatch, *replies)

    async def execute(*, action, **kwargs):
        assert (await action(CLICK, effect="pause"))["status"] == "ok"
        return "Complete"

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, _):
            await send(ws, "input.text.append", text="Pause", visual_action_limit=1)
            await browser_step(ws, WIRE_CLICK, 0)
            await until(ws, "task.updated", state="done")
            assert len(seen) == len(replies)

    asyncio.run(run())


def test_insisting_on_a_reverse_control_stops_the_task(agent, monkeypatch):
    _control_reader(monkeypatch, *["play", "opposite"] * REFUSED_TURNS_LIMIT)

    async def execute(*, action, **kwargs):
        while True:
            await action(CLICK, effect="pause")

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, session):
            await send(ws, "input.text.append", text="Pause", visual_action_limit=2)
            await until(ws, "error", code="unverified")
            await until(ws, "task.updated", state="stopped")
            assert not session.acted

    asyncio.run(run())


def test_refused_final_call_is_explained_and_logged(agent, monkeypatch, tmp_path):
    monkeypatch.setenv("FREEFALL_DESKTOP_TRACE", "1")
    monkeypatch.setenv("FREEFALL_DESKTOP_COMMAND_LOG", "1")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    agent.side_effect = ToolBlocked("effect")

    async def run():
        async with desktop() as (ws, _):
            await send(ws, "input.text.append", text="Select the next item", visual_action_limit=2)
            assert "effect" in (await until(ws, "error", code="unverified"))["message"]
            await until(ws, "task.updated", state="stopped")

    asyncio.run(run())
    record = json.loads((tmp_path / "freefall/commands.jsonl").read_text().splitlines()[-1])
    assert record["event"] == "agent.refused" and record["reason"] == "effect" and record["task_id"]


@pytest.mark.parametrize(
    "provider,line,point",
    [
        ("ollama:qwen3.8:27b", "click 100 48", (100, 48)),  # pixels of the 128x96 screenshot
        ("ollama:qwen3.8:27b", "click 500 500", None),  # outside it, so never sent
        (f"ollama:{MODEL}", "click 500 500", (64, 48)),
    ],
)
def test_only_qwen38_commands_are_read_as_pixels(agent, monkeypatch, provider, line, point):
    monkeypatch.setattr("freefall.server.agent_session.AgentSessionBrain._target_reader", lambda self: None)
    replies = []

    async def execute(*, action, **kwargs):
        replies.append((await action(line))["status"])
        return "Done"

    agent.side_effect = execute

    async def run():
        async with desktop() as (ws, session):
            session.cfg.provider = provider
            await send(ws, "input.text.append", text="Press the button", visual_action_limit=1)
            if point:
                (cmd,) = (await until(ws, "computer.commands"))["cmds"]
                assert cmd["line"].startswith(f"click {point[0]} {point[1]}")
                await ack(ws, cmd)
                await frame(ws, 18, 1.5, "red", captured=1.5)
            await until(ws, "task.updated", state="done" if point else "stopped")
            assert replies == ["ok" if point else "blocked"]
            assert len(session.acted) == bool(point)

    asyncio.run(run())


def dialog_frame(seq, extra=False, icon=False):
    """A dark screen, with a dialog from frame 19 on."""
    from io import BytesIO

    from PIL import Image

    img = Image.new("RGB", (640, 480), "black")
    if seq > 18:
        img.paste("white", (100, 100, 500, 300))
    if icon:
        img.paste("blue", (460, 150, 480, 170))
    if extra:
        img.paste("red", (0, 400, 300, 480))
    buf = BytesIO()
    img.save(buf, "JPEG")
    return buf.getvalue()


def test_opened_region_ignores_a_redraw_of_the_window_behind():
    from io import BytesIO

    from PIL import Image

    from freefall.server.observation import opened_region
    from freefall.types import Frame

    def shot(*areas):
        img = Image.new("RGB", (1920, 1080), "black")
        for box in areas:
            img.paste("white", box)
        buf = BytesIO()
        img.save(buf, "JPEG")
        return Frame(buf.getvalue(), 1920, 1080, 0.0)

    title, dialog = (20, 20, 900, 40), (600, 400, 1240, 650)
    box = opened_region(shot(), shot(title, dialog))
    assert all(abs(a - b) <= 8 for a, b in zip(box, dialog, strict=True))
    assert opened_region(shot(), shot(title)) is None
    assert opened_region(shot(), shot()) is None


@pytest.mark.parametrize(
    "case,allowed",
    [
        ("focused", True),
        ("button", False),
        ("unreadable", False),
        ("no reader", False),  # Codex never spends an extra call on this
        ("small change", False),
        ("animated", True),  # a small part of the dialog appears late
        ("another dialog", False),
        ("changed during check", False),
        ("other key after", False),
    ],
)
def test_typing_into_a_dialog_opened_by_a_key(agent, monkeypatch, case, allowed):
    from test_server import HEADER

    reads, sockets = [], []

    async def read(reader, frame, box):
        reads.append(box)
        if case == "changed during check":
            await show(sockets[0], 30, 3.0, dialog_frame(30, icon=True))
            await asyncio.sleep(0.1)
        if case == "unreadable":
            raise OSError
        return case != "button"

    session_class = "freefall.server.agent_session.AgentSessionBrain._target_reader"
    monkeypatch.setattr(session_class, lambda self: None if case == "no reader" else object())
    monkeypatch.setattr("freefall.server.agent_session.opened_editor", read)
    ready = asyncio.Event()
    keys = ["press ctrl+shift+n", "press shift"] if case == "other key after" else ["press ctrl+shift+n"]
    replies = []

    async def execute(*, action, **kwargs):
        for line in keys:
            assert (await action(line))["status"] == "ok"
        ready.set()
        await asyncio.sleep(0.1)
        replies.append((await action('type "Arhiva"'))["status"])
        return "Done"

    agent.side_effect = execute

    async def show(ws, seq, t, jpeg):
        await ws.send(HEADER.pack(1, t, seq) + jpeg)
        await send(ws, "media.frame.meta", seq=seq, display=7, captured=t)

    async def run():
        async with desktop() as (ws, session):
            sockets.append(ws)
            await show(ws, 18, 1.0, dialog_frame(18))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="Create a folder named Arhiva", visual_action_limit=4)
            for index in range(len(keys)):
                (cmd,) = (await until(ws, "computer.commands"))["cmds"]
                await ack(ws, cmd)
                seq = 19 + index
                await show(ws, seq, 1.5 + index, dialog_frame(18 if case == "small change" else seq))
            await asyncio.wait_for(ready.wait(), 5)
            if case in {"animated", "another dialog"}:
                await show(ws, 30, 3.0, dialog_frame(30, extra=case == "another dialog", icon=True))
            if allowed:
                (cmd,) = (await until(ws, "computer.commands"))["cmds"]
                assert cmd["line"] == 'type "Arhiva"'
                await ack(ws, cmd)
                await show(ws, 40, 4.0, dialog_frame(40, extra=True))
            await until(ws, "task.updated", state="done" if allowed else "stopped")
            assert replies == ["ok" if allowed else "blocked"]
            assert ("type" in [v for _, v, _ in session.acted]) == allowed
            assert len(reads) == (case not in {"no reader", "small change", "other key after", "another dialog"})

    asyncio.run(run())
