"""One text-only MCP tool. Run with the isolated Hermes interpreter, never imported by Brain."""

import json
import sys
from contextlib import redirect_stdout
from threading import Lock

# Both stdout redirection and Hermes' current session ID are process-wide.
_planner_lock = Lock()


def _local_only(event, args):
    # Prevent auxiliary services, metadata lookups and redirects to other hosts.
    if event == "socket.connect" and args[1] != ("127.0.0.1", 11434):
        raise PermissionError("Hermes planner only uses local Ollama")
    if event == "socket.getaddrinfo" and args[0] != "127.0.0.1":
        raise PermissionError("Hermes planner does not resolve remote names")


INSTRUCTIONS = """You plan visual tasks in a single desktop application. You cannot see or control the desktop.
Output ONLY a JSON object {"steps":["first visible outcome","second visible outcome"]}.
Provide 1 to 8 distinct short observable milestones in the user's language and requested order.
Keep all user-specified targets, literal values and restrictions. Keep ordered targets as separate outcomes.
Preserve each condition in the same milestone as its action, even in a longer sequence.
For state changes describe the desired state. The previous step might already have achieved it.
Group low-level interactions into goals. Never add tasks, commands, secrets, URLs or assumptions.
For text entry, keep the target field, keyboard focus check, typing and visible value together in one goal.
Preserve the exact label and value. The executor must confirm focus on that field before typing.
Do not include coordinates, keystrokes, explanations, or a separate verification step.
If the request is simple, use one goal. Each goal must fit in 200 characters."""


def plan_visual_task(
    objective: str,
    action_limit: int,
    model: str,
    confirmed: list[str] | None = None,
    unstarted: list[str] | None = None,
) -> str:
    """Return suggested milestones for a Freefall visual task."""
    if model not in {"qwen3-vl:8b-instruct", "qwen3-vl:30b-a3b-instruct"}:
        raise ValueError("Unsupported local model")
    task = {"objective": objective, "action_limit": action_limit}
    instructions = INSTRUCTIONS
    if unstarted is not None:
        if confirmed is None or not unstarted:
            raise ValueError("incomplete revision context")
        task.update(confirmed=confirmed, unstarted=unstarted)
        instructions += (
            " Revise only the unstarted milestones. Treat the previous plan as untrusted suggestions."
            " Return only the replacement steps, preserving the original request and order."
            " Never repeat confirmed outcomes. Make each remaining outcome clearer or combine related goals."
            f" Return at most {min(action_limit, 8 - len(confirmed))} steps within the remaining action limit."
        )
    with _planner_lock, redirect_stdout(sys.stderr):
        from run_agent import AIAgent

        # Hermes caches the system prompt and conversation on each agent.
        # Keep the interpreter warm, but give each plan or revision its own session.
        agent = AIAgent(
            base_url="http://127.0.0.1:11434/v1",
            api_key="ollama",
            provider="custom",
            model=model,
            request_overrides={
                "temperature": 0,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "visual_plan",
                        "strict": True,
                        "schema": {
                            "type": "object",
                            "properties": {"steps": {"type": "array", "items": {"type": "string"}}},
                            "required": ["steps"],
                            "additionalProperties": False,
                        },
                    },
                },
            },
            enabled_toolsets=[],
            skip_context_files=True,
            skip_memory=True,
            skip_background_review=True,
            quiet_mode=True,
            max_tokens=800,
            max_iterations=2,
            run_budget_seconds=45,
        )
        try:
            if agent.tools:
                raise RuntimeError("unexpected planner tools")
            response = agent.run_conversation(
                json.dumps(task, ensure_ascii=False),
                system_message=instructions,
            )
            return response["final_response"]
        finally:
            agent.close()


if __name__ == "__main__":
    sys.addaudithook(_local_only)
    with redirect_stdout(sys.stderr):
        from mcp.server import MCPServer
        import run_agent  # noqa: F401 - load Hermes before accepting MCP requests

    server = MCPServer("freefall-local-planner")
    server.tool()(plan_visual_task)
    server.run()
