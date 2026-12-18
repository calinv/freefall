"""One visual command per Ollama Qwen3-VL turn."""

from __future__ import annotations

import json
from dataclasses import dataclass

NAME = "freefall_command"
RETRY_INSTRUCTION = (
    "Return exactly one plain Freefall command line. No tool calls, JSON, XML, Markdown or explanation. "
    "Use the latest screenshot and confirmed actions. Never replay a completed action.\n\n"
)
INSTRUCTION = (
    'Call freefall_command exactly once. Put one command line in the "command" string, '
    'including for done "summary" or say "question". Do not output any other text.\n\n'
)
TOOL = {
    "type": "function",
    "function": {
        "name": NAME,
        "description": "Submit one Freefall command for the current screenshot.",
        "parameters": {
            "type": "object",
            "properties": {"command": {"type": "string", "description": "One line in the Freefall command grammar."}},
            "required": ["command"],
            "additionalProperties": False,
        },
    },
}


@dataclass
class CommandReply:
    """Hold the entire turn until a second call or late prose can be ruled out."""

    content: str = ""
    name: str = ""
    arguments: str = ""
    called: bool = False
    invalid: bool = False
    finish: str | None = None

    def add(self, choice: dict) -> None:
        delta = choice.get("delta")
        if self.finish is not None or choice.get("index", 0) != 0 or not isinstance(delta, dict):
            self.invalid = True
            return
        self.finish = choice.get("finish_reason")
        text = delta.get("content")
        if text is not None and not isinstance(text, str) or delta.get("function_call") or delta.get("refusal"):
            self.invalid = True
            return
        self.content += text or ""
        calls = delta.get("tool_calls")
        if calls is None or calls == []:
            return
        if not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict):
            self.invalid = True
            return
        call = calls[0]
        function = call.get("function")
        if (
            call.get("index", 0) != 0
            or call.get("type", "function") != "function"
            or (self.called and call.get("id"))
            or not isinstance(function, dict)
            or not isinstance(function.get("name", ""), str)
            or not isinstance(function.get("arguments", ""), str)
        ):
            self.invalid = True
            return
        self.called = True
        self.name += function.get("name", "")
        self.arguments += function.get("arguments", "")

    def line(self, *, plain_only: bool = False) -> str:
        if self.invalid or self.finish not in ("stop", "tool_calls"):
            return ""
        if self.called:
            if plain_only or self.name != NAME:
                return ""
            try:
                # Preserve duplicate command keys and distinguish objects from arrays.
                pairs = json.loads(self.arguments, object_pairs_hook=tuple)
            except (ValueError, RecursionError):
                return ""
            if not isinstance(pairs, tuple) or len(pairs) != 1:
                return ""
            key, command = pairs[0]
            if key != "command" or not isinstance(command, str):
                return ""
            # Qwen3-VL 8B sometimes echoes the same line in content before
            # the tool call. Dispatch the tool once only on exact agreement.
            if self.content.strip() and self.content.strip() != command:
                return ""
        elif self.finish == "stop":
            # Some Ollama versions ignore tools. Only accept one plain line.
            command = self.content.strip()
        else:
            return ""
        if len(command) > 2000 or not command.isprintable():
            return ""
        return command.strip()
