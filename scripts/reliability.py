#!/usr/bin/env python3
"""Measure how often Freefall completes short tasks in real applications.

Runs Kate, Dolphin and Firefox on a private virtual X11 display with its own
KWin, D-Bus session and home folder. It never touches the real desktop. Each
run starts from fresh files and is judged from files and window titles, not
from the model's answer. Uses the local Ollama server only.

    .venv/bin/python scripts/reliability.py --runs 5
"""

import argparse
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import termios
import threading
import time
from typing import Callable
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent.parent
INNER = "FREEFALL_RELIABILITY_HOME"
RUN_TIMEOUT = 180
# The client must outlive the run, or slow runs look like client crashes.
CLIENT_SECONDS = RUN_TIMEOUT + 60
DEMO = ROOT / "clients/linux/scripts/voice-demo.html"
PLAYER = ROOT / "scripts/reliability_player.html"

# No proxy fallback, updates or first-run pages. Everything opens from disk.
FIREFOX = {
    "network.proxy.type": 1,
    "network.proxy.http": "127.0.0.1",
    "network.proxy.http_port": 9,
    "network.proxy.ssl": "127.0.0.1",
    "network.proxy.ssl_port": 9,
    "network.proxy.failover_direct": False,
    "network.dns.disablePrefetch": True,
    "network.captive-portal-service.enabled": False,
    "network.connectivity-service.enabled": False,
    "browser.shell.checkDefaultBrowser": False,
    "browser.aboutwelcome.enabled": False,
    "browser.startup.homepage_override.mstone": "ignore",
    "browser.startup.firstrunSkipsHomepage": True,
    "browser.translations.automaticallyPopup": False,
    "datareporting.policy.dataSubmissionEnabled": False,
}


@dataclass
class Scenario:
    name: str
    app: str
    command: str
    start: Callable[[Path], list[str]]
    # Receives the run folder and the titles of the application's windows.
    check: Callable[[Path, list[str]], bool]


def kate(folder):
    (folder / "document.txt").write_text("", encoding="utf-8")
    return ["kate", "--new", "--block", str(folder / "document.txt")]


def dolphin(folder):
    for name in ("Contracte", "Facturi", "Poze"):
        (folder / "acte" / name).mkdir(parents=True)
    return ["dolphin", "--new-window", str(folder / "acte")]


def firefox(page):
    def start(folder):
        profile = folder / "profile"
        profile.mkdir()
        prefs = "".join(f'user_pref("{k}", {json.dumps(v)});\n' for k, v in FIREFOX.items())
        (profile / "user.js").write_text(prefs, encoding="utf-8")
        return ["firefox", "--no-remote", "--profile", str(profile), page]

    return start


def titled(pattern):
    return lambda _, titles: any(re.search(pattern, title) for title in titles)


def saved(folder, _):
    return (folder / "document.txt").read_text(encoding="utf-8").rstrip("\n") == "Salut din Freefall"


MUSIC = "Dacă se redă muzică, pune-o pe pauză, apoi selectează piesa următoare și pornește redarea"
SCENARIOS = [
    Scenario("kate-scrie", "kate", "Scrie „Salut din Freefall” în document, apoi salvează documentul", kate, saved),
    Scenario("dolphin-deschide", "dolphin", "Deschide folderul Facturi", dolphin, titled(r"^Facturi\b")),
    Scenario(
        "dolphin-creeaza",
        "dolphin",
        "Creează aici un folder nou cu numele Arhiva",
        dolphin,
        lambda folder, _: (
            sorted(p.name for p in (folder / "acte").iterdir()) == ["Arhiva", "Contracte", "Facturi", "Poze"]
        ),
    ),
    Scenario(
        "web-clicuri",
        "firefox",
        "Dă clic de două ori pe butonul Plus",
        firefox(DEMO.as_uri()),
        titled(r"^Freefall • 2 • +[—-]"),
    ),
    Scenario(
        "web-formular",
        "firefox",
        "Dă clic de două ori pe butonul Plus, scrie Luca în câmpul Nume, apoi dă clic o dată pe butonul Minus",
        firefox(DEMO.as_uri()),
        titled(r"^Freefall • 1 • Luca [—-]"),
    ),
    Scenario("player-redare", "firefox", MUSIC, firefox(PLAYER.as_uri() + "#1"), titled(r"^Player x21\d")),
    Scenario("player-pauza", "firefox", MUSIC, firefox(PLAYER.as_uri() + "#0"), titled(r"^Player x21\d")),
]


