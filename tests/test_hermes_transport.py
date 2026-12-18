"""Exercise the actual pipe with an isolated, dependency-free stand-in worker."""

import asyncio
import json
import sys
from pathlib import Path

import pytest

from freefall.server import hermes_transport as transport
from freefall.types import Frame

_FRAME = Frame(b"JPEG", 960, 540, 0, seq=12)
_MODEL = "qwen3-vl:8b-instruct"
_WORKER = r"""
import json, os, sys, time
home = os.environ["HOME"]
assert sys.flags.isolated and os.path.samefile(home, os.getcwd())
assert os.environ["HERMES_HOME"] == home and os.environ["PYTHON_DOTENV_DISABLED"] == "1"
assert "OPENAI_API_KEY" not in os.environ
for count, raw in enumerate(sys.stdin, 1):
    req = json.loads(raw)
    task = req.pop("task")
    run_id = req.pop("run_id")
    assert len(run_id) == 32
    assert req == dict(type="run", image="SlBFRw==", width=960, height=540, seq=12,
                       limit=1, model="qwen3-vl:8b-instruct")
    if task == "flood":
        print("x" * 1000000, flush=True)
    elif task == "missing":
        print('{"type":"action","line":"observe"}', flush=True)
    elif task.startswith("{"):
        print('{"run_id":"' + run_id + '",' + task[1:], flush=True)
    else:
        while True:
            print(json.dumps(dict(run_id=run_id, type="action", line="observe")), flush=True)
            result = json.loads(input())
            assert result == dict(type="result", status="ok", message="seen", remaining=1,
                                  image="SlBFRw==", width=960, height=540, seq=12)
            if task != "loop":
                break
        if task == "exit":
            sys.exit(1)
        if task == "hang":
            time.sleep(30)
        print(json.dumps(dict(run_id=run_id, type="done", text=f"{count} {home}")), flush=True)
        if task == "stale action":
            print(json.dumps(dict(run_id=run_id, type="action", line="click 50 50")), flush=True)
        if task == "stale done":
            print(json.dumps(dict(run_id=run_id, type="done", text="old result")), flush=True)
"""


@pytest.fixture
def worker(monkeypatch, tmp_path):
    script = tmp_path / "fake.py"
    script.write_text(_WORKER)
    monkeypatch.setattr(transport, "_RUNTIME", script)
    monkeypatch.setenv("FREEFALL_HERMES_PYTHON", sys.executable)
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-inherit")
    return transport.HermesTransport()


def _run(worker, task, calls, **kwargs):
    async def action(line):
        calls.append(line)
        return dict(type="result", status="ok", message="seen", remaining=1, **transport.observation(_FRAME))

    return worker.run(task=task, action=action, frame=_FRAME, **({"model": _MODEL, "limit": 1} | kwargs))


def test_private_reused_serial_worker(worker):
    async def check():
        calls = []
        try:
            a, b = await asyncio.gather(_run(worker, "a", calls), _run(worker, "b", calls))
            assert calls == ["observe", "observe"]
            home = Path(a.removeprefix("1 "))
            assert home.is_dir() and b == f"2 {home}"
        finally:
            await worker.close()
        assert not home.exists()
        with pytest.raises(RuntimeError, match="closed"):
            await _run(worker, "closed", calls)

    asyncio.run(check())


@pytest.mark.parametrize("task", ["stale action", "stale done"])
def test_queued_reply_cannot_cross_task_boundary(worker, task):
    async def check():
        calls = []
        try:
            await _run(worker, task, calls)
            with pytest.raises(RuntimeError, match="Hermes request failed"):
                await _run(worker, "new task", calls)
            assert calls == ["observe"]
            assert worker._process is None
        finally:
            await worker.close()

    asyncio.run(check())


@pytest.mark.parametrize(
    ("task", "count"),
    [
        ('{"type":"error","text":"private"}', 0),
        ('{"type":"action","line":"private","line":"observe"}', 0),
        ('{"type":"action","line":"observe\\nclick 1 1"}', 0),
        ('{"type":"action","line":"observe","extra":1}', 0),
        ('{"type":"action","line":"observe","plan":["step",3]}', 0),
        ('{"type":"action","line":"observe","goal":"a\\nb"}', 0),
        (json.dumps({"type": "action", "line": "observe", "plan": ["x"] * 13}), 0),
        (json.dumps({"type": "action", "line": "observe", "goal": "x" * 161}), 0),
        ('{"type":"done","text":false}', 0),
        ("{bad json", 0),
        ("missing", 0),
        ("flood", 0),
        ("exit", 1),
        ("loop", 6),
    ],
)
def test_bad_request_disconnects_without_retry(worker, task, count):
    async def check():
        calls = []
        try:
            with pytest.raises(RuntimeError) as error:
                await _run(worker, task, calls)
            assert "private" not in str(error.value)
            assert calls == ["observe"] * count
            assert worker._process is None
            assert (await _run(worker, "new task", calls)).startswith("1 ")
        finally:
            await worker.close()

    asyncio.run(check())


@pytest.mark.parametrize("stop", ["cancel", "timeout", "close"])
def test_stop_reaps_busy_worker(worker, monkeypatch, stop):
    async def check():
        calls = []
        home = Path((await _run(worker, "warmup", calls)).removeprefix("1 "))
        process = worker._process
        monkeypatch.setattr(transport, "_REPLY_TIMEOUT", 0.25)
        pending = asyncio.create_task(_run(worker, "hang", calls))
        try:
            async with asyncio.timeout(3):
                while len(calls) < 2:
                    await asyncio.sleep(0.005)
                if stop == "close":
                    await worker.close()
                if stop == "cancel":
                    pending.cancel()
                with pytest.raises(TimeoutError if stop == "timeout" else asyncio.CancelledError):
                    await pending
            assert process.returncode is not None
            assert not home.exists()
        finally:
            await worker.close()

    asyncio.run(check())


@pytest.mark.parametrize("options", [{"model": "other"}, {"limit": True}, {"limit": 13}])
def test_bad_parameters_never_spawn(worker, options):
    with pytest.raises(ValueError):
        asyncio.run(_run(worker, "ignored", [], **options))
    assert worker._process is None


def test_blocked_tool_finishes_request_and_keeps_worker(worker):
    async def check():
        calls = []
        try:
            with pytest.raises(transport.ToolBlocked):
                await _run(worker, '{"type":"blocked"}', calls)
            result = await _run(worker, "next", calls)
            assert result.startswith("2 ") and calls == ["observe"]
        finally:
            await worker.close()

    asyncio.run(check())
