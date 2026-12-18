"""Persistent local Linux console for selecting and controlling desktop windows."""

import argparse
from contextlib import ExitStack, contextmanager, suppress
import os
import re
import secrets
import select
import socket
import subprocess
import time

from . import desktop_apps, voice
from .workspace import Workspace, printable, require
from src.freefall import instant

# Local stdin marker consumed by the Linux client for one request only.
BROWSER_REQUEST = "\x1fbrowser\t"


HELP = """Freefall  ·  KDE Plasma 6
  /ferestre        Afișează ferestrele din spațiul curent
  /alege 2         Selectează o fereastră după număr sau numele aplicației
  /aplicatii       Afișează aplicațiile instalate
  /voce  /text     Schimbă modul de intrare fără a opri partajarea
  /stop            Oprește partajarea și deselectează fereastra
  /workspace       Folosește spațiul de lucru activ acum
  /ajutor  /iesire

  Deschide Firefox     ·     Folosește Kate     ·     Închide KCalc
  Minimizează fereastra
  Scrie Maria în câmpul Nume     ·     Apasă pe butonul Plus

Prima selecție pornește autorizarea. După confirmare poți da comenzi în aplicație.
Comenzile execută acțiuni reale. /stop încheie partajarea."""

VISUAL = """Mod vizual · Alegi o singură dată monitorul pe Wayland. Pe X11 se folosește primul monitor.
Întregul monitor este vizibil agentului, inclusiv notificările. Ține aplicația pe monitorul ales.
Freefall aduce fereastra în prim-plan înaintea comenzii. Mouse-ul și tastatura sunt globale.
Nu schimba fereastra în timpul unei comenzi. Pe X11, Esc de două ori oprește agentul.
Pe Wayland confirmă scurtătura de oprire propusă (Meta+Shift+Esc).
Dacă KDE semnalează un conflict, alege o combinație liberă în dialog."""

PRIVATE = """Mod privat · Control prin AT-SPI într-o singură fereastră.
În dialogul Wayland alege aceeași fereastră. Schimbarea țintei necesită o nouă partajare."""


