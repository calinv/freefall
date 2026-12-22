"""Rezumă local ultima cerere din jurnalul desktop Freefall."""

import argparse
import json
import os
import re
import stat
import sys
from pathlib import Path

MAX_BYTES = 2 * 1024 * 1024
EVENTS = ("begin", "task", "frame", "trace", "pointer", "result", "end", "error", "approval", "verification")


def number(value):
    return value if type(value) is int and 0 <= value < 2**64 else None


def log_tail(name):
    root = Path(os.getenv("XDG_STATE_HOME", ""))
    if not root.is_absolute():
        root = Path.home() / ".local/state"
    directory = os.open(root / "freefall", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise OSError("unsafe state directory")
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY, dir_fd=directory)
    finally:
        os.close(directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OSError("unsafe log")
        start = max(0, info.st_size - MAX_BYTES)
        stream.seek(start)
        return start, stream.read(MAX_BYTES).split(b"\n")


def records(filename):
    for name in (filename, filename + ".1"):
        try:
            start, lines = log_tail(name)
        except FileNotFoundError:
            continue
        if start:
            del lines[0]  # The first line may have been cut by the size limit.
        for line in reversed(lines):
            if not line or (filename == "debug.jsonl" and len(line) > 16384):
                continue
            try:
                entry = json.loads(line.decode())
            except (ValueError, RecursionError):
                continue
            if isinstance(entry, dict) and isinstance(entry.get("session_id"), str) and entry["session_id"]:
                yield entry


def accepted(task_id):
    for row in records("commands.jsonl"):
        candidate = number(row.get("task_id"))
        if "event" not in row and candidate is not None and (task_id is None or candidate == task_id):
            return candidate, row["session_id"]
    return task_id, None


def select(task_id, expected_session):
    # The task ID can arrive after begin. Match earlier rows by session and request.
    key = None
    rows = []
    for row in records("debug.jsonl"):
        session, request = row.get("session_id"), number(row.get("request"))
        if row.get("event") not in EVENTS or request is None:
            continue
        if expected_session is not None and session != expected_session:
            continue
        if key is None and (task_id is None or number(row.get("task_id")) == task_id):
            key = session, request
        if key == (session, request):
            rows.append(row)
            if row["event"] == "begin" or len(rows) == 512:
                break
    return rows[::-1]


def token(value, choices):
    return value if value in choices.split() else "?"


def point(pair):
    if isinstance(pair, list) and len(pair) == 2 and all(type(n) in (float, int) and -1e9 < n < 1e9 for n in pair):
        return f"({pair[0]}, {pair[1]})"
    return "?"


def points(values):
    return " ".join(map(point, values[:8])) if isinstance(values, list) and values else "?"


def flag(value):
    return "da" if value is True else "nu" if value is False else "?"


def trace(row, cmd, seq):
    phase = token(row.get("phase"), "proposed observed blocked")
    verb = token(row.get("verb"), "move click double scroll drag press type inspect say done wait other")
    after = number(row.get("after_seq"))
    details = [cmd, phase, verb, f"cadru {seq if seq is not None else '?'}"]
    if after is not None:
        details.append(f"→ {after}")
    sent = number(row.get("latest_sent_seq"))
    if sent is not None:
        details.append(f"(ultimul trimis {sent})")
    for x, y in (("x", "y"), ("x2", "y2")):
        if x in row:
            details.append("JPEG " + point([row[x], row.get(y)]))
    if verb == "type":
        chars = number(row.get("chars"))
        if chars is not None:
            details.append(f"{chars} caractere")
        literal = row.get("literal_in_request")
        if isinstance(literal, bool):
            details.append(f"text exact în cerere {flag(literal)}")
    if phase == "blocked":
        details.append(
            token(
                row.get("reason"),
                "tail navigation unsupported duplicate opposite limit premature stopped denied stale withdrawn invalid_text",
            )
        )
    print(*details)


def report(rows):
    begin = rows[0]
    task = next((number(r.get("task_id")) for r in rows if number(r.get("task_id")) is not None), "?")
    mode = token(begin.get("mode"), "auto debug step")
    engine = token(begin.get("engine"), "native hermes")
    print(f"Cererea {begin['request']} · task {task} · mod {mode} · motor {engine}")
    latest = None
    outcome = "fără eveniment final"
    for row in rows:
        event = row["event"]
        if lost := number(row.get("lost_before")):
            print(f"Jurnal incomplet · {lost} înregistrări pierdute înainte de acest eveniment")
        seq = number(row.get("seq"))
        if event == "frame":
            latest = seq
        elif event == "end":
            outcome = token(
                row.get("outcome"),
                "completed failed interrupted disconnected precondition_failed focus_failed verification_unavailable",
            )
            if number(row.get("last_seq")) is not None:
                latest = row["last_seq"]
        elif event == "error":
            print(
                "Eroare",
                token(row.get("code"), "task stopped error unverified timeout max_turns stuck bad_event other"),
            )
        elif event == "task":
            print("Stare", token(row.get("state"), "active done stopped"))
        elif event == "verification":
            print("Verificare reușită", flag(row.get("matched")))
        elif event in ("trace", "pointer", "result", "approval"):
            cmd = row.get("cmd_id")
            if not isinstance(cmd, str) or not re.fullmatch(r"(?:c|skip)_[a-fA-F0-9]{1,32}", cmd):
                cmd = "?"
            if event == "approval":
                print(cmd, "aprobare", flag(row.get("granted")))
                continue
            status = "ok" if row.get("ok") is True else "eșec" if row.get("ok") is False else "?"
            if event == "trace":
                trace(row, cmd, seq)
            elif event == "pointer":
                print(cmd, "țintă", points(row.get("targets")), "cursor", points(row.get("cursor")), status)
            else:
                error = token(
                    row.get("error"), "declined interrupted missing_mapping budget_or_stale expired input_failed"
                )
                details = [cmd, "rezultat", status]
                if row.get("error"):
                    details.append(error)
                chars = number(row.get("input_chars"))
                if row.get("ok") is True and chars is not None:
                    details.append(f"clientul a raportat {chars} caractere pentru tastare")
                print(*details)
    print(f"Final {outcome} · ultimul capturat {latest if latest is not None else '?'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-id", type=int, help="Alege ultima cerere cu acest ID de sarcină.")
    args = parser.parse_args()
    try:
        task_id, session = accepted(args.task_id)
        rows = select(task_id, session)
    except OSError:
        sys.exit("Nu pot citi jurnalul desktop.")
    if not rows and session is not None:
        sys.exit(f"Comandă acceptată · task {task_id} · jurnal de depanare incomplet sau lipsă pentru această cerere.")
    if not rows:
        sys.exit("Nu am găsit cererea în debug.jsonl sau în copia sa. Verifică opțiunea Jurnal comenzi.")
    if rows[0]["event"] != "begin" or not any(row["event"] == "end" for row in rows):
        print("Jurnal de depanare incomplet pentru această cerere.")
    report(rows)


if __name__ == "__main__":
    main()
