"""Exercise the subprocess boundary without installing Hermes or contacting Ollama."""

import io
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from freefall.server import hermes_runtime as worker


@pytest.mark.parametrize(
    "extra,status",
    [
        (None, None),
        ("click 20 20", None),
        ('type "text"', None),
        ("click 10 20", "blocked"),
        ("click 10 20", "satisfied"),
        ("click 10 20", "changed"),
    ],
)
def test_desktop_tool_and_screen_history(monkeypatch, extra, status):
    registry = Mock()
    registry.get_definitions.return_value = [{"function": {"name": "freefall"}}]
    monkeypatch.setitem(sys.modules, "tools.registry", SimpleNamespace(registry=registry))
    send = Mock()
    close = Mock()

    class Agent:
        def __init__(self, **options):
            assert options["enabled_toolsets"] == []
            assert options["skip_context_files"] and options["skip_memory"] and options["skip_background_review"]
            self.tools = []

        def _execute_tool_calls(self, assistant, messages, task_id, count):
            handler = registry.register.call_args.args[3]
            messages.append({"role": "tool", "content": handler(assistant.args)})

        def run_conversation(self, content, system_message):
            assert self.valid_tool_names == {"freefall"}
            messages = [{"role": "user", "content": content}]

            def tool(name, state="visible", goal="requested change", **args):
                calls = [SimpleNamespace(function=SimpleNamespace(name=name))]
                args.update(state=state, goal=goal)
                self._execute_tool_calls(SimpleNamespace(tool_calls=calls, args=args), messages, "task")

            with pytest.raises(ValueError):
                tool("terminal", command="pwd")
            tool("freefall", line="click 10 20", state=" ")
            tool("freefall", line="click 10 20", goal=None)
            tool("freefall", line='- type "text"')
            tool("freefall", line='type "text"', focused="true")
            handler = registry.register.call_args.args[3]
            # The model must learn that nothing ran and which argument is missing.
            refused = handler(dict(state="visible", line="press ctrl+n"))
            assert refused.startswith("Not sent. Missing argument: goal.")
            args = dict(state="visible", goal="enter value", text="Luca")
            assert "Nothing typed" in handler(dict(args, line="type 450 430", focused=True))
            assert "Blocked" in handler(dict(args, line="type", focused=False))
            tool("freefall", line="click 10 20\nclick 30 40")
            for effect in (None, " ", "open the menu then select next item", "open, close", "bad\nverb"):
                args = dict(state="visible", goal="open", line="click 10 20", effect=effect)
                assert "not sent" in handler(args)
            send.assert_not_called()
            tool("freefall", line="inspect 10 20 30 40", plan=["Inspect", "Fill field"])
            assert messages[-1]["content"][-1]["image_url"]["url"].endswith(",detail")
            tool("freefall", line="click 10 20", plan=["bad\ncaption"], effect=" focus ")
            assert messages[-1]["content"][-1]["image_url"]["url"].endswith(",focused")
            tool("freefall", line="type", text="text", focused=True)
            assert "task" in messages[0]["content"]
            assert "base64,detail" not in str(messages)
            assert "base64,focused" not in str(messages)
            assert "after typing" in messages[-1]["content"][0]["text"]
            assert messages[-1]["content"][-1]["image_url"]["url"].endswith(",typed")
            if extra:
                tool("freefall", line=extra, effect="focus")
                if extra == "click 10 20":
                    assert messages[-1]["content"][-1]["image_url"]["url"].endswith(",updated")
                    assert str(messages).count("data:image/") == 1
                    assert "task" in messages[0]["content"]
            return {"completed": True, "final_response": "OK"}

        def close(self):
            close()

    monkeypatch.setitem(sys.modules, "run_agent", SimpleNamespace(AIAgent=Agent))
    frame = dict(width=960, height=540)
    results = [
        dict(image="inspected", zoom="detail", remaining=2),
        dict(image="focused", remaining=1),
        dict(image="typed", remaining=0),
    ]
    replies = [dict(type="result", status="ok", message="ok", seq=i, **frame, **r) for i, r in enumerate(results, 1)]
    retry = extra == "click 10 20"
    if retry:
        replies[-1]["remaining"] = 1
        replies.append(
            dict(type="result", status=status, message="not sent", seq=4, remaining=1, image="updated", **frame)
        )
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(map(json.dumps, replies))))
    request = dict(
        type="run", task="task", model="qwen3-vl:8b-instruct", image="initial", seq=0, limit=3 if retry else 2, **frame
    )
    if extra and status not in {"satisfied", "changed"}:
        with pytest.raises(worker._Blocked) as blocked:
            worker._run(request, send)
        # Exhausted actions are refused here. A block by the parent has no local code.
        assert blocked.value.args == (None if status else "limit",)
    else:
        assert worker._run(request, send) == "OK"
    expected = [
        call(type="action", line="inspect 10 20 30 40", goal="requested change", plan=["Inspect", "Fill field"]),
        call(type="action", line="click 10 20", goal="requested change", effect="focus"),
        call(type="action", line='type "text"', goal="requested change"),
    ]
    if retry:
        expected.append(call(type="action", line=extra, goal="requested change", effect="focus"))
    assert send.call_args_list == expected
    close.assert_called_once_with()


