"""A repeated condition must account for the previous click in this session."""

import asyncio
from io import BytesIO

import pytest
from PIL import Image

from brain_host import as_brain_host
from freefall.providers.fake import FakeProvider
from freefall.server.session import HEADER
from test_conditional_input import DONE, MATCH, MUSIC, SETTING, finish
from test_interactive_agent import VISUAL, browser_step
from test_server import client, send, until
from test_settle_race import frame


@pytest.fixture
def model(monkeypatch):
    as_brain_host(monkeypatch, "linux")
    provider = FakeProvider()
    provider.intent_reader = lambda: FakeProvider(script='{"kind":"conditional"}')
    provider.commands_only = True
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: provider)
    return provider


async def pause_once(ws, session, model):
    session.cfg.provider = "ollama:fixture"
    model.scripts = ["click 24 24", DONE]
    await send(ws, "input.text.append", text=MUSIC, visual_action_limit=6)
    await browser_step(ws, "click 24 24", 0)  # white -> red
    await finish(ws, DONE, 18)
    await until(ws, "computer.label.updated", label="Listening")
    model.calls.clear()


@pytest.mark.parametrize(
    "repeat,changed_elsewhere",
    [
        (MUSIC + ".", False),
        (MUSIC.upper() + "!", False),
        ("Dacă se redă muzică, pune-o pe pauză.", False),
        (MUSIC + ".", True),
    ],
)
def test_repeat_cannot_click_elsewhere_when_control_still_shows_result(model, repeat, changed_elsewhere):
    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            await pause_once(ws, session, model)
            model.intent_reader = lambda: FakeProvider(script='{"kind":"general"}')
            if changed_elsewhere:
                screen = Image.new("RGB", (128, 96), "red")
                screen.paste("blue", (96, 64, 128, 96))
                buf = BytesIO()
                screen.save(buf, "JPEG")
                await ws.send(HEADER.pack(1, 2.5, 19) + buf.getvalue())
                await send(ws, "media.frame.meta", seq=19, display=7, captured=2.5)
            else:
                await frame(ws, 19, 2.5, "red", captured=2.5)
            model.scripts = ["click 55 24"]
            await send(ws, "input.text.append", text=repeat, visual_action_limit=6)
            # until rejects any intervening computer.commands.
            await until(ws, "error", code="unverified")
            await until(ws, "task.updated", state="stopped")

    asyncio.run(run())


def test_repeat_can_click_when_control_returns_to_original_state(model):
    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            await pause_once(ws, session, model)
            model.intent_reader = lambda: FakeProvider(script='{"kind":"general"}')
            await frame(ws, 19, 2.5, "white", captured=2.5)
            await send(ws, "input.text.append", text=MUSIC + ".", visual_action_limit=6)
            await browser_step(ws, "click 24 24", 2)
            await finish(ws, DONE, 20)

    asyncio.run(run())


@pytest.mark.parametrize("answer", ["enable", "unknown", "disable\nclick 24 24", ""])
def test_disagreement_with_blind_target_read_blocks_even_the_first_click(model, answer):
    model.commands_only = False
    model.scripts = [MATCH, "click 24 24"]
    reader = FakeProvider(script=[answer])
    model.target_reader = lambda: reader

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=SETTING, visual_action_limit=6)
            await until(ws, "error", code="unverified")
            await until(ws, "task.updated", state="stopped")
            assert not session.acted and not session.conditional_inputs
            (call,) = reader.calls
            assert call["images"] == 1
            assert all("disable" not in msg.content and SETTING not in msg.content for msg in call["messages"])

    asyncio.run(run())


def test_target_changed_while_inspecting_cannot_receive_input(model):
    model.commands_only = False
    model.scripts = [MATCH, "click 24 24"]

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"

            class Reader:
                async def stream(self, messages, *, images, max_tokens):
                    assert images[0].width == images[0].height == 384
                    await frame(ws, 18, 1.5, "red", captured=1.5)
                    assert await session.ring.wait_for(lambda f: f.seq == 18, 1)
                    yield "disable"

            model.target_reader = Reader
            await send(ws, "input.text.append", text=SETTING, visual_action_limit=6)
            await until(ws, "error", code="unverified")
            await until(ws, "task.updated", state="stopped")
            assert not session.acted and not session.conditional_inputs

    asyncio.run(run())


def test_declined_step_does_not_consume_the_next_request(model):
    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            model.scripts = ["click 24 24"]
            await send(ws, "input.text.append", text=MUSIC, visual_action_limit=6)
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            await send(
                ws,
                "computer.command.results",
                results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=False, error="visual action declined by the user")],
            )
            await until(ws, "task.updated", state="stopped")
            await until(ws, "computer.label.updated", label="Listening")
            assert not session.conditional_inputs
            model.calls.clear()
            await pause_once(ws, session, model)
            model.intent_reader = lambda: FakeProvider(script='{"kind":"general"}')

    asyncio.run(run())
