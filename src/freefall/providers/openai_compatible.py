"""OpenAI-compatible Chat Completions streaming: Ollama, LM Studio, vLLM, any
server that speaks /v1/chat/completions. OpenRouter subclasses this."""

from __future__ import annotations

import os
import re
from copy import copy
from typing import AsyncIterator, Sequence
from urllib.parse import urlsplit

from ..commands import model_space
from ..config import _is_loopback
from ..redact import redact_provider_text
from . import _qwen
from ._http import sse_json
from .base import Frame, Message, ProviderError, StreamTiming, ToolSpec

OLLAMA_PORT = 11434
# Thinking off on Ollama. /v1/chat/completions reads `reasoning_effort`
# ("none" turns thinking off; GPT-OSS maps it to "low"); the native /api/chat
# reads `think`. Ollama ignores fields it does not know, so both are sent and
# whichever this Ollama version reads takes effect.
OLLAMA_THINK_OFF = {"reasoning_effort": "none", "think": False}


def build_payload(model: str, messages: list[Message], images: Sequence[Frame], max_tokens: int) -> dict:
    out: list[dict] = [{"role": m.role, "content": m.content} for m in messages]
    if images:
        if not out or out[-1]["role"] != "user":
            out.append({"role": "user", "content": ""})
        text = out[-1]["content"]
        parts: list[dict] = [{"type": "image_url", "image_url": {"url": f.data_url()}} for f in images]
        if text:
            parts.append({"type": "text", "text": text})
        out[-1]["content"] = parts
    return {
        "model": model,
        "messages": out,
        "stream": True,
        "max_tokens": max_tokens,
        "temperature": 0.2,
        "stream_options": {"include_usage": True},
    }


class OpenAICompatibleProvider:
    supports_images = True
    supports_audio_in = False
    vendor = "openai-compatible"

    def __init__(
        self,
        model: str,
        api_key: str | None,
        base_url: str,
        vendor: str | None = None,
        think_off: bool = False,
        reasoning_effort: str = "",
    ):
        if vendor:
            self.vendor = vendor
        # Ollama thinking models spend seconds thinking before the first
        # command line; off unless config keeps it on (is_ollama, create).
        self.think_off = think_off
        # Config reasoning_effort, only from create() below: the OpenRouter,
        # DeepSeek and Vercel subclasses build their own and never send it.
        self.reasoning_effort = reasoning_effort.strip()
        self.model = model
        self.name = f"{self.vendor}:{model}"
        self._key = api_key
        self.base_url = base_url
        self.timing = StreamTiming()
        self.coordinate_space = model_space(model)

    _classifying = False

    def intent_reader(self):
        reader = copy(self)
        reader._classifying = True
        return reader

    def focus_reader(self):
        return copy(self)

    def target_reader(self):
        """A separate stream on the same local model, with independent timing."""
        if self.vendor == "ollama" and _is_loopback(urlsplit(self.base_url).hostname):
            reader = copy(self)
            reader._classifying = True
            return reader
        return None

    def headers(self) -> dict[str, str]:
        h = {"content-type": "application/json"}
        if self._key:
            h["authorization"] = f"Bearer {self._key}"
        return h

    def _visual_command(self, messages: list[Message]) -> Message | None:
        if (
            is_ollama(self.vendor, self.base_url)
            and re.match(r"qwen3-vl(?:$|[:-])", self.model.lower().rsplit("/", 1)[-1])
            and os.getenv("FREEFALL_QWEN_TOOLS") != "0"
        ):
            return next((m for m in messages if m.role == "system" and m.single_command), None)
        return None

    def payload(self, messages: list[Message], images: Sequence[Frame], max_tokens: int) -> dict:
        p = build_payload(self.model, messages, images, max_tokens)
        if self._classifying and self.vendor == "ollama":
            p["temperature"] = 0
        if command := self._visual_command(messages):
            instruction = _qwen.RETRY_INSTRUCTION if command.retry_unreadable else _qwen.INSTRUCTION
            p["messages"][messages.index(command)]["content"] = instruction + command.content
            if not command.retry_unreadable:
                p["tools"] = [_qwen.TOOL]
        if self.think_off:
            p.update(OLLAMA_THINK_OFF)
        elif self.reasoning_effort:
            p["reasoning_effort"] = self.reasoning_effort
        return p

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        if not self.base_url:
            raise ProviderError(f"no base URL for {self.vendor}")
        self.timing = StreamTiming()
        payload = self.payload(messages, images, max_tokens)
        # A plain retry still needs whole-reply validation. Streaming the
        # first line prematurely could execute part of a multi-action answer.
        command = self._visual_command(messages)
        reply = _qwen.CommandReply() if command else None
        async for ev in sse_json(
            f"{self.base_url}/chat/completions",
            headers=self.headers(),
            payload=payload,
            timing=self.timing,
            base_url=self.base_url,
            model_spec=self.name,
        ):
            if "error" in ev:
                err = ev["error"]
                msg = err.get("message", "") if isinstance(err, dict) else str(err)
                raise ProviderError(f"{self.vendor} error: {redact_provider_text(msg)[:200]}")
            choices = ev.get("choices") or []
            if reply is not None and (
                not isinstance(choices, list) or len(choices) > 1 or (choices and not isinstance(choices[0], dict))
            ):
                reply.invalid = True
                continue
            for choice in choices:
                if choice.get("finish_reason") == "length":
                    self.timing.truncated = True
                if reply is not None:
                    reply.add(choice)
                    if reply.called or reply.content:
                        self.timing.mark_token()
                    continue
                text = (choice.get("delta") or {}).get("content")
                if text:
                    self.timing.mark_token()
                    yield text
            usage = ev.get("usage")
            if usage:
                self.timing.input_tokens = usage.get("prompt_tokens")
                self.timing.output_tokens = usage.get("completion_tokens")
        self.timing.mark_done()
        if reply is not None and command is not None:
            line = reply.line(plain_only=command.retry_unreadable)
            if not line:
                # The brain retries an unreadable turn once, only before dispatch.
                raise ProviderError("Qwen tool call parsing failed: expected one complete command")
            yield line + "\n"


def is_ollama(vendor: str, base_url: str) -> bool:
    """The `ollama:` spec, or any compatible spec at Ollama's port on this Mac."""
    if vendor == "ollama":
        return True
    try:
        parts = urlsplit(base_url)
        return parts.port == OLLAMA_PORT and _is_loopback(parts.hostname)
    except ValueError:
        return False


def create(model: str, config, vendor: str = "openai-compatible") -> OpenAICompatibleProvider:
    key_vendor = vendor if vendor in config.key_envs else "openai-compatible"
    base_url = config.base_url(vendor)
    think_off = is_ollama(vendor, base_url) and not config.ollama_think(model)
    return OpenAICompatibleProvider(
        model,
        config.api_key(key_vendor),
        base_url,
        vendor=vendor,
        think_off=think_off,
        reasoning_effort=config.reasoning_effort,
    )
