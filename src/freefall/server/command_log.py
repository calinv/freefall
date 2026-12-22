"""Opt-in local history of accepted Linux desktop visual commands."""

import json
import os
import re
import stat
import sys
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path

from ..redact import MARK, redact

_NAME = "commands.jsonl"
_MAX_BYTES = 1024 * 1024
_SENSITIVE = re.compile(
    r"password|passwd|passphrase|passcode|secret|api[ _-]?key|token|parol|\bpin\b|\botp\b|"
    r"\b(?:type|scrie|paste|introdu|tastează|tasteaza)\b",
    re.IGNORECASE,
)


def _open_log(directory):
    flags = os.O_APPEND | os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(_NAME, flags, 0o600, dir_fd=directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise OSError("unsafe command log")
        os.fchmod(fd, 0o600)
        return fd, info.st_size
    except Exception:
        os.close(fd)
        raise


def _append(line):
    if len(line) > _MAX_BYTES:
        raise OSError("oversized command record")
    root = Path(os.environ.get("XDG_STATE_HOME", ""))
    folder = (root if root.is_absolute() else Path.home() / ".local/state") / "freefall"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise OSError("unsafe state directory")
        fd, size = _open_log(directory)
        if size + len(line) > _MAX_BYTES:
            os.close(fd)
            os.replace(_NAME, _NAME + ".1", src_dir_fd=directory, dst_dir_fd=directory)
            fd, _ = _open_log(directory)
        with os.fdopen(fd, "ab") as log:
            log.write(line)
    finally:
        os.close(directory)


def log_command(
    *,
    session_id,
    provider,
    text,
    task_id=None,
    visual_action_limit=None,
    visual_browser=None,
    request_id=None,
    action=None,
    refusal=None,
):
    if os.getenv("FREEFALL_DESKTOP_TRACE") != "1" or os.getenv("FREEFALL_DESKTOP_COMMAND_LOG") != "1":
        return
    try:
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "session_id": session_id,
            "provider": redact(provider),
            "text": MARK if _SENSITIVE.search(text) else redact(text),
        }
        if refusal is not None:
            record.update(event="agent.refused", task_id=task_id, reason=refusal)
        elif request_id is not None:
            record.update(event="visual.resolve", request_id=request_id, action=action)
        else:
            record.update(task_id=task_id, visual_action_limit=visual_action_limit, visual_browser=visual_browser)
        _append((json.dumps(record, ensure_ascii=False) + "\n").encode())
    except Exception:
        # Diagnostics must never reject a command or echo its contents on failure.
        with suppress(OSError, ValueError):
            print("Freefall: could not write desktop command log", file=sys.stderr)