def test_only_local_ollama_allowed():
    worker._local_only("socket.connect", (None, ("127.0.0.1", 11434)))
    with pytest.raises(PermissionError):
        worker._local_only("socket.connect", (None, ("127.0.0.1", 80)))
    with pytest.raises(PermissionError):
        worker._local_only("socket.getaddrinfo", ("example.org",))


def test_codex_socket_filter_only_accepts_resolved_https_endpoints(monkeypatch):
    address = ("192.0.2.1", 443)
    lookup = Mock(return_value=[(0, 0, 0, "", address)])
    monkeypatch.setattr(worker.socket, "getaddrinfo", lookup)
    network = worker._CodexNetwork()
    with pytest.raises(PermissionError):
        network.audit("socket.connect", (None, address))
    for endpoint in [("chatgpt.com.example.org", 443), ("auth.openai.com", 80), ("127.0.0.1", 11434)]:
        with pytest.raises(PermissionError):
            network.resolve(*endpoint)
    lookup.assert_not_called()
    for host in ("auth.openai.com", b"chatgpt.com"):
        network.resolve(host, 443)
        network.audit("socket.connect", (None, address))
    with pytest.raises(PermissionError):
        network.audit("socket.connect", (None, ("192.0.2.1", 80)))
    with pytest.raises(PermissionError):
        network.audit("socket.connect", (None, ("192.0.2.2", 443)))


@pytest.mark.parametrize("cloud_worker", [True, False])
def test_worker_rejects_mismatched_model_before_login(monkeypatch, tmp_path, cloud_worker):
    monkeypatch.setitem(sys.modules, "run_agent", SimpleNamespace(AIAgent=Mock()))
    monkeypatch.setitem(sys.modules, "tools.registry", SimpleNamespace(registry=Mock()))
    options = Mock(side_effect=AssertionError("unexpected sign-in"))
    monkeypatch.setattr(worker, "_codex_options", options)
    if cloud_worker:
        monkeypatch.setenv("FREEFALL_HERMES_CODEX_HOME", str(tmp_path))
    else:
        monkeypatch.delenv("FREEFALL_HERMES_CODEX_HOME", raising=False)
    request = dict(type="run", model="qwen3-vl:8b-instruct" if cloud_worker else "chatgpt:", limit=1)
    with pytest.raises(ValueError):
        worker._run(request, Mock())
    options.assert_not_called()


def test_only_qwen38_is_asked_for_pixels():
    from freefall.server.hermes_transport import HERMES_MODELS, PIXEL_MODELS

    frame = dict(image="x", seq=3, width=960, height=540)
    for model in HERMES_MODELS.values():
        pixels = model in PIXEL_MODELS
        assert ("(960x540 pixels)" in worker._screen(frame, "Task", model)[0]["text"]) == pixels
        assert ("pixels" in worker._schema(model)["description"]) == pixels
        assert ("0 to 1000" in worker._schema(model)["description"]) != pixels
    assert PIXEL_MODELS == {"qwen3.8:27b"}
