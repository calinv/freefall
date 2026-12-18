"""Private, session-scoped JSON lines channel to the isolated Hermes interpreter."""

import asyncio
import json
import os
import secrets
import tempfile
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path

from ..types import Frame

_RUNTIME = Path(__file__).with_name("hermes_runtime.py").resolve()
_REPLY_TIMEOUT = 180
Action = Callable[[str], Awaitable[dict]]


class ToolBlocked(Exception):
    """The agent ended the conversation without resolving a blocked input."""


def observation(frame: Frame) -> dict:
    return {"image": frame.b64(), "width": frame.width, "height": frame.height, "seq": frame.seq}


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate field")
    return fields


async def _reply(process: asyncio.subprocess.Process, request: dict, run_id: str) -> tuple[str, str]:
    assert process.stdin and process.stdout
    try:
        async with asyncio.timeout(_REPLY_TIMEOUT):
            process.stdin.write(json.dumps(request, allow_nan=False).encode() + b"\n")
            await process.stdin.drain()
            raw = await process.stdout.readuntil(b"\n")
            msg = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
            if isinstance(msg, dict) and msg.pop("run_id", None) == run_id:
                if msg == {"type": "blocked"}:
                    raise ToolBlocked
                if msg.keys() == {"type", "line"} and msg["type"] == "action":
                    line = msg["line"]
                    if isinstance(line, str) and line.strip() and len(line) <= 4096 and line.isprintable():
                        return "action", line
                if msg.keys() == {"type", "text"} and msg["type"] == "done":
                    text = msg["text"]
                    if isinstance(text, str) and text.strip() and len(text) <= 16000:
                        text.encode("utf-8")  # Reject unpaired surrogates.
                        return "done", text.strip()
    except TimeoutError:
        raise
    except (ValueError, EOFError, asyncio.LimitOverrunError, OSError, RecursionError):
        pass
    # Worker errors, malformed replies and partial lines can all contain private data.
    raise RuntimeError("Hermes request failed")


class HermesTransport:
    def __init__(self):
        self._lock = asyncio.Lock()
        self._closed = False
        self._process: asyncio.subprocess.Process | None = None
        self._home: tempfile.TemporaryDirectory | None = None
        self._active: asyncio.Task | None = None

    async def _start(self):
        python = Path(os.getenv("FREEFALL_HERMES_PYTHON", ".scratch/hermes-venv/bin/python")).absolute()
        self._home = tempfile.TemporaryDirectory(prefix="freefall-hermes-")
        home = self._home.name
        self._process = await asyncio.create_subprocess_exec(
            str(python),
            "-I",
            str(_RUNTIME),
            cwd=home,
            env={"HOME": home, "HERMES_HOME": home, "PYTHON_DOTENV_DISABLED": "1"},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=128 * 1024,
        )
        return self._process

    async def _disconnect(self):
        process = self._process
        if process:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
            # Drain even a paused reader after an oversized reply so wait() can finish.
            if process.stdout:
                while await process.stdout.read(65536):
                    pass
            await process.wait()
            self._process = None
        if self._home:
            self._home.cleanup()
            self._home = None

    async def close(self):
        self._closed = True
        if self._active:
            self._active.cancel()
        async with self._lock:
            await self._disconnect()

    async def _exchange(self, request: dict, action: Action) -> str:
        process = self._process or await self._start()
        # A queued reply from an earlier task cannot authorize input in this one.
        run_id = secrets.token_hex(16)
        request["run_id"] = run_id
        # Observations and blocked attempts cost a round trip, while the callback
        # separately accounts for the stricter desktop input budget.
        remaining = (request["limit"] + 1) * 3
        while True:
            kind, value = await _reply(process, request, run_id)
            if kind == "done":
                return value
            if remaining == 0:
                raise RuntimeError("Hermes action limit exceeded")
            remaining -= 1
            request = await action(value)

    async def run(self, *, task: str, model: str, limit: int, frame: Frame, action: Action) -> str:
        if model not in ("qwen3-vl:8b-instruct", "qwen3-vl:30b-a3b-instruct"):
            raise ValueError("unsupported Hermes model")
        if type(limit) is not int or not 1 <= limit <= 12:
            raise ValueError("invalid Hermes action limit")
        async with self._lock:
            if self._closed:
                raise RuntimeError("Hermes session closed")
            request = {"type": "run", "task": task, "model": model, "limit": limit, **observation(frame)}
            self._active = asyncio.create_task(self._exchange(request, action))
            try:
                return await self._active
            except ToolBlocked:
                # This is a complete, synchronized reply. The worker is reusable.
                raise
            except BaseException:
                # The worker may have consumed an action. Never retry a partial run.
                await self._disconnect()
                raise
            finally:
                self._active = None