@dataclass
class Result:
    scenario: str
    run: int
    outcome: str = "eroare"
    seconds: float = 0.0
    typing: int = 0
    # Approvals the desktop client would still request in Auto.
    approvals: list[str] = field(default_factory=list)
    titles: list[str] = field(default_factory=list)
    # The final text of the agent. Shown for review, never used as evidence.
    answer: str = ""
    detail: str = ""


OUTCOMES = {
    # (effect verified, reported as finished)
    (True, True): "reușit",
    (True, False): "efect corect, raportat ca oprit",
    (False, True): "încheiat fără rezultat",
    (False, False): "eșuat",
}


def enter_display(arguments, output):
    """Re-run in a throwaway home on a private display, bus and window manager."""
    env = {k: os.environ[k] for k in ("LANG", "LC_ALL", "USER", "LOGNAME") if k in os.environ}
    extra = ROOT / ".scratch/deps/usr/bin"
    env["PATH"] = f"{extra}:{os.environ['PATH']}" if extra.is_dir() else os.environ["PATH"]
    tools = ("xvfb-run", "dbus-run-session", "kwin_x11", "kate", "dolphin", "firefox")
    if missing := [tool for tool in tools if not shutil.which(tool, path=env["PATH"])]:
        sys.exit("Lipsesc programele: " + ", ".join(missing))
    with tempfile.TemporaryDirectory(prefix="freefall-reliability.", ignore_cleanup_errors=True) as home:
        runtime = Path(home, "run")
        runtime.mkdir(mode=0o700)
        env.update(
            {
                INNER: home,
                "HOME": home,
                "TMPDIR": home,
                "XDG_RUNTIME_DIR": str(runtime),
                "XDG_SESSION_TYPE": "x11",
                "XDG_CURRENT_DESKTOP": "KDE",
                "QT_QPA_PLATFORM": "xcb",
                "GDK_BACKEND": "x11",
                "MOZ_ENABLE_WAYLAND": "0",
                "KWIN_COMPOSE": "N",
                "FREEFALL_HERMES": "agent",
                "FREEFALL_DESKTOP_TRACE": "1",
            }
        )
        screen = "-screen 0 1920x1080x24 -nolisten tcp"
        # Desktop services are chatty and xvfb-run merges both streams. Split
        # them inside it, so only results go to the terminal.
        quiet = ["sh", "-c", 'log=$1; shift; exec "$@" 2>>"$log"', "sh", str(output / "session.log")]
        command = ["xvfb-run", "-a", "-s", screen, *quiet, "dbus-run-session", "--"]
        code = subprocess.run([*command, sys.executable, __file__, *arguments], cwd=ROOT, env=env).returncode
        if code:
            print(f"Testul s-a oprit. Vezi {output / 'session.log'}")
        # Services that outlive the session can still write here for a moment.
        for _ in range(20):
            shutil.rmtree(home, ignore_errors=True)
            time.sleep(0.5)
            if not Path(home).exists():
                break
        else:
            print(f"Nu am putut șterge {home}")
        Path(home).mkdir(exist_ok=True)  # The context manager removes it.
        return code


def require_private_display():
    display = os.environ["DISPLAY"]
    pid = int(Path(f"/tmp/.X{display.removeprefix(':').split('.')[0]}-lock").read_text())
    if Path(f"/proc/{pid}/comm").read_text().strip() != "Xvfb" or os.getenv("WAYLAND_DISPLAY"):
        sys.exit("Refuz să rulez în afara ecranului virtual.")
    if str(Path.home()) != os.environ[INNER]:
        sys.exit("Refuz să rulez cu folderul personal real.")


def stop(process):
    """Every child has its own process group. Nothing else is signalled."""
    for sig, wait in ((signal.SIGTERM, 5), (signal.SIGKILL, 5)):
        with suppress(ProcessLookupError):
            os.killpg(process.pid, sig)
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=wait)
            return


