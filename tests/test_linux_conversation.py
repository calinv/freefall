"""Exercise the Linux wrapper without AT-SPI, a model or a microphone."""

import io
import sys
from unittest.mock import MagicMock, Mock, call

import pytest

from clients.linux.scripts import voice


@pytest.fixture
def client(monkeypatch):
    process = MagicMock(returncode=0)
    process.__enter__.return_value = process
    process.stdout = io.StringIO("ready\n" * 8)
    process.poll.return_value = None
    launcher = Mock(return_value=process)
    monkeypatch.setattr(voice.subprocess, "Popen", launcher)
    monkeypatch.setattr(voice, "transcribe", Mock(side_effect=AssertionError("unexpected speech")))
    monkeypatch.setattr("builtins.input", Mock(side_effect=AssertionError("unexpected prompt")))
    return launcher


def run(*flags):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "argv", ["voice.py", *flags])
        voice.main()


def sent(client):
    return "".join(args[0] for args, _ in client.return_value.stdin.write.call_args_list)


def test_typed_batch_uses_one_private_client(client):
    task = "Scrie Maria în câmpul Nume."
    run("--app", "pid:123", "--text", task, "--text", "Acum  apasă Plus!")
    client.assert_called_once()
    cmd = client.call_args.args[0]
    assert cmd[1] == "--interactive"
    assert cmd[-6:] == ["--max-actions", "1", "--mode", "background", "--private", "pid:123"]
    assert "--yes" not in cmd
    assert sent(client) == f"{task}\nAcum  apasă Plus!\n"
    assert client.return_value.stdout.tell() == 3 * len("ready\n")


def test_checks_and_action_limit(client):
    run("--app", "Firefox", "--max-actions", "12", "--text", "Adună", "--expect", "Total 2", "--expect", "Gata")
    assert client.call_args.args[0][-5] == "12"
    assert sent(client) == "Adună verifică «Total 2» verifică «Gata»\n"


def test_audio_does_not_prompt(client, monkeypatch):
    speech = Mock(return_value="Apasă Plus.")
    monkeypatch.setattr(voice, "transcribe", speech)
    run("--app", "Firefox", "--audio", "test.wav", "--expect", "1")
    speech.assert_called_once_with("test.wav")
    assert sent(client) == "Apasă Plus. verifică «1»\n"


def test_prompt_can_type_correct_cancel_or_accept(client, monkeypatch):
    speech = Mock(side_effect=["Plus", "Minus", "Mai mult"])
    monkeypatch.setattr(voice, "transcribe", speech)
    monkeypatch.setattr("builtins.input", Mock(side_effect=["Salut", "", "Corect", "", "-", "", "", EOFError]))
    with pytest.raises(EOFError):
        run("--fake", "--port", "1234")
    cmd = client.call_args.args[0]
    assert cmd[-3:] == ["--mode", "dry-run", "--fake"]
    assert "ws://127.0.0.1:1234/v1/session" in cmd
    assert speech.call_args_list == [call(), call(), call()]
    assert sent(client) == "Salut\nCorect\nMai mult\n"
    client.return_value.stdin.close.assert_called_once()


@pytest.mark.parametrize(
    "flags",
    [
        ["--text", "a\nb"],
        ["--text", "  "],
        ["--text", "a", "--audio", "b"],
        ["--max-actions", "1"],
        ["--app", "x", "--max-actions", "0"],
        ["--app", "x", "--max-actions", "13"],
        ["--app", "x", "--fake"],
        ["--expect", "ok", "--text", "a"],
        ["--app", "x", "--expect", "ok"],
        ["--app", "x", "--text", "a", "--expect", "a", "--expect", "b"],
        ["--app", "x", "--text", "a", "--expect", "x" * 161],
        ["--app", "x", "--expect", "ok", "--audio", "a", "--audio", "b"],
        *[["--app", "x", "--text", "a", "--expect", bad] for bad in [" ", "a»", "«b", "a\r", "x\ny", "a\u2028b"]],
    ],
)
def test_invalid_before_launch(client, flags):
    with pytest.raises(SystemExit) as exc:
        run(*flags)
    assert exc.value.code == 2
    client.assert_not_called()


def test_no_further_commands_after_disconnect(client):
    client.return_value.stdout = io.StringIO("ready\n")
    with pytest.raises(SystemExit):
        run("--text", "a", "--text", "b")
    assert sent(client) == "a\n"


def test_batch_propagates_stopped_status(client):
    client.return_value.returncode = 3
    with pytest.raises(SystemExit) as exc:
        run("--text", "Stop")
    assert exc.value.code == 3


@pytest.mark.parametrize("source", ["--text", "--audio"])
def test_stopped_batch_does_not_send_next_task(client, monkeypatch, source):
    client.return_value.stdout = io.StringIO("ready\nstopped\nready\n")
    monkeypatch.setattr(voice, "transcribe", lambda path: path)
    with pytest.raises(SystemExit, match="Comanda s-a oprit"):
        run(source, "a", source, "b")
    assert sent(client) == "a\n"


def test_recover_after_stopped_manual_task(client, monkeypatch):
    client.return_value.stdout = io.StringIO("ready\nstopped\nready\nready\n")
    monkeypatch.setattr("builtins.input", Mock(side_effect=["a", "b", EOFError]))
    with pytest.raises(EOFError):
        run("--app", "Firefox")
    assert sent(client) == "a\nb\n"
