"""Client vocal local Freefall. Rulează cu .scratch/voice/bin/python .scratch/voce.py"""
import argparse
import os
import re
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[3] / ".scratch"
os.environ["HF_HOME"] = str(root / "hf")
os.environ["HF_HUB_OFFLINE"] = "1"
from faster_whisper import WhisperModel
import numpy as np


def record():
    input("Enter pentru a începe înregistrarea, Ctrl+C pentru ieșire. ")
    with tempfile.TemporaryFile(dir="/dev/shm") as raw:
        proc = subprocess.Popen(["parec", "--raw", "--rate=16000", "--channels=1", "--format=s16le"], stdout=raw)
        try:
            input("Înregistrez. Apasă Enter pentru a opri. ")
        finally:
            proc.terminate()
            proc.wait()
        raw.seek(0)
        return np.frombuffer(raw.read(), dtype="<i2").astype(np.float32) / 32768


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=28766)
    parser.add_argument("--audio", action="append", help="Fișier de test în locul microfonului, repetabil")
    parser.add_argument("--app", help="Control real prin AT-SPI într-o aplicație, după nume sau pid:N")
    parser.add_argument("--x11", action="store_true", help="Pentru o aplicație X11 sau XWayland")
    parser.add_argument("--fake", action="store_true", help="Ecran simulat")
    args = parser.parse_args()
    client = [str(root.parent / "clients/target/debug/freefall-linux"), "--interactive", "--brain",
              f"ws://127.0.0.1:{args.port}/v1/session", "--seconds", "120", "--mode", "dry-run"]
    if args.x11:
        os.environ.pop("WAYLAND_DISPLAY", None)
        os.environ["XDG_SESSION_TYPE"] = "x11"
    if args.app is not None:
        if not args.app.strip() or args.fake:
            parser.error("--app necesită o aplicație reală și exclude --fake")
        client[-1] = "background"
        client.extend(["--private", args.app])
        print(f"Acțiuni reale în {args.app}. O singură acțiune per comandă. Ctrl+C pentru oprire.", flush=True)
    if args.fake:
        client.append("--fake")
    print("Încarc Whisper local pe CPU…", flush=True)
    model = WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=6, local_files_only=True)
    with subprocess.Popen(client, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as session:
        try:
            if session.stdout.readline() != "ready\n":
                raise SystemExit("Clientul nu a pornit. Verifică serverul și permisiunile.")
            if args.app:
                print("Fereastra aleasă rămâne partajată până la oprire.")
            elif not args.fake:
                print("Ecranul selectat rămâne partajat până la oprire cu Ctrl+C.")
            listen(args, model, session)
        except BrokenPipeError:
            print("Sesiunea s-a închis.")
        finally:
            try:
                session.stdin.close()
            except BrokenPipeError:
                pass
            try:
                session.wait(timeout=2)
            except subprocess.TimeoutExpired:
                session.terminate()


def listen(args, model, session):
    files = iter(args.audio or [])
    while session.poll() is None:
        if args.audio:
            path = next(files, None)
            if path is None:
                return
            raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", path, "-ar", "16000", "-ac", "1", "-f", "s16le", "-"])
            audio = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768
        else:
            audio = record()
        if not args.audio and (len(audio) < 4000 or np.max(np.abs(audio)) < 0.003):
            print("Semnal slab sau absent. Verifică microfonul implicit.")
            continue
        segments, _ = model.transcribe(audio, language="ro", initial_prompt="Comenzi pentru calculator. Apasă pe butonul dorit. Scrie în câmpul de text.", beam_size=5, vad_filter=True)
        text = " ".join(s.text.strip() for s in segments).strip()
        print("Transcriere —", text or "(voce nedetectată)", flush=True)
        if text:
            if args.app:
                field = re.fullmatch(r"scrie (.+?) în câmpul (.+?)[.?!]?", text, re.IGNORECASE)
                if field:
                    text = (
                        f'Find the editable field named "{field[2]}" in the current element list. '
                        f'Insert "{field[1]}" once using type #N "{field[1]}" with its actual element number. '
                        'Do not focus or click first. If absent, say so and stop. Finish with done.'
                    )
                else:
                    text = (
                        "Linux AT-SPI. Follow just this Romanian request. Only use the current accessibility list. "
                        "For a click use press #N, for text use type #N with quoted text. Never use coordinates. "
                        "If unclear, say why in Romanian and stop. Emit one action followed immediately by done. "
                        "Never repeat. Request: " + text
                    )
            print(" ".join(text.splitlines()), file=session.stdin, flush=True)
            if session.stdout.readline() != "ready\n":
                raise SystemExit("Sesiunea s-a închis.")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nOprit.")
