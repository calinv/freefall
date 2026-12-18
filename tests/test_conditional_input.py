"""Only single-action conditional requests limit input to one command."""

import asyncio
import json

import pytest

from brain_host import as_brain_host
from freefall.providers.fake import FakeProvider
from freefall.server.interactive import ConditionalAction, input_policy
from test_interactive_agent import VISUAL, browser_step
from test_server import ack, client, send, until
from test_settle_race import frame

MUSIC = "daca se reda muzica, pune-o pe pauza"
SETTING = "Dacă notificările sunt active, dezactivează-le"
SEQUENCE = "Dacă vezi Plus, apasă Plus apoi Minus"
DONE = 'done "Verified"'
MATCH = '{"visible":"disable","requested":"disable","relation":"same"}'
OPPOSITE = '{"visible":"enable","requested":"disable","relation":"opposite"}'


@pytest.fixture
def model(monkeypatch):
    as_brain_host(monkeypatch, "linux")
    provider = FakeProvider()
    provider.intent_reader = lambda: FakeProvider(script='{"kind":"conditional"}')
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: provider)
    return provider


def conditional_reader(actions):
    reader = FakeProvider(script=['{"kind":"conditional"}', json.dumps({"actions": actions})])
    reader.vendor = "ollama"
    return reader


def test_single_quoted_action_limits_input(model):
    model.intent_reader = lambda: conditional_reader(["dezactivează-le"])
    assert isinstance(asyncio.run(input_policy(model, SETTING, browser=True)), ConditionalAction)


def test_unrequested_classification_details_never_reach_the_scope_check(model):
    reader = conditional_reader(["dezactivează-le"])
    reader.scripts[0] = json.dumps(
        {"kind": "conditional", "condition": "invented", "actions": [{"action": "click 1 2"}, {"action": "click 3 4"}]}
    )
    model.intent_reader = lambda: reader
    assert isinstance(asyncio.run(input_policy(model, SETTING, browser=True)), ConditionalAction)
    assert len(reader.calls) == 2
    assert reader.calls[1]["messages"][1].content == SETTING
    assert all(call["images"] == 0 for call in reader.calls)


@pytest.mark.parametrize(
    "task,actions",
    [
        (SEQUENCE, ["apasă Plus", "Minus"]),
        ("Open settings, disable alerts if enabled, then save", ["Open settings", "disable alerts", "save"]),
    ],
)
def test_multiple_quoted_actions_allow_multiple_inputs(model, task, actions):
    model.intent_reader = lambda: conditional_reader(actions)
    assert asyncio.run(input_policy(model, task, browser=True)) is None


@pytest.mark.parametrize(
    "actions",
    [
        [],
        [""],
        [" "],
        "apasă Plus",
        ["apasă Plus", "Save"],
        ["apasă Plus", "Plus"],
        ["Minus", "apasă Plus"],
        ["apasă Plus", 2],
    ],
)
def test_invalid_action_quotes_rejected(model, actions):
    model.intent_reader = lambda: conditional_reader(actions)
    with pytest.raises(ValueError):
        asyncio.run(input_policy(model, SEQUENCE, browser=True))


async def finish(ws, line, seq):
    (cmd,) = (await until(ws, "computer.commands"))["cmds"]
    assert cmd["line"] == line and cmd["seq"] == seq
    await ack(ws, cmd)
    await until(ws, "task.updated", state="done")


def assert_read_only_after_input(model):
    assert len(model.calls) > 2
    assert model.calls[0]["images"] == 1
    assert "Read-only inspection" in model.calls[0]["messages"][0].content
    for call in model.calls[2:]:
        assert call["images"]
        assert "Read-only visual verification" in call["messages"][0].content


@pytest.mark.parametrize(
    "task,retry",
    [
        (MUSIC, "click 55 24"),
        (SETTING, "press space"),
        ("If the sidebar is hidden, show it", "click 63 48"),
    ],
)
def test_conditional_input_cannot_be_repeated_with_another_control(model, task, retry):
    model.scripts = [MATCH, "click 24 24", retry, DONE]

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=task, visual_action_limit=6)
            await browser_step(ws, "click 24 24", 0)
            await finish(ws, DONE, 18)
            assert len(model.calls) == 4
            assert_read_only_after_input(model)

    asyncio.run(run())


