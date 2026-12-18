import asyncio
import json

import pytest

from freefall.providers import openai_compatible as compat
from freefall.providers.base import Frame, Message, ProviderError, unreadable_reply

VISUAL = [Message("system", "grammar", single_command=True), Message("user", "task")]
URL = "http://localhost:11434/v1"
MODEL = "qwen3-vl:8b-instruct"


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.delenv("FREEFALL_QWEN_TOOLS", raising=False)
    return compat.OpenAICompatibleProvider(MODEL, None, URL, think_off=True)


def test_visual_payload(provider, monkeypatch):
    payload = provider.payload(VISUAL, [Frame(b"jpeg", 10, 10, 0)], 200)
    (tool,) = payload["tools"]
    assert tool["function"]["name"] == "freefall_command"
    schema = tool["function"]["parameters"]
    assert schema["required"] == ["command"]
    assert schema["properties"]["command"]["type"] == "string"
    assert schema["additionalProperties"] is False
    assert payload["messages"][0]["content"].endswith("grammar")
    assert VISUAL[0].content == "grammar"
    assert payload["messages"][1]["content"][0]["type"] == "image_url"
    assert payload["think"] is False
    monkeypatch.setenv("FREEFALL_QWEN_TOOLS", "0")
    assert "tools" not in provider.payload(VISUAL, [], 200)


@pytest.mark.parametrize(
    "model,url,messages",
    [
        ("qwen3:8b", URL, VISUAL),
        ("qwen3-vlfoo", URL, VISUAL),
        (MODEL, "https://example.invalid", VISUAL),
        (MODEL, URL, [Message("system", "plain"), Message("user", "task", single_command=True)]),
    ],
)
def test_plain_payload(model, url, messages):
    provider = compat.OpenAICompatibleProvider(model, None, url)
    assert provider.payload(messages, [], 200) == compat.build_payload(model, messages, [], 200)


def call(args='{"command":"click 12 34"}', name="freefall_command", index=0):
    return {"tool_calls": [{"index": index, "type": "function", "function": {"name": name, "arguments": args}}]}


def collect(monkeypatch, provider, deltas, finish="stop", messages=VISUAL):
    async def events(*args, **kwargs):
        for delta in deltas:
            yield {"choices": [{"index": 0, "delta": delta}]}
        yield {"choices": [{"delta": {}, "finish_reason": finish}]}
        yield {"choices": [], "usage": {"prompt_tokens": 45, "completion_tokens": 12}}

    async def run():
        return [s async for s in provider.stream(messages)]

    monkeypatch.setattr(compat, "sse_json", events)
    return asyncio.run(run())


def test_fragments(monkeypatch, provider):
    command = 'done "all set"'
    args = json.dumps({"command": command})
    deltas = [call(args[:10], "freefall_"), call(args[10:], "command")]
    assert collect(monkeypatch, provider, deltas, "tool_calls") == [command + "\n"]
    assert provider.timing.first_token_at <= provider.timing.done_at
    assert provider.timing.input_tokens == 45
    assert provider.timing.output_tokens == 12


def test_plain_fallback(monkeypatch, provider):
    assert collect(monkeypatch, provider, [call()]) == ["click 12 34\n"]
    deltas = [{"content": "click "}, {"content": "1 2\n"}]
    assert collect(monkeypatch, provider, deltas) == ["click 1 2\n"]
    assert collect(monkeypatch, provider, deltas, messages=[Message("user", "hi")]) == ["click ", "1 2\n"]


@pytest.mark.parametrize(
    "deltas",
    [
        [call(), {"content": "done"}],
        [{"content": "click 1 2\n"}, call()],
        [{"content": "click 12 34\nclick 12 34"}, call()],
        [{"content": "click 1 2\npress enter"}],
        [call(name="other")],
        [call(index=1)],
        [call(), call()],
        [{"tool_calls": call()["tool_calls"] * 2}],
        [call("invalid")],
        [call('{"command":"click 1 2","command":"press enter"}')],
        [call('{"command":"click 1 2","extra":0}')],
        [call('{"command":["click 1 2"]}')],
        [call(json.dumps({"command": "click 1 2\npress enter"}))],
        [call('{"command":{"command":"click 1 2"}}')],
        [call(None)],
    ],
)
def test_ambiguous_or_malformed_reply(monkeypatch, provider, deltas):
    with pytest.raises(ProviderError) as error:
        collect(monkeypatch, provider, deltas)
    assert unreadable_reply(error.value)


@pytest.mark.parametrize("finish", ["length", None, "content_filter"])
def test_unfinished_reply(monkeypatch, provider, finish):
    with pytest.raises(ProviderError, match="tool call parsing failed"):
        collect(monkeypatch, provider, [call()], finish)
    assert provider.timing.truncated == (finish == "length")


def test_exact_echo_before_tool_runs_only_once(monkeypatch, provider):
    deltas = [{"content": "click "}, {"content": "12 34\n"}, call()]
    assert collect(monkeypatch, provider, deltas, finish="tool_calls") == ["click 12 34\n"]


def test_unreadable_visual_retry_is_one_buffered_plain_line(monkeypatch, provider):
    retry = [Message("system", "grammar", single_command=True, retry_unreadable=True), VISUAL[1]]
    payload = provider.payload(retry, [], 200)
    assert "tools" not in payload and "one plain Freefall command" in payload["messages"][0]["content"]
    assert collect(monkeypatch, provider, [{"content": 'done "1: Counter 1"\n'}], messages=retry) == [
        'done "1: Counter 1"\n'
    ]
    assert "tools" in provider.payload(VISUAL, [], 200)


@pytest.mark.parametrize(
    "deltas,finish",
    [
        ([{"content": "click 1 2\n"}, {"content": "click 3 4"}], "stop"),
        ([{"content": "click 1 2\n"}], "length"),
        ([{"content": "click 1 2\n"}, call()], "tool_calls"),
        ([call()], "stop"),
    ],
)
def test_retry_cannot_leak_an_early_click(monkeypatch, provider, deltas, finish):
    retry = [Message("system", "grammar", single_command=True, retry_unreadable=True), VISUAL[1]]

    async def events(*args, **kwargs):
        for delta in deltas:
            yield {"choices": [{"index": 0, "delta": delta}]}
        yield {"choices": [{"delta": {}, "finish_reason": finish}]}

    async def run():
        with pytest.raises(ProviderError, match="tool call parsing failed"):
            async for line in provider.stream(retry):
                pytest.fail(f"partial command escaped: {line}")

    monkeypatch.setattr(compat, "sse_json", events)
    asyncio.run(run())
