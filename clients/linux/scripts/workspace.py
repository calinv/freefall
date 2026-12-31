"""Window selection and ordinary app lifecycle requests for the local Linux console."""

from dataclasses import dataclass
import math
from pathlib import Path
import time

from . import desktop_apps
from .window_system import OPERATIONS, WindowSystem, local_system, printable


def valid_region(region):
    return (
        isinstance(region, list)
        and len(region) == 4
        and all(type(n) in (int, float) and math.isfinite(n) for n in region)
        and region[2] > 0
        and region[3] > 0
    )


def require(system: WindowSystem, operation: str):
    if operation not in OPERATIONS or operation not in system.operations():
        raise RuntimeError(f"Operație indisponibilă în sesiunea curentă ({operation}).")


def monitors(system: WindowSystem | None = None):
    backend = system if system is not None else local_system()
    require(backend, "monitors")
    outputs = backend.request("monitors").get("monitors")
    names = set()
    if not isinstance(outputs, list) or not outputs:
        raise RuntimeError("Nu pot identifica monitoarele active.")
    for output in outputs:
        name = output.get("name") if isinstance(output, dict) else None
        if not (
            isinstance(name, str)
            and name.strip()
            and name.isprintable()
            and name not in names
            and valid_region(output.get("region"))
        ):
            raise RuntimeError("Nu pot identifica monitoarele active.")
        names.add(name)
    return outputs


def started(pid):
    try:
        return int(Path(f"/proc/{pid}/stat").read_bytes().rsplit(b")", 1)[1].split()[19])
    except (OSError, ValueError, IndexError):
        return None


@dataclass(frozen=True)
class Window:
    id: str
    pid: int
    start: int
    app: str
    title: str
    x11: bool
    desktop_file: str = ""

    @property
    def key(self):
        return self.id, self.pid, self.start

    @property
    def label(self):
        return f"{printable(self.app)}  ·  {printable(self.title)}  (PID {self.pid})"

    def matches(self, name):
        return name.casefold() in {self.app.casefold(), self.desktop_file.casefold().removesuffix(".desktop")}