@contextmanager
def local_brain(model):
    """Scope the owner proof to the two children. Desktop apps never inherit it."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"ws://127.0.0.1:{port}/v1/session"
    auth = dict(FREEFALL_OWNER_TOKEN=secrets.token_hex(32), FREEFALL_OWNER_BRAIN=url)
    exe = voice.root.parent / ".venv/bin/freefall"
    cmd = [
        str(exe),
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--provider",
        f"ollama:{model}",
        "--decider",
        "local",
        "--stt-language",
        "ro",
        "--only-named-hosted",
    ]
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, env={**os.environ, **auth}) as proc:
        try:
            deadline = time.monotonic() + 10
            while proc.poll() is None and time.monotonic() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Serverul local Freefall nu a pornit.")
            yield url, auth
        finally:
            if proc.poll() is None:
                proc.terminate()


def minimize_query(text):
    """Return the app name, an empty string for the selection, or None for a task."""
    m = re.fullmatch(
        r"(?:minimizeaz[ăa]|minimi[zs]e)(?:\s+(?:(?:fereastra|aplica[tț]ia|the window)\s+)?"
        r"(?:(?:de la|de|lui)\s+)?([\w][-\w+. ]*))?",
        text.strip().rstrip(".!?"),
        re.I,
    )
    if not m:
        return None
    query = (m[1] or "").strip().casefold()
    if re.search(r"\b(?:[sș]i|apoi|and|then)\b", query) or query.isdecimal():
        return None
    if query in {"fereastra", "fereastră", "curentă", "curenta", "selectată", "selectata", "window", "the window"}:
        return ""
    return query


def browser_name(win):
    if win.matches("org.mozilla.firefox"):
        return "firefox"
    return win.app if instant.is_browser(win.app) else None


class Console:
    def __init__(self, port=None, mode="text", limit=6, private=False, model="qwen3-vl:8b-instruct", *, system=None):
        self.model = model
        self.private = private
        self.terminal = None
        self.mode = mode
        self.limit = limit
        self.brain = (f"ws://127.0.0.1:{port}/v1/session", {}) if port else None
        self.backend = ExitStack()
        self.sharing = ExitStack()
        self.space = Workspace(system)
        self.selected = None
        self.client = None

    def stop(self):
        self.client = None
        self.selected = None
        self.sharing.close()

    def select(self, win):
        if not win:
            raise RuntimeError("Nu găsesc fereastra. Folosește /ferestre.")
        if self.terminal and self.terminal.key == win.key:
            raise RuntimeError("Alege o altă fereastră decât consola Freefall.")
        if not self.private:
            require(self.space.system, "activate")
        if self.client and (self.client.poll() is not None or (self.private and win.key != self.selected.key)):
            self.stop()
        try:
            if self.client is None:
                # Opening an app can take focus before the client asks on /dev/tty.
                if self.terminal:
                    self.space.focus(self.terminal)
                print(f"Solicit permisiuni pentru control · {win.label}", flush=True)
                self.connect(win)
                # The portal and consent dialogs may have remained open for a while.
                win = self.space.lookup("", win)
                if self.client.poll() is not None:
                    raise RuntimeError("Sesiunea s-a închis. Alege din nou fereastra.")
                print("Partajare activă pentru această sesiune. /stop încheie partajarea.")
            self.return_to_console(win)
        except (RuntimeError, OSError, SystemExit):
            self.stop()
            with suppress(RuntimeError, OSError):
                self.return_to_console(win)
            raise
        self.selected = win
        print(f"Fereastră selectată · {win.label}")

    def connect(self, win):
        if not self.brain:
            print(f"Pornesc serverul local cu {self.model}…", flush=True)
            self.brain = self.backend.enter_context(local_brain(self.model))
        url, auth = self.brain
        cmd = [
            str(voice.root.parent / "clients/target/debug/freefall-linux"),
            "--interactive-window" if self.private else "--interactive-visual",
            "--brain",
            url,
            "--seconds",
            "120",
            "--max-actions",
            str(self.limit),
            "--mode",
            "background" if self.private else "drive",
        ]
        env = {**os.environ, **auth}
        if self.private:
            cmd.extend(["--private", f"pid:{win.pid}"])
            env.update(FREEFALL_WINDOW_TITLE=win.title, FREEFALL_WINDOW_START=str(win.start))
            if win.x11:
                env.pop("WAYLAND_DISPLAY", None)
                env["XDG_SESSION_TYPE"] = "x11"
            else:
                print(f"În dialogul de partajare alege · {win.label}", flush=True)
        self.client = self.sharing.enter_context(voice.client_session(cmd, env))

    def task(self, text):
        if self.selected is None:
            raise RuntimeError("Alege întâi o fereastră cu /alege NUMĂR.")
        if "\x1f" in text:
            raise RuntimeError("Comanda conține caractere de control.")
        try:
            win = self.space.lookup("", self.selected)
            if self.client is None or self.client.poll() is not None:
                raise RuntimeError("Sesiunea s-a închis. Alege din nou fereastra.")
            if not self.private:
                self.space.focus(win)
                # The full-screen client doesn't know which app has focus.
                # Resolve browser shortcuts here, then use the normal input gate.
                if browser := browser_name(win):
                    intent = instant.match(text, platform="linux", app=browser)
                    if intent and intent.kind == "press":
                        text = "press " + "+".join(intent.keys)
                    text = BROWSER_REQUEST + text
            print(text, file=self.client.stdin, flush=True)
            status = self.client.stdout.readline()
            while not self.private and status.startswith("confirm "):
                self.confirm(status, win)
                status = self.client.stdout.readline()
            if status == "stopped\n":
                print("Comanda s-a oprit. Poți continua în aceeași fereastră.")
                status = self.client.stdout.readline()
            if status != "ready\n":
                raise RuntimeError("Sesiunea s-a închis. Alege din nou fereastra.")
        except (RuntimeError, OSError, SystemExit):
            self.stop()
            raise
        finally:
            if self.client and self.client.poll() is not None:
                self.stop()
        self.return_to_console(win)

    def confirm(self, status, win):
        # The model cannot write control records on the Rust client's stdout.
        match = re.fullmatch(r"confirm ([a-f0-9]{32}) (.*)\n", status)
        if not match:
            self.stop()
            raise RuntimeError("Solicitare de confirmare invalidă.")
        token, summary = match.groups()
        approved = False
        try:
            if self.terminal:
                self.space.focus(self.terminal)
            print(f"Acțiune propusă în {win.label} · {summary!r}")
            with open("/dev/tty", "r", encoding="utf-8") as tty:
                print(
                    "Scrie DA în 40 de secunde pentru a aproba această acțiune sau Enter pentru refuz. ",
                    end="",
                    flush=True,
                )
                if select.select([tty], [], [], 40)[0] and tty.readline().strip() == "DA":
                    self.space.focus(win)
                    approved = True
        except (RuntimeError, OSError) as exc:
            print(f"Confirmarea a fost refuzată · {exc}")
        print(("approve " if approved else "deny ") + token, file=self.client.stdin, flush=True)

    def return_to_console(self, win):
        if not self.terminal:
            return
        self.space.windows()
        if self.space.active and self.space.active.key == win.key:
            self.space.focus(self.terminal)

    def command(self, text):
        if not voice.single_line(text):
            return
        text = text.strip()
        key = text.casefold().rstrip(".!?")
        if key in ("/voce", "mod voce", "mod vocal", "/text", "mod text"):
            self.mode = "text" if key.endswith("text") else "voice"
        elif key in ("/ferestre", "arată ferestrele", "arata ferestrele"):
            self.space.show()
        elif key == "/workspace":
            self.stop()
            self.space = Workspace(self.space.system)
            self.space.show()
        elif key == "/stop":
            self.stop()
        elif key in ("/aplicatii", "/aplicații"):
            for app in desktop_apps.apps():
                print(f"{printable(app.name)}  ·  {printable(app.id)}")
        elif key in ("/ajutor", "/help"):
            print(HELP)
        elif key in ("/iesire", "/ieșire", "/quit"):
            raise EOFError
        elif (query := minimize_query(text)) is not None:
            win = self.space.lookup(query, self.selected)
            if not win or (self.terminal and win.key == self.terminal.key):
                raise RuntimeError("Alege o fereastră disponibilă în acest spațiu.")
            self.space.minimize(win)
            print(f"Fereastră minimizată · {printable(win.app)}")
        elif self.selected and re.match(r"folose[sș]te (?:tastatura|mouse-ul|scurt[ăa]tura)\b", key):
            self.task(text)
        elif match := re.fullmatch(
            r"(?:/alege|alege|folose[sș]te|treci la|selecteaz[ăa] fereastra) (?:fereastra |aplica[tț]ia )?(.+)", key
        ):
            self.select(self.space.lookup(match[1]))
        elif text.isdecimal() and not self.selected:
            self.select(self.space.lookup(text))
        elif self.selected and browser_name(self.selected) and re.match(r"^(?:deschide|open)\s+\S+\.\S+", key):
            self.task(text)
        elif self.selected and re.match(
            r"^(?:deschide|[îi]nchide|open|close) (?:un |o |a |the )?(?:new tab|tab|fil[ăa]|meniu|pagin|set[ăa]ri|link|dialog|https?://|www\.)",
            key,
        ):
            self.task(text)
        elif match := re.fullmatch(
            r"(?:deschide|porne[sș]te|open|/deschide)\s+(?:aplica[tț]ia\s+)?(.+)", text.rstrip(".!?"), re.I
        ):
            parts = re.split(
                r"\s*(?:,\s*(?:apoi\s+)?|\s+[sș]i\s+(?:apoi\s+)?|\s+apoi\s+)", match[1], maxsplit=1, flags=re.I
            )
            self.select(self.space.open(parts[0].strip()))
            if len(parts) == 2 and parts[1].strip():
                self.task(parts[1])
        elif match := re.fullmatch(r"(?:[îi]nchide|close|/inchide)(?: (?:aplica[tț]ia|fereastra))?(?: (.+))?", key):
            name = match[1] or ""
            win = self.space.lookup(
                "" if name in ("curentă", "curenta", "selectată", "selectata") else name, self.selected
            )
            if not win:
                raise RuntimeError("Fereastra nu este în spațiul de lucru curent.")
            if self.terminal and win.key == self.terminal.key:
                raise RuntimeError("Folosește /iesire pentru a opri consola.")
            if self.selected and win.key == self.selected.key:
                if self.private:
                    self.stop()
                self.selected = None
            self.space.close(win)
        elif key.startswith("/"):
            print("Comandă necunoscută. Folosește /ajutor.")
        else:
            self.task(text)

    def run(self):
        print(HELP)
        print(PRIVATE if self.private else VISUAL)
        print(f"Limită per cerere în aplicație · {self.limit}")
        with self.backend, self.sharing:
            self.space.show()
            self.terminal = self.space.active
            while True:
                prompt = "voce · Enter pentru microfon" if self.mode == "voice" else "text"
                target = printable(self.selected.app) if self.selected else "alege un număr sau deschide o aplicație"
                try:
                    line = input(f"[{prompt} | {target}] > ")
                    if not line and self.mode == "voice":
                        line = voice.voice_task()
                    self.command(line)
                except (RuntimeError, OSError, SystemExit) as exc:
                    print(f"Freefall · {exc}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--port", type=int, help="Conectare la un server Freefall local deja pornit")
    parser.add_argument("--input", choices=["text", "voice"], default="text")
    parser.add_argument("--max-actions", type=int, choices=range(1, 13))
    parser.add_argument("--model", default=None, help="Numele unui model vizual instalat în Ollama local")
    parser.add_argument("--private", action="store_true", help="Partajare privată și control prin AT-SPI")
    args = parser.parse_args()
    if args.model is not None and (
        args.port is not None or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:-]*", args.model)
    ):
        parser.error("--model necesită un nume de model local și exclude --port")
    if args.port is not None and not args.private:
        parser.error("Controlul vizual pornește un server local propriu. Omite --port.")
    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("Port invalid")
    try:
        Console(
            args.port,
            args.input,
            args.max_actions or (1 if args.private else 6),
            args.private,
            args.model or "qwen3-vl:8b-instruct",
        ).run()
    except (KeyboardInterrupt, EOFError):
        print("\nFreefall oprit.")
    except (OSError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
