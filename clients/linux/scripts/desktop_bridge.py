"""One JSON request per process. Only voice appends binary PCM after the header."""

from contextlib import redirect_stdout
from dataclasses import asdict
import io
import json
import os
import re
import sys

from . import console, desktop_apps, voice
from .window_system import local_system
from .workspace import Workspace, monitors, require, valid_region

MAX_HEADER = 64 * 1024
MAX_PCM = 60 * 16000 * 2  # One minute of mono signed 16-bit samples.


def transcribe(stream):
    raw = stream.read(MAX_PCM + 1)
    if len(raw) > MAX_PCM or len(raw) % 2:
        raise RuntimeError("Înregistrare invalidă sau mai lungă de 60 de secunde.")
    if len(raw) < 8000:
        raise RuntimeError("Înregistrare prea scurtă.")
    try:
        import numpy as np

        audio = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768
        if np.max(np.abs(audio)) < 0.003:
            return ""
        segments, _ = voice.whisper().transcribe(
            audio,
            language="ro",
            beam_size=5,
            vad_filter=True,
            initial_prompt=(
                "Comenzi în limba română pentru controlul aplicațiilor. Firefox, Chrome, tab nou, "
                "fereastră, câmp de căutare, buton, click, navigare, pagină web, adresă, tastatură."
            ),
        )
        return " ".join(line.strip() for s in segments for line in s.text.splitlines()).strip()
    except Exception as exc:
        raise RuntimeError("Transcriere indisponibilă. Verifică instalarea Whisper locală.") from exc


def selected(space, window):
    desktop = window["desktop"]
    key = window["id"], window["pid"], window["start"]
    if not desktop or type(key[1]) is not int or type(key[2]) is not int:
        raise ValueError
    space.desktop = desktop
    # Only use metadata returned by the window system, never the caller's app or title.
    for win in space.windows():
        if win.key == key:
            return win
    raise RuntimeError("Fereastra aleasă nu mai este disponibilă în acest spațiu.")


def eligible(win, pid):
    return win.pid != pid and not win.matches("xwaylandvideobridge") and not win.matches("org.kde.xwaylandvideobridge")


def unique_window(space, matches, region):
    if len(matches) > 1 and valid_region(region):
        x, y, width, height = region
        shared = []
        for win in matches:
            left, top, w, h = space.geometry(win, require_active=False)["region"]
            if x <= left + w / 2 < x + width and y <= top + h / 2 < y + height:
                shared.append(win)
        if not shared:
            raise RuntimeError("Nicio fereastră potrivită nu este în zona partajată.")
        matches = shared
    if len(matches) > 1:
        raise RuntimeError("Sunt mai multe ferestre potrivite. Alege una din lista de ferestre.")
    return matches[0] if matches else None


