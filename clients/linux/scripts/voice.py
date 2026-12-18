"""Client local Freefall pentru comenzi scrise sau vorbite."""

import argparse
from contextlib import contextmanager
from functools import lru_cache
import os
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[3] / ".scratch"


def record():
    with tempfile.TemporaryFile(dir="/dev/shm") as raw:
        proc = subprocess.Popen(["parec", "--raw", "--rate=16000", "--channels=1", "--format=s16le"], stdout=raw)
        try:
            input("Înregistrez. Apasă Enter pentru a opri. ")
        finally:
            proc.terminate()
            proc.wait()
        raw.seek(0)
        return raw.read()


@lru_cache(maxsize=1)
def whisper():
    os.environ["HF_HOME"] = str(root / "hf")
    os.environ["HF_HUB_OFFLINE"] = "1"
    from faster_whisper import WhisperModel

    print("Încarc Whisper local pe CPU…", flush=True)
    return WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=6, local_files_only=True)


def transcribe(path=None):
    try:
        import numpy as np

        model = whisper()
    except ImportError as exc:
        raise SystemExit("Vocea necesită numpy și faster-whisper în .scratch/voice.") from exc

    if path is None:
        raw = record()
    else:
        raw = subprocess.check_output(
            ["ffmpeg", "-v", "error", "-i", path, "-ar", "16000", "-ac", "1", "-f", "s16le", "-"]
        )
    audio = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768
    if path is None and (len(audio) < 4000 or np.max(np.abs(audio)) < 0.003):
        print("Semnal slab sau absent. Verifică microfonul implicit.")
        return ""
    segments, _ = model.transcribe(audio, language="ro", beam_size=5, vad_filter=True)
    text = " ".join(line.strip() for s in segments for line in s.text.splitlines()).strip()
    print("Transcriere —", text or "(voce nedetectată)", flush=True)
    return text


def single_line(text):
    return bool(text.strip()) and text.splitlines() == [text]


def parse_args():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--port", type=int, default=28766)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--audio", action="append", help="Fișier de test în locul microfonului, repetabil")
    source.add_argument("--text", action="append", help="Comandă scrisă, repetabilă")
    parser.add_argument("--app", help="Control real prin AT-SPI într-o aplicație, după nume sau pid:N")
    parser.add_argument(
        "--max-actions", type=int, choices=range(1, 13), help="Limita de acțiuni per comandă cu --app (implicit 1)"
    )
    parser.add_argument("--expect", action="append", default=[], help="Text de verificat cu --app, repetabil")
    parser.add_argument("--x11", action="store_true", help="Pentru o aplicație X11 sau XWayland")
    parser.add_argument("--fake", action="store_true", help="Ecran simulat")
    args = parser.parse_args()
    if args.app is not None and (not args.app.strip() or args.fake):
        parser.error("--app necesită o aplicație reală și exclude --fake")
    if args.max_actions is not None and not args.app:
        parser.error("--max-actions necesită --app")
    if not all(single_line(task) for task in args.text or []):
        parser.error("--text necesită o comandă pe un singur rând")
    if args.expect:
        if not args.app or len(args.text or args.audio or []) != 1:
            parser.error("--expect necesită --app și o singură comandă --text sau --audio")
        if len(args.expect) > (args.max_actions or 1):
            parser.error("Poți cere cel mult o verificare pentru fiecare acțiune permisă")
        if any(
            not check.strip() or len(check) > 160 or not check.isprintable() or "«" in check or "»" in check
            for check in args.expect
        ):
            parser.error("--expect necesită între 1 și 160 de caractere vizibile fără ghilimele «»")
    return args


