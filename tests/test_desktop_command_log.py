"""Private desktop history, isolated from the real user's state."""

import asyncio
import json
import stat
from datetime import datetime, timezone

import pytest

from brain_host import as_brain_host
from freefall.providers.fake import FakeProvider
from freefall.server import command_log
from test_interactive_agent import VISUAL
from test_server import ack, client, send, until


@pytest.fixture
def history(monkeypatch, tmp_path):
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("FREEFALL_DESKTOP_TRACE", "1")
    monkeypatch.setenv("FREEFALL_DESKTOP_COMMAND_LOG", "1")
    return tmp_path / "state/freefall/commands.jsonl"


def record(text):
    command_log.log_command(
        session_id="s_test", task_id=1, provider="fixture", visual_action_limit=2, visual_browser=False, text=text
    )


@pytest.mark.parametrize("text", ["Apasă Ctrl+T", "Click the blue button"])
def test_accepted_visual_command(history, monkeypatch, text):
    planner = FakeProvider(script=['done "private model reply"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client(**VISUAL) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=text, visual_action_limit=3, visual_browser=True)
            (command,) = (await until(ws, "computer.commands"))["cmds"]
            await ack(ws, command)
            task = await until(ws, "task.updated", state="done")
            entry = json.loads(history.read_text())
            assert datetime.fromisoformat(entry.pop("timestamp")).tzinfo == timezone.utc
            assert entry == dict(
                session_id=session.id,
                task_id=task["task_id"],
                provider="ollama:fixture",
                visual_action_limit=3,
                visual_browser=True,
                text=text,
            )

    asyncio.run(run())
    assert stat.S_IMODE(history.stat().st_mode) == 0o600
    assert stat.S_IMODE(history.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize("flag", ["FREEFALL_DESKTOP_TRACE", "FREEFALL_DESKTOP_COMMAND_LOG"])
def test_both_flags_required(history, monkeypatch, flag):
    monkeypatch.delenv(flag)
    record("test")
    assert not history.exists()


def test_command_survives_declined_confirmation(history):
    async def run():
        async with client(**VISUAL) as (ws, _):
            await send(ws, "input.text.append", text="press ctrl+w", visual_action_limit=2)
            confirmation = await until(ws, "confirm.request")
            await send(ws, "confirm.reply", confirm_id=confirmation["confirm_id"], approved=False)
            await until(ws, "task.updated", state="stopped")
            assert json.loads(history.read_text())["text"] == "press ctrl+w"

    asyncio.run(run())


def test_excludes_invalid_and_nonvisual(history):
    async def run():
        async with client(**VISUAL) as (ws, _):
            await send(ws, "input.text.append", text="invalid", visual_action_limit=13)
            await until(ws, "error")
            await send(ws, "input.text.append", text="press ctrl+t")
            (command,) = (await until(ws, "computer.commands"))["cmds"]
            await ack(ws, command)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())
    assert not history.exists()


@pytest.mark.parametrize("marker", ["Password", "API key", "parola", "parolă", "token", "PIN", "type", "Scrie"])
def test_sensitive_commands_hidden(history, marker):
    record(f'Please {marker} "private value"')
    assert json.loads(history.read_text())["text"] == "[redacted]"


@pytest.mark.parametrize("text", ['scrie textul "abc"', 'type #123 "abc"', "type abc", "scrie abc"])
def test_direct_typing_hidden(history, text):
    record(text)
    assert json.loads(history.read_text())["text"] == "[redacted]"


def test_refuses_shared_writable_directory_without_changing_permissions(history):
    history.parent.mkdir(parents=True)
    history.parent.chmod(0o775)
    record("test")
    assert not history.exists()
    assert stat.S_IMODE(history.parent.stat().st_mode) == 0o775


def test_redacts_credentials_and_preserves_line_boundaries(history):
    record("open https://user:private@example.org/\nnext")
    assert "private" not in history.read_text()
    assert len(history.read_text().splitlines()) == 1


def test_rotates_one_backup(history, monkeypatch):
    record("first")
    monkeypatch.setattr(command_log, "_MAX_BYTES", history.stat().st_size + 10)
    record("second")
    record("third")
    assert json.loads(history.read_text())["text"] == "third"
    assert json.loads(history.with_name("commands.jsonl.1").read_text())["text"] == "second"
    assert len(list(history.parent.iterdir())) == 2


def test_oversized_record_preserves_history(history, monkeypatch, capsys):
    record("first")
    original = history.read_bytes()
    monkeypatch.setattr(command_log, "_MAX_BYTES", len(original) + 10)
    record("private command " * 100)
    assert history.read_bytes() == original
    assert not history.with_name("commands.jsonl.1").exists()
    warning = capsys.readouterr().err
    assert "could not write" in warning and "private command" not in warning


@pytest.mark.parametrize("directory", [True, False])
def test_symlink_failure_is_private_and_nonfatal(history, tmp_path, capsys, directory):
    if directory:
        history.parent.parent.mkdir()
        history.parent.symlink_to(tmp_path)
    else:
        history.parent.mkdir(parents=True)
        history.symlink_to(tmp_path / history.name)
    record("private command")
    assert not (tmp_path / history.name).exists()
    warning = capsys.readouterr().err
    assert "could not write" in warning and "private command" not in warning


@pytest.mark.parametrize("text,selected", [("Deschide browserul", 2), ("arata-mi fereastra firefox", 1)])
def test_brain_resolves_pinned_browser_and_logs_original_request_only(history, text, selected):
    async def run():
        async with client(**VISUAL) as (ws, session):
            request = dict(
                request_id="q1",
                text=text,
                apps=["google-chrome", "spotify", "firefox"],
                selected=selected,
                default_browser="google-chrome",
            )
            await send(ws, "visual.resolve", **request)
            result = await until(ws, "visual.resolved", request_id="q1")
            assert result == {"action": "focus", "index": 2, "request_id": "q1"}
            assert session.job is None and not session.acted
            entry = json.loads(history.read_text())
            assert entry["text"] == request["text"] and entry["action"] == "focus"
            assert entry["session_id"] == session.id and "spotify" not in history.read_text()
            await send(ws, "visual.resolve", **(request | {"selected": 3}))
            await until(ws, "error", code="bad_event")
            assert len(history.read_text().splitlines()) == 1

    asyncio.run(run())


def test_resolution_requires_authenticated_visual_drive(history):
    async def run():
        async with client(mode="dry-run", platform="linux") as (ws, _):
            await send(ws, "visual.resolve", request_id="q2", text="Deschide browserul", apps=["firefox"])
            await until(ws, "error", code="bad_event")

    asyncio.run(run())
    assert not history.exists()
