"""Exercise the isolated worker without importing Hermes or contacting Ollama."""

import json
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from freefall.server import hermes_worker as worker

SMALL = "qwen3-vl:8b-instruct"
LARGE = "qwen3-vl:30b-a3b-instruct"


@pytest.fixture
def agents(monkeypatch):
    factory = Mock()
    monkeypatch.setitem(sys.modules, "run_agent", SimpleNamespace(AIAgent=factory))
    return factory


def test_persistent_server_isolates_plans_and_revisions(agents, monkeypatch, capsys):
    first, revision, last = (Mock(tools=[]) for _ in range(3))
    agents.side_effect = [first, revision, last]
    for agent in (first, revision, last):
        agent.run_conversation.return_value = {"final_response": '{"steps":["OK"]}'}

    def serve():
        (plan,) = server.tool.return_value.call_args.args
        assert plan("Écrire", 4, SMALL) == '{"steps":["OK"]}'
        plan("Écrire", 3, SMALL, confirmed=["Open"], unstarted=["Type"])
        plan("Save", 1, LARGE)

    server = Mock()
    server.run.side_effect = serve
    monkeypatch.setitem(sys.modules, "mcp.server", SimpleNamespace(MCPServer=lambda name: server))
    audit = Mock()
    monkeypatch.setattr(sys, "addaudithook", audit)
    runpy.run_path(worker.__file__, run_name="__main__")
    audit.assert_called_once()
    assert capsys.readouterr().out == ""
    assert [call.kwargs["model"] for call in agents.call_args_list] == [SMALL, SMALL, LARGE]
    for call, agent in zip(agents.call_args_list, (first, revision, last)):
        assert call.kwargs["base_url"] == "http://127.0.0.1:11434/v1"
        options = call.kwargs["request_overrides"]
        assert options["temperature"] == 0
        schema = options["response_format"]["json_schema"]["schema"]
        assert schema["required"] == ["steps"] and schema["additionalProperties"] is False
        assert call.kwargs["enabled_toolsets"] == []
        assert call.kwargs["skip_memory"] and call.kwargs["skip_context_files"]
        assert call.kwargs["skip_background_review"]
        agent.close.assert_called_once_with()
    assert "Revise only" in revision.run_conversation.call_args.kwargs["system_message"]
    last.run_conversation.assert_called_once_with(
        json.dumps({"objective": "Save", "action_limit": 1}), system_message=worker.INSTRUCTIONS
    )


def test_agent_cleanup_and_recovery(agents):
    unsafe, failed, healthy = Mock(tools=["shell"]), Mock(tools=[]), Mock(tools=[])
    agents.side_effect = [unsafe, failed, healthy]
    failed.run_conversation.side_effect = TimeoutError
    healthy.run_conversation.return_value = {"final_response": "ok"}
    with pytest.raises(ValueError, match="Unsupported"):
        worker.plan_visual_task("Open", 2, "remote")
    agents.assert_not_called()
    with pytest.raises(RuntimeError, match="unexpected planner tools"):
        worker.plan_visual_task("Open", 2, SMALL)
    unsafe.run_conversation.assert_not_called()
    with pytest.raises(TimeoutError):
        worker.plan_visual_task("Open", 2, SMALL)
    assert worker.plan_visual_task("Open", 2, SMALL) == "ok"
    for agent in (unsafe, failed, healthy):
        agent.close.assert_called_once_with()


def test_only_local_ollama_allowed():
    worker._local_only("socket.connect", (None, ("127.0.0.1", 11434)))
    for address in [("127.0.0.1", 80), ("192.0.2.1", 11434)]:
        with pytest.raises(PermissionError):
            worker._local_only("socket.connect", (None, address))
    with pytest.raises(PermissionError):
        worker._local_only("socket.getaddrinfo", ("example.org",))
