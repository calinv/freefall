"""Exercise the offline desktop report against synthetic logs only."""

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "inspect-desktop-log.py"


def run(root, *args):
    return subprocess.run(
        [sys.executable, "-X", "utf8", str(SCRIPT), *args],
        env={**os.environ, "XDG_STATE_HOME": str(root)},
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=10,
    )


def line(event, **fields):
    row = {"event": event, "session_id": "s_" + "a" * 32, "request": 1, "task_id": 45, "cmd_id": "c_2", **fields}
    return (json.dumps(row) + "\n").encode()


def test_request_across_rotation(tmp_path):
    directory = tmp_path / "freefall"
    directory.mkdir()
    backup = directory / "debug.jsonl.1"
    current = directory / "debug.jsonl"
    trace = dict(seq=7, verb="click", x=44, y=12)
    head = line("begin", task_id=None, mode="auto", engine="native") + line("trace", phase="proposed", **trace)
    tail = (
        line("pointer", seq=7, targets=[[88, 24]], cursor=[[89, 24]], ok=True)
        + line("result", ok=True)
        + line("trace", phase="observed", after_seq=8, **trace)
        + line("trace", phase="blocked", reason="duplicate", latest_sent_seq=8, cmd_id="skip_2", **trace)
        + line("end", outcome="completed", last_seq=8)
        + line("begin", session_id="s_" + "b" * 32, task_id=46, mode="debug", engine="hermes")
    )
    backup.write_bytes(head)
    current.write_bytes(tail)
    newest = run(tmp_path)
    assert newest.returncode == 0
    assert "task 46 · mod debug · motor hermes" in newest.stdout
    assert "click" not in newest.stdout
    previous = run(tmp_path, "--task-id", "45")
    assert previous.returncode == 0
    for part in (
        "mod auto · motor native",
        "c_2 observed click cadru 7 → 8 JPEG (44, 12)",
        "skip_2 blocked",
        "duplicate",
        "țintă (88, 24) cursor (89, 24)",
        "rezultat ok",
        "completed",
        "blocked click cadru 7 (ultimul trimis 8)",
        "ultimul capturat 8",
    ):
        assert part in previous.stdout
    assert backup.read_bytes() == head and current.read_bytes() == tail


def test_invalid_and_sensitive_fields(tmp_path):
    directory = tmp_path / "freefall"
    directory.mkdir()
    (directory / "debug.jsonl").write_bytes(
        line("begin", mode="SECRET", title="SECRET")
        + b"\xff\n[]\nnull\n"
        + line("trace", phase="proposed", verb="press", keys="SECRET", text="SECRET")
        + line("trace", phase="blocked", verb="SECRET", reason="SECRET", x="SECRET")
        + line("pointer", targets=[["SECRET", 1]], cursor=[None])
        + line("result", error=["SECRET"], cmd_id="SECRET")
        + line("approval", granted=False)
        + line("verification", matched=False)
        + line("end", outcome="focus_failed")
        + b'{"event":'
    )
    report = run(tmp_path)
    assert report.returncode == 0
    assert "press" in report.stdout and "focus_failed" in report.stdout
    assert "aprobare nu" in report.stdout and "Verificare reușită nu" in report.stdout
    assert "SECRET" not in report.stdout + report.stderr
    assert run(tmp_path, "--task-id", "78").returncode == 1