class Session:
    """The real Linux client, with its consent prompts answered on a private terminal."""

    def __init__(self, client, brain, log):
        url, auth = brain
        self.terminal, child = os.openpty()
        command = [str(client), "--interactive-visual", "--brain", url, "--seconds", str(CLIENT_SECONDS)]
        command += ["--max-actions", "6", "--mode", "drive"]

        def own_terminal():
            os.setsid()
            fcntl.ioctl(child, termios.TIOCSCTTY, 0)

        self.process = subprocess.Popen(
            command,
            env={**os.environ, **auth},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            pass_fds=(child,),
            preexec_fn=own_terminal,
        )
        os.close(child)
        threading.Thread(target=self._consent, daemon=True).start()

    def _consent(self):
        seen = ""
        with suppress(OSError):
            while chunk := os.read(self.terminal, 4096):
                seen += chunk.decode(errors="replace")
                if "Type CONTROL" in seen:
                    seen = ""
                    os.write(self.terminal, b"CONTROL\n")
                elif "Press Enter to accept" in seen:
                    seen = ""
                    os.write(self.terminal, b"\n")

    def read(self, deadline):
        line = b""
        while not line.endswith(b"\n"):
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([self.process.stdout], [], [], left)[0]:
                raise TimeoutError
            byte = os.read(self.process.stdout.fileno(), 1)
            if not byte:
                raise RuntimeError("Clientul s-a închis.")
            line += byte
        return line.decode(errors="replace").rstrip("\n")

    def write(self, text):
        self.process.stdin.write(text.encode() + b"\n")
        self.process.stdin.flush()

    def close(self):
        stop(self.process)
        os.close(self.terminal)


def screenshot(path):
    from PIL import ImageGrab

    with suppress(Exception):
        ImageGrab.grab(xdisplay=os.environ["DISPLAY"]).save(path)


def titles(space, app):
    return [w.title for w in space.windows() if app in w.app.casefold()]