class Workspace:
    """A numbered menu keeps its original identities even if the stacking order changes."""

    def __init__(self, system: WindowSystem | None = None):
        self.system = system if system is not None else local_system()
        self.desktop = None
        self.menu = []
        self.active = None
        self.parents = {}

    def windows(self, *, region=None, include_minimized=False):
        action = "list" if region is None else "stack"
        require(self.system, action)
        params = {} if region is None else {"region": region, "include_minimized": include_minimized}
        data = self.system.request(action, **params)
        if not isinstance(data.get("desktop"), str) or not data["desktop"]:
            raise RuntimeError("Spațiul de lucru nu poate fi identificat.")
        if self.desktop is None:
            self.desktop = data["desktop"]
        if data["desktop"] != self.desktop:
            raise RuntimeError("Spațiul de lucru s-a schimbat. Folosește /workspace pentru a alege din nou.")
        result = []
        ids = set()
        for item in data["windows"]:
            pid = item["pid"]
            if (
                type(pid) is not int
                or pid <= 0
                or not isinstance(item["id"], str)
                or not item["id"]
                or item["id"] in ids
            ):
                raise RuntimeError("Nu pot confirma identitatea ferestrei.")
            ids.add(item["id"])
            birth = started(pid)
            if region is not None and birth is None:
                raise RuntimeError("Nu pot confirma identitatea ferestrei.")
            if birth is not None:
                result.append(
                    Window(item["id"], pid, birth, item["app"], item["title"], item["x11"], item.get("desktopFile", ""))
                )
        self.active = next((w for w in result if w.id == data.get("active")), None)
        self.parents = {item["id"]: item.get("parent") for item in data["windows"]}
        return result

    def owns(self, win, other):
        """Whether `other` is a dialog of `win`, or of one of its dialogs, in the same process."""
        if (other.pid, other.start) != (win.pid, win.start):
            return False
        current, seen = other.id, set()
        while current and current not in seen:
            seen.add(current)
            current = self.parents.get(current)
            if current == win.id:
                return True
        return False

    def dialog(self, win):
        """The active dialog of `win`, if it has one in front of it."""
        return self.active if self.active and self.owns(win, self.active) else None

    def focus(self, win):
        self.request("activate", win)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            time.sleep(0.12)
            self.windows()
            # KWin moves focus from a window to the modal dialog in front of it.
            if self.active and (self.active.key == win.key or self.dialog(win)):
                return
        raise RuntimeError("Nu pot confirma că fereastra este în prim-plan. Comanda a fost anulată.")

    def minimize(self, win):
        self.request("minimize", win)

    def check_points(self, win, points):
        return self.request("check_points", win, points=points).get("cursor")

    def geometry(self, win, *, require_active=True, **params):
        if "points" in params:
            result = self.request("check_points", win, geometry=True, **params)
        else:
            result = self.request("geometry" if require_active else "window_region", win)
        region = result.get("region")
        if not valid_region(region):
            raise RuntimeError("Nu pot confirma dimensiunile ferestrei alese.")
        reply = {"region": region}
        titlebar = result.get("titlebar")
        if type(titlebar) in (int, float) and 0 < titlebar < region[3]:
            reply["titlebar"] = titlebar
        if "points" in params:
            reply["cursor"] = result.get("cursor")
        return reply

    def show(self):
        self.menu = self.windows()
        print("Ferestre din spațiul de lucru curent")
        for i, win in enumerate(self.menu, 1):
            print(f"  {i:2}  {win.label}")
        if not self.menu:
            print("Nu am găsit ferestre. Poți deschide o aplicație.")

    def lookup(self, query, current=None, installed=None):
        windows = self.windows()
        if query.isdecimal() and len(query) <= 5:
            number = int(query)
            if not 1 <= number <= len(self.menu):
                raise RuntimeError("Număr invalid. Folosește /ferestre.")
            current, query = self.menu[number - 1], ""
        if not query:
            if current is None:
                raise RuntimeError("Alege întâi o fereastră cu /alege NUMĂR.")
            for w in windows:
                if current.key == w.key:
                    return w
            raise RuntimeError("Fereastra aleasă nu mai este disponibilă în acest spațiu. Folosește /ferestre.")
        # On Wayland resourceClass can be the desktop file ID (org.kde.kate)
        # while X11 exposes a short name (kate).
        apps = [installed] if installed else desktop_apps.matches(query, desktop_apps.apps())
        names = {query, *(a.id.removesuffix(".desktop") for a in apps)}
        found = [w for w in windows if any(w.matches(name) for name in names)]
        if len(found) > 1:
            raise RuntimeError("Sunt mai multe ferestre. Folosește /ferestre și alege după număr.")
        return found[0] if found else None

    def request(self, action, win, **params):
        require(self.system, action)
        # The compositor checks the desktop, internal id and pid again.
        if started(win.pid) != win.start:
            raise RuntimeError("Fereastra nu mai corespunde selecției.")
        result = self.system.request(action, desktop=self.desktop, id=win.id, pid=win.pid, **params)
        if result.get("ok") is not True:
            raise RuntimeError("Fereastra nu mai corespunde selecției.")
        return result

    def open(self, query, *, activate_existing=True):
        require(self.system, "activate")
        candidates = desktop_apps.matches(query, desktop_apps.apps())
        if len(candidates) > 1:
            raise RuntimeError("Nume ambiguu. Folosește identificatorul din /aplicatii.")
        app = candidates[0] if candidates else None
        win = self.lookup(query, installed=app)
        if win:
            if activate_existing:
                self.focus(win)
            return win
        if not app:
            raise RuntimeError("Nu găsesc aplicația în acest spațiu sau în /aplicatii.")
        print(f"Deschid {printable(app.name)}…", flush=True)
        app.open()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            time.sleep(0.35)
            win = self.lookup(query, installed=app)
            if win:
                return win
        raise RuntimeError("Am cerut pornirea aplicației, dar nu pot identifica fereastra. Verifică /ferestre.")

    def close(self, win):
        self.request("close", win)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            time.sleep(0.2)
            if all(other.key != win.key for other in self.windows()):
                print(f"Fereastră închisă · {printable(win.app)}")
                return
        print("Am cerut închiderea. Fereastra e încă deschisă. Verifică eventualele dialoguri de salvare.")