def main():
    args = parse_args()
    client = [
        str(root.parent / "clients/target/debug/freefall-linux"),
        "--interactive",
        "--brain",
        f"ws://127.0.0.1:{args.port}/v1/session",
        "--seconds",
        "120",
    ]
    if args.x11:
        os.environ.pop("WAYLAND_DISPLAY", None)
        os.environ["XDG_SESSION_TYPE"] = "x11"
    if args.app:
        limit = args.max_actions or 1
        client.extend(["--max-actions", str(limit), "--mode", "background", "--private", args.app])
        print(f"Acțiuni reale în {args.app}. Limită per comandă: {limit}. Ctrl+C pentru oprire.", flush=True)
    else:
        client.extend(["--mode", "dry-run"])
    if args.fake:
        client.append("--fake")
    with client_session(client) as session:
        if args.app:
            print("Fereastra aleasă rămâne partajată până la oprire.")
        elif not args.fake:
            print("Ecranul selectat rămâne partajat până la oprire cu Ctrl+C.")
        listen(args, session)
    if session.returncode:
        raise SystemExit(session.returncode)


def install_portal_entry(env):
    """Give the portal an installed desktop ID for the source checkout."""
    app_id = env.get("FREEFALL_APP_ID", "").strip()
    if app_id and app_id != "ai.freefall.app":
        return
    home = Path(env.get("XDG_DATA_HOME", ""))
    if not home.is_absolute():
        home = Path(env.get("HOME") or Path.home()) / ".local/share"
    dirs = env.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    entry = Path("applications/ai.freefall.app.desktop")
    for base in [home, *map(Path, dirs.split(":"))]:
        if base.is_absolute() and os.path.lexists(base / entry):
            return

    # Exec quoting is decoded after desktop file string escapes.
    script = str(Path(__file__).resolve().with_name("console.sh"))
    if not script.isprintable():
        raise RuntimeError("Calea către console.sh conține caractere neafișabile.")
    quoted = "".join("\\" + c if c in '\\"$`' else c for c in script)
    escaped = quoted.replace("\\", "\\\\").replace("%", "%%")
    target = home / entry
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, mode="w", encoding="utf-8") as tmp:
        tmp.write("[Desktop Entry]\nType=Application\nName=Freefall\nNoDisplay=true\nTerminal=true\n")
        tmp.write(f'Exec="{escaped}"\n')
        tmp.flush()
        try:
            os.link(tmp.name, target)
        except FileExistsError:
            pass  # Another launch installed it first.


@contextmanager
def client_session(client, env=None):
    child_env = os.environ if env is None else env
    wayland = child_env.get("WAYLAND_DISPLAY") or child_env.get("XDG_SESSION_TYPE", "").lower() == "wayland"
    mode = next((value for flag, value in zip(client, client[1:], strict=False) if flag == "--mode"), None)
    if wayland and mode in {"drive", "background"} and "--fake" not in client:
        install_portal_entry(child_env)
    with subprocess.Popen(
        client, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8"
    ) as session:
        try:
            if session.stdout.readline() != "ready\n":
                raise SystemExit("Clientul nu a pornit. Verifică serverul și permisiunile.")
            yield session
        except BrokenPipeError:
            raise SystemExit("Sesiunea s-a închis.") from None
        finally:
            try:
                session.stdin.close()
            except BrokenPipeError:
                pass
            try:
                session.wait(timeout=2)
            except subprocess.TimeoutExpired:
                session.terminate()


def interactive_task():
    text = input("Scrie comanda sau apasă Enter pentru microfon. Ctrl+C pentru ieșire. ")
    if text:
        return text
    return voice_task()


def voice_task():
    text = transcribe()
    if not text:
        return ""
    correction = input("Enter pentru trimitere, scrie comanda corectată sau - pentru anulare. ")
    return "" if correction == "-" else correction or text


def listen(args, session):
    batch = iter(args.text or args.audio or [])
    checks = "".join(f" verifică «{check}»" for check in args.expect)
    while session.poll() is None:
        if args.text or args.audio:
            item = next(batch, None)
            if item is None:
                return
            text = item if args.text else transcribe(item)
        else:
            text = interactive_task()
        if not single_line(text):
            if args.audio:
                raise SystemExit("Fișierul audio nu conține o comandă inteligibilă.")
            continue
        print(text + checks, file=session.stdin, flush=True)
        status = session.stdout.readline()
        if status == "stopped\n":
            if args.text or args.audio:
                raise SystemExit("Comanda s-a oprit. Nu mai trimit alte comenzi.")
            status = session.stdout.readline()
        if status != "ready\n":
            raise SystemExit("Sesiunea s-a închis.")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nOprit.")