def wait_window(space, app, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for win in space.windows():
            if app in win.app.casefold():
                time.sleep(2)  # Let the first layout and focus settle.
                return win
        time.sleep(0.3)
    raise RuntimeError(f"Fereastra {app} nu a apărut.")


def close_windows(space, app):
    """End what still shows a window, so no run can see an earlier one."""
    home = f"HOME={os.environ[INNER]}".encode()
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for _ in range(20):
            left = {win.pid for win in space.windows(include_minimized=True) if app in win.app.casefold()}
            if not left:
                return
            for pid in left:
                with suppress(OSError):
                    if home in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"):
                        os.kill(pid, sig)
            time.sleep(0.25)
    raise RuntimeError(f"O fereastră {app} a rămas deschisă.")


def attempt(scenario, number, brain, client, output):
    from clients.linux.scripts.console import BROWSER_REQUEST, browser_name
    from clients.linux.scripts.workspace import Workspace

    result = Result(scenario.name, number)
    folder = Path(tempfile.mkdtemp(prefix=f"{scenario.name}-", dir=Path.home()))
    space = Workspace()
    app = session = None
    with (output / f"{scenario.name}-{number}.log").open("wb") as log:
        try:
            close_windows(space, scenario.app)
            app = subprocess.Popen(
                scenario.start(folder),
                cwd=folder,
                # Applications remember window size and recent files. Forget them after each run.
                env={**os.environ, **{f"XDG_{kind}_HOME": str(folder / kind) for kind in ("CONFIG", "STATE", "CACHE")}},
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            win = wait_window(space, scenario.app)
            session = Session(client, brain, log)
            if session.read(time.monotonic() + 30) != "ready":
                raise RuntimeError("Clientul nu a pornit.")
            space.focus(win)
            before = output / f"{scenario.name}-{number}-inceput.png"
            screenshot(before)
            began = time.monotonic()
            session.write((BROWSER_REQUEST if browser_name(win) else "") + scenario.command)
            finished = True
            while (line := session.read(began + RUN_TIMEOUT)) != "ready":
                if line == "stopped":
                    finished = False
                elif match := re.fullmatch(r"confirm ([a-f0-9]{32}) (.*)", line):
                    token, summary = match.groups()
                    # Same rule as Auto in the desktop client. Other requests are
                    # approved here, on disposable data, and reported.
                    if summary.startswith("type ") and not re.search(r"\\[nrt]", summary):
                        result.typing += 1
                    else:
                        result.approvals.append(summary)
                    session.write("approve " + token)
            result.seconds = round(time.monotonic() - began, 1)
            time.sleep(2)
            result.titles = titles(space, scenario.app)
            result.outcome = OUTCOMES[scenario.check(folder, result.titles), finished]
            if result.outcome == "reușit":
                before.unlink(missing_ok=True)
        except TimeoutError:
            result.outcome, result.seconds = "timp depășit", RUN_TIMEOUT
        except (RuntimeError, OSError) as exc:
            result.detail = str(exc)
        finally:
            if result.outcome != "reușit":
                screenshot(output / f"{scenario.name}-{number}-sfarsit.png")
            if session:
                session.close()
            said = re.findall(rb"^say: (.*)$", (output / f"{scenario.name}-{number}.log").read_bytes(), re.M)
            result.answer = said[-1].decode(errors="replace") if said else ""
            if app:
                stop(app)
                with suppress(RuntimeError):  # The next run checks again and reports it.
                    close_windows(space, scenario.app)
    return result


def summary(results):
    lines = [
        "| Scenariu | Reușite | Durată mediană | Aprobări în plus | Alte rezultate |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for name in dict.fromkeys(r.scenario for r in results):
        runs = [r for r in results if r.scenario == name]
        good = sorted(r.seconds for r in runs if r.outcome == "reușit")
        median = f"{good[len(good) // 2]:.0f} s" if good else "–"
        others = [r.outcome for r in runs if r.outcome != "reușit"]
        notes = ", ".join(f"{others.count(o)} × {o}" for o in dict.fromkeys(others)) or "–"
        asked = sum(len(r.approvals) for r in runs)
        lines.append(f"| {name} | {len(good)}/{len(runs)} | {median} | {asked} | {notes} |")
    total = sum(r.outcome == "reușit" for r in results)
    return "\n".join([*lines, "", f"Total {total}/{len(results)}"])


def measure(args):
    require_private_display()
    sys.path.insert(0, str(ROOT))
    from clients.linux.scripts.console import local_brain
    from clients.linux.scripts.workspace import Workspace

    output = Path(args.output)
    chosen = [s for s in SCENARIOS if not args.only or s.name in args.only]
    results = []
    with (output / "kwin.log").open("wb") as log:
        kwin = subprocess.Popen(["kwin_x11"], stdout=log, stderr=log, start_new_session=True)
        try:
            for _ in range(40):
                with suppress(RuntimeError):
                    Workspace().windows()
                    break
                time.sleep(0.25)
            else:
                sys.exit("KWin nu a pornit pe ecranul virtual.")
            with local_brain(args.model) as brain:
                # Rounds over all scenarios, so slow drift does not favour one of them.
                for number in range(1, args.runs + 1):
                    for scenario in chosen:
                        result = attempt(scenario, number, brain, args.client, output)
                        results.append(result)
                        with (output / "results.jsonl").open("a", encoding="utf-8") as file:
                            file.write(json.dumps(vars(result), ensure_ascii=False) + "\n")
                        asked = f" · aprobări {len(result.approvals)}" if result.approvals else ""
                        detail = f" · {result.detail}" if result.detail else ""
                        print(
                            f"{scenario.name} #{number} · {result.outcome} · {result.seconds:.0f} s{asked}{detail}",
                            flush=True,
                        )
        finally:
            stop(kwin)
    table = summary(results)
    (output / "summary.md").write_text(f"Model {args.model}\n\n{table}\n", encoding="utf-8")
    print(f"\n{table}\n\nDetalii în {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runs", type=int, default=5, choices=range(1, 51), metavar="1-50")
    parser.add_argument("--only", action="append", choices=[s.name for s in SCENARIOS])
    parser.add_argument("--model", default="qwen3.8:27b", choices=["qwen3.8:27b", "qwen3-vl:8b-instruct"])
    parser.add_argument("--client", type=Path, default=ROOT / "clients/target/debug/freefall-linux")
    parser.add_argument("--output", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if INNER in os.environ:
        return measure(args)
    if not args.client.is_file():
        sys.exit("Lipsește clientul. Rulează cargo build -p freefall-linux în clients.")
    try:
        with urlopen("http://127.0.0.1:11434/api/tags", timeout=3) as reply:
            installed = [m["name"] for m in json.load(reply)["models"]]
    except OSError:
        sys.exit("Ollama nu răspunde pe 127.0.0.1:11434.")
    if args.model not in installed:
        sys.exit(f"Modelul {args.model} nu este instalat în Ollama.")
    output = ROOT / ".scratch/reliability" / datetime.now().strftime("%Y%m%d-%H%M%S")
    output.mkdir(parents=True)
    arguments = ["--runs", str(args.runs), "--model", args.model, "--client", str(args.client.resolve())]
    for name in args.only or []:
        arguments += ["--only", name]
    return enter_display([*arguments, "--output", str(output)], output)


if __name__ == "__main__":
    sys.exit(main())
