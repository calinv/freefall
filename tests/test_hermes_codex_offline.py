"""Set FREEFALL_HERMES_OFFLINE_TEST=1 after scripts/install-hermes.sh to run this test."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_hermes_codex_offline(tmp_path):
    import pytest

    if os.getenv("FREEFALL_HERMES_OFFLINE_TEST") != "1":
        pytest.skip("requires a local Hermes installation")
    python = Path(os.getenv("FREEFALL_HERMES_PYTHON", ROOT / ".scratch/hermes-venv/bin/python")).absolute()
    subprocess.run(
        [python, "-I", __file__],
        cwd=tmp_path,
        env={
            "HOME": str(tmp_path),
            "PYTHON_DOTENV_DISABLED": "1",
            "HERMES_HOME": str(tmp_path),
            "FREEFALL_HERMES_CODEX_HOME": str(tmp_path / "codex"),
        },
        check=True,
        timeout=45,
    )


def _offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.sendmsg"}:
        raise PermissionError("offline Hermes test")


def _exercise_worker():
    sys.addaudithook(_offline)
    import io
    import json
    from compression import zstd
    from types import SimpleNamespace
    from unittest.mock import patch

    import httpx

    sys.path.insert(0, str(ROOT / "src/freefall/server"))
    import hermes_runtime as worker

    from agent.runtime_scope import bind_profile_scope
    from agent.credential_pool import load_pool
    from hermes_cli.auth_commands import _add_credential
    from hermes_cli.codex_models import DEFAULT_CODEX_MODELS

    profile = Path(os.environ["FREEFALL_HERMES_CODEX_HOME"])
    profile.mkdir()
    login = dict(tokens=dict(access_token="fake-access", refresh_token="fake-refresh"))
    with (
        bind_profile_scope(profile, hydrate_secrets=False),
        patch("hermes_cli.auth_codex_browser.codex_oauth_login", return_value=login),
    ):
        _add_credential(SimpleNamespace(label="test"), "openai-codex", load_pool("openai-codex"), "oauth")

    endpoint = "https://chatgpt.com/backend-api/codex"
    requests = []

    def respond(request):
        requests.append(request)
        call = dict(
            type="function_call",
            id="fc_1",
            call_id="call_1",
            name="freefall",
            arguments=json.dumps(dict(state="ready", goal="open", line="click 10 20")),
        )
        final = dict(type="message", id="msg_1", role="assistant", content=[dict(type="output_text", text="Opened.")])
        item = call if len(requests) == 1 else final
        events = [
            dict(type="response.output_item.done", output_index=0, item=item),
            dict(
                type="response.completed", response=dict(id=f"resp_{len(requests)}", status="completed", output=[item])
            ),
        ]
        data = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=data)

    frame = dict(width=32, height=32)
    request = dict(type="run", task="Open", model="chatgpt:", limit=1, seq=1, image="YWJj", **frame)
    result = dict(type="result", remaining=0, status="ok", message="sent", seq=2, image="ZGVm", **frame)
    actions = []
    transport = httpx.MockTransport(respond)
    with (
        patch.object(httpx.HTTPTransport, "handle_request", transport.handle_request),
        patch.object(sys, "stdin", io.StringIO(json.dumps(result) + "\n")),
    ):
        answer = worker._run(request, lambda **action: actions.append(action))

    assert answer == "Opened."
    assert actions == [dict(type="action", line="click 10 20", goal="open")]
    assert len(requests) == 2
    for sent, screen in zip(requests, [request, result], strict=True):
        assert sent.url == endpoint + "/responses"
        body = json.loads(
            zstd.decompress(sent.content) if sent.headers.get("content-encoding") == "zstd" else sent.content
        )
        assert body["model"] == DEFAULT_CODEX_MODELS[0]
        assert body["parallel_tool_calls"] is False
        assert sent.headers["authorization"] == "Bearer fake-access"
        assert [tool["name"] for tool in body["tools"]] == ["freefall"]
        images = [
            part["image_url"]
            for msg in body["input"]
            if msg.get("role") == "user"
            for part in msg["content"]
            if isinstance(part, dict) and part["type"] == "input_image"
        ]
        assert images and images[-1] == "data:image/jpeg;base64," + screen["image"], body["input"]


if __name__ == "__main__":
    _exercise_worker()