def desktop_intent(space, request, pid):
    # Require the entire object to name an app. Never split off and act on
    # the first part of a compound instruction.
    task = {"action": "task"}
    text = request["text"].strip().rstrip(".!?")
    # Older running clients interpret any unknown window reply as selection.
    if request.get("can_minimize") is True and (query := console.minimize_query(text)) is not None:
        require(space.system, "minimize")
        if not query and not request.get("window"):
            raise RuntimeError("Alege întâi o fereastră.")
        win = space.lookup(query) if query else selected(space, request["window"])
        if not win or not eligible(win, pid):
            raise RuntimeError("Alege o fereastră disponibilă în acest spațiu.")
        return {"action": "minimize", "window": dict(asdict(win), desktop=space.desktop)}
    if request.get("can_switch") is True and re.fullmatch(
        r"schimb[ăa] fereastra|(?:treci la )?urm[ăa]toarea fereastr[ăa]|comut[ăa] [îi]ntre ferestre|(?:next|switch) window",
        text,
        re.I,
    ):
        return {"action": "next"}
    match = re.fullmatch(
        r"(?:(?P<open>deschide|porne[sș]te|open)|(?P<close>[îi]nchide|close)|"
        r"alege|folose[sș]te|treci la|(?:schimb|comut)[ăa] (?:pe|la)|selecteaz[ăa]|switch to|select)"
        r" +(?:(?:aplica[tț]ia|fereastra(?: de(?: la)?)?) +)?(?P<query>\w[\w+ ()-]*)",
        text,
        re.I,
    )
    if not match:
        return task
    query = match["query"].strip()
    if re.match(
        r"(?:un |o |a |the )?(?:new tab|tab(?:ul)?|fil[ăa]|meniu(?:l)?|pagin[ăa]|link(?:ul)?|dialog(?:ul)?)\b",
        query,
        re.I,
    ):
        return task
    if query.isdecimal() or re.search(r"\b(?:[sș]i|apoi|and|then)\b", query, re.I):
        return task
    action = "open" if match["open"] else "close" if match["close"] else "select"
    if action == "close":
        require(space.system, "close")
    if action == "close" and query.casefold() in {
        "fereastra",
        "fereastră",
        "curentă",
        "curenta",
        "selectată",
        "selectata",
    }:
        if not request.get("window"):
            raise RuntimeError("Alege întâi o fereastră.")
        win = selected(space, request["window"])
    else:
        apps = desktop_apps.matches(query, desktop_apps.apps())
        names = {query, *(app.id.removesuffix(".desktop") for app in apps)}
        matches = [
            win
            for win in space.windows()
            if any(win.matches(name) for name in names)
            or (console.browser_name(win) or "").casefold() == query.casefold()
        ]
        win = unique_window(space, matches, request.get("region"))
        if len(apps) > 1 and not (win and action == "open" and request.get("can_switch") is True):
            raise RuntimeError("Numele aplicației este ambiguu.")
        if not win and not apps:
            return task
    if win and not eligible(win, pid):
        raise RuntimeError("Fereastra nu poate fi controlată.")
    if action == "open":
        if not win or request.get("can_switch") is not True:
            return {"action": action, "query": query}
        action = "select"
    if not win:
        raise RuntimeError("Aplicația nu este deschisă în acest spațiu.")
    return {"action": action, "window": dict(asdict(win), desktop=space.desktop)}


