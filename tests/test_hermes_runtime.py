"""Exercise the subprocess boundary without installing Hermes or contacting Ollama."""

import io
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from freefall.server import hermes_runtime as worker


@pytest.mark.parametrize("extra", [None, "click 20 20", 'type "text"', "click 10 20"])
def test_desktop_tool_and_screen_history(monkeypatch, extra):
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
            args = dict(state="visible", goal="enter value", text="Luca")
            assert "Nothing typed" in handler(dict(args, line="type 450 430", focused=True))
            assert "Blocked" in handler(dict(args, line="type", focused=False))
            tool("freefall", line="click 10 20\nclick 30 40")
            send.assert_not_called()
            tool("freefall", line="inspect 10 20 30 40", plan=["Inspect", "Fill field"])
            assert messages[-1]["content"][-1]["image_url"]["url"].endswith(",detail")
            tool("freefall", line="click 10 20", plan=["bad\ncaption"])
            assert messages[-1]["content"][-1]["image_url"]["url"].endswith(",focused")
            tool("freefall", line="type", text="text", focused=True)
            assert "task" in messages[0]["content"]
            assert "base64,detail" not in str(messages)
            assert "base64,focused" not in str(messages)
            assert "after typing" in messages[-1]["content"][0]["text"]
            assert messages[-1]["content"][-1]["image_url"]["url"].endswith(",typed")
            if extra:
                tool("freefall", line=extra)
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
            dict(type="result", status="blocked", message="duplicate", seq=4, remaining=1, image="updated", **frame)
        )
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(map(json.dumps, replies))))
    request = dict(
        type="run", task="task", model="qwen3-vl:8b-instruct", image="initial", seq=0, limit=3 if retry else 2, **frame
    )
    if extra:
        with pytest.raises(worker._Blocked):
            worker._run(request, send)
    else:
        assert worker._run(request, send) == "OK"
    expected = [
        call(type="action", line="inspect 10 20 30 40", goal="requested change", plan=["Inspect", "Fill field"]),
        call(type="action", line="click 10 20", goal="requested change"),
        call(type="action", line='type "text"', goal="requested change"),
    ]
    if retry:
        expected.append(call(type="action", line=extra, goal="requested change"))
    assert send.call_args_list == expected
    close.assert_called_once_with()


def test_only_local_ollama_allowed():
    worker._local_only("socket.connect", (None, ("127.0.0.1", 11434)))
    with pytest.raises(PermissionError):
        worker._local_only("socket.connect", (None, ("127.0.0.1", 80)))
    with pytest.raises(PermissionError):
        worker._local_only("socket.getaddrinfo", ("example.org",))