def test_failed_verification_stops_only_this_request(model):
    # The fake repeats its last proposal until the server stops the request.
    model.scripts = [MATCH, "click 24 24", "click 55 24"]

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=SETTING, visual_action_limit=6)
            await browser_step(ws, "click 24 24", 0)
            await until(ws, "error", code="unverified")
            await until(ws, "task.updated", state="stopped")
            assert len(model.calls) >= 3
            assert_read_only_after_input(model)

            await until(ws, "computer.label.updated", label="Listening")
            model.calls.clear()
            model.scripts = ["click 24 24", "click 55 24", DONE]
            model.intent_reader = lambda: FakeProvider(script='{"kind":"general"}')
            await send(ws, "input.text.append", text="Click Plus then Minus", visual_action_limit=6)
            await browser_step(ws, "click 24 24", 1)
            await browser_step(ws, "click 55 24", 2)
            await finish(ws, DONE, 20)

    asyncio.run(run())


@pytest.mark.parametrize("conditional", [False, True])
def test_explicit_sequence_can_still_click_two_controls(model, conditional):
    if conditional:
        model.intent_reader = lambda: conditional_reader(["apasă Plus", "Minus"])
    else:
        model.intent_reader = lambda: FakeProvider(script='{"kind":"general"}')
    model.scripts = ["click 24 24", "click 55 24", DONE]

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=SEQUENCE, visual_action_limit=6)
            await browser_step(ws, "click 24 24", 0)
            await browser_step(ws, "click 55 24", 1)
            await finish(ws, DONE, 19)

    asyncio.run(run())


@pytest.mark.parametrize("reply", ['done "Already disabled"', 'say "Which setting?"'])
def test_false_or_unclear_condition_needs_no_input(model, reply):
    model.scripts = [MATCH, reply]

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=SETTING, visual_action_limit=6)
            await finish(ws, reply, 17)
            assert not session.acted

    asyncio.run(run())


@pytest.mark.parametrize("proposal", ["double 24 24", "click 24 24 x2", "click 24 24 x3"])
def test_conditional_first_command_cannot_send_multiple_clicks(model, proposal):
    model.scripts = [MATCH, proposal]

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=SETTING, visual_action_limit=6)
            await until(ws, "task.updated", state="stopped")
            assert model.calls and not session.acted

    asyncio.run(run())


def test_opposite_action_already_available_skips_input(model, monkeypatch):
    monkeypatch.setenv("FREEFALL_HERMES", "1")
    model.scripts = [OPPOSITE, "click 24 24"]

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=SETTING, visual_action_limit=6)
            await until(ws, "task.updated", state="done")
            assert len(model.calls) == 1 and not session.acted

    asyncio.run(run())


@pytest.mark.parametrize(
    "reply",
    [
        "click 24 24",
        MATCH[:-1],
        MATCH.replace("same", "unknown"),
        MATCH.replace("disable", "unknown"),
        MATCH.replace("disable", "enable", 1),
        MATCH.replace("same", "opposite"),
        MATCH.replace("{", '{"visible":"enable",'),
        MATCH.replace("{", '{"command":"press space",'),
    ],
)
def test_ambiguous_inspection_prevents_all_input(model, reply):
    model.scripts = [reply, "click 24 24"]

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=SETTING, visual_action_limit=6)
            await until(ws, "error", code="unverified")
            await until(ws, "task.updated", state="stopped")
            assert len(model.calls) == 1 and not session.acted

    asyncio.run(run())


def test_unchanged_control_cannot_be_retried_or_reported_as_verified(model):
    model.scripts = [MATCH, "click 24 24", DONE]

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            session.cfg.app_response_timeout_s = 0.1
            await send(ws, "input.text.append", text=SETTING, visual_action_limit=6)
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            assert cmd["line"] == "click 24 24"
            await ack(ws, cmd)
            await frame(ws, 18, 1.5, "white", captured=1.5)
            await until(ws, "error", code="unverified")
            await until(ws, "task.updated", state="stopped")
            assert len(model.calls) == 2

    asyncio.run(run())


def test_command_only_planner_has_the_same_input_limit(model):
    model.commands_only = True
    model.scripts = ["click 24 24\nclick 55 24", "press space", DONE]

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=MUSIC, visual_action_limit=6)
            await browser_step(ws, "click 24 24", 0)
            await finish(ws, DONE, 18)
            assert len(model.calls) == 3
            assert "Read-only visual verification" in model.calls[1]["messages"][0].content

    asyncio.run(run())