def dispatch(request, stream, *, system=None):
    op = request["op"]
    if op == "voice":
        return {"text": transcribe(stream)}
    if op == "capabilities":
        backend = system if system is not None else local_system()
        return {"backend": backend.name, "operations": sorted(backend.operations())}
    if op == "monitors":
        return {"monitors": monitors(system)}
    if op == "setup":
        if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland":
            voice.install_portal_entry(os.environ)
        return {"ok": True}

    space = Workspace(system)
    if op in ("list", "frontend", "intent", "top", "catalog", "window_region"):
        pid = request["pid"]
        if type(pid) is not int or pid <= 0:
            raise ValueError
        if op == "intent":
            return desktop_intent(space, request, pid)
        if op == "window_region":
            win = selected(space, request["window"])
            if not eligible(win, pid):
                raise ValueError
            return space.geometry(win, require_active=False)
        if op in ("top", "catalog"):
            desktop, region = request["desktop"], request["region"]
            advance = request.get("next", False)
            if not isinstance(desktop, str) or not desktop or not valid_region(region) or type(advance) is not bool:
                raise ValueError
            space.desktop = desktop
            windows = space.windows(region=region, include_minimized=op == "catalog")
            candidates = [win for win in windows if eligible(win, pid)]
            if op == "catalog":
                return {
                    "windows": [dict(asdict(win), desktop=space.desktop) for win in candidates],
                    "default_browser": desktop_apps.default_browser(),
                }
            index = 1 if advance else 0
            if len(candidates) <= index:
                raise RuntimeError("Nu găsesc o fereastră disponibilă în zona partajată.")
            return {"window": dict(asdict(candidates[index]), desktop=space.desktop)}
        windows = space.windows()
        if op == "frontend":
            matches = [win for win in windows if win.pid == pid]
            if len(matches) != 1:
                raise RuntimeError("Nu pot identifica fereastra Freefall.")
            space.focus(matches[0])
            return {"ok": True}
        return {
            "desktop": space.desktop,
            "windows": [dict(asdict(win), desktop=space.desktop) for win in windows if eligible(win, pid)],
        }
    if op == "open":
        query = request["query"]
        if not isinstance(query, str) or not query.strip() or not query.isprintable():
            raise ValueError
        # A browser outside the shared region may already be running. Let
        # the desktop verify the output before activating an existing window.
        if request.get("defer_focus") is True:
            win = space.open(query.strip(), activate_existing=False)
        else:
            win = space.open(query.strip())
        return {"window": dict(asdict(win), desktop=space.desktop)}
    if op not in ("check", "focus", "close", "minimize"):
        raise ValueError
    win = selected(space, request["window"])
    if op == "minimize":
        pid = request["pid"]
        if type(pid) is not int or pid <= 0 or not eligible(win, pid):
            raise ValueError
        space.minimize(win)
        return {"minimized": True, "app": win.app}
    if op == "close":
        with redirect_stdout(io.StringIO()) as status:
            space.close(win)
        return {"status": status.getvalue().strip()}

    text = request.get("text", "")
    if not isinstance(text, str) or (text and not voice.single_line(text)) or "\x1f" in text or "\0" in text:
        raise ValueError
    geometry = request.get("geometry", False)
    if type(geometry) is not bool:
        raise ValueError
    if op == "focus":
        target = win
        if request.get("dialog") is not None:
            # Return to the dialog that was in front before an approval.
            target = selected(space, request["dialog"])
            if not space.owns(win, target):
                raise RuntimeError("Dialogul nu aparține ferestrei selectate.")
        space.focus(target)
    elif not space.active or (space.active.key != win.key and not space.dialog(win)):
        raise RuntimeError("Fereastra selectată nu mai este în prim-plan.")
    if dialog := space.dialog(win):
        return dialog_reply(space, win, dialog, request, text)
    if op == "check" and request.get("verify") is True:
        # Keep the latest title local, tied to the selected process and window.
        params = {"points": request["points"]} if "points" in request else {}
        return dict(space.geometry(win, **params), title=win.title)
    if op == "check" and "points" in request:
        if geometry:
            return space.geometry(win, points=request["points"])
        return {"cursor": space.check_points(win, request["points"])}
    browser = console.browser_name(win)
    reply = {"browser": bool(browser), "text": text}
    if geometry:
        reply.update(space.geometry(win))
    return reply


def dialog_reply(space, win, dialog, request, text):
    """Describe the selected window and the dialog in front, which receives the input."""
    params = {"points": request["points"]} if "points" in request else {}
    front = space.geometry(dialog, **params)
    reply = {
        "browser": bool(console.browser_name(win)),
        "text": text,
        "title": win.title,
        "dialog": dict(asdict(dialog), desktop=space.desktop, **front),
        **space.geometry(win, require_active=False),
    }
    if "points" in request:
        reply["cursor"] = front["cursor"]
    return reply


def main():
    for key in list(os.environ):
        if key.startswith("FREEFALL_OWNER_"):
            del os.environ[key]
    stream = sys.stdin.buffer
    try:
        header = stream.readline(MAX_HEADER + 1)
        if len(header) > MAX_HEADER:
            raise ValueError
        # Workspace and Whisper also serve an interactive console and print progress.
        with redirect_stdout(io.StringIO()):
            reply = dispatch(json.loads(header), stream)
    except RuntimeError as exc:
        reply = {"error": str(exc)}
    except (ValueError, KeyError, TypeError):
        reply = {"error": "Cerere invalidă."}
    except Exception:
        reply = {"error": "Operația locală a eșuat."}
    print(json.dumps(reply))


if __name__ == "__main__":
    main()
