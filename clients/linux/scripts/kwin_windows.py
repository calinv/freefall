#!/usr/bin/python3
"""One workspace request per process. Requires Plasma 6, python3-dbus and python3-gi."""

import json
import sys
import tempfile
import uuid
from pathlib import Path

INTERFACE = "org.freefall.Windows"
TIMEOUT = 2

# Only the bus-assigned unique name and a locally generated object path enter
# the source. Requests and results (including window titles) travel as data.
SCRIPT = """
function validFrame(rect) {
    return rect && [rect.x, rect.y, rect.width, rect.height].every(Number.isFinite) &&
        rect.width > 0 && rect.height > 0;
}

function contains(rect, point) {
    return rect.x <= point[0] && point[0] < rect.x + rect.width &&
           rect.y <= point[1] && point[1] < rect.y + rect.height;
}

function region(rect) {
    return [rect.x, rect.y, rect.width, rect.height];
}

function execute(request) {
    if (request.action === "monitors") {
        const screens = workspace.screens;
        const monitors = [];
        const error = "Nu pot identifica monitoarele active.";
        if (!screens || !screens.length)
            return {error};
        for (let i = 0; i < screens.length; ++i) {
            const output = screens[i];
            if (!output || typeof output.name !== "string" || !output.name.trim() || !validFrame(output.geometry))
                return {error};
            monitors.push({name: output.name, region: region(output.geometry)});
        }
        return {monitors};
    }
    const desktop = workspace.currentDesktop.id;
    const activity = workspace.currentActivity;
    const inScope = w =>
        w.managed && !w.deleted && (w.normalWindow || w.dialog || w.utility) &&
        (w.onAllDesktops || w.desktops.some(d => d.id === desktop)) &&
        (!w.activities.length || w.activities.indexOf(activity) !== -1);
    const usable = w => w.pid > 0 && w.internalId && inScope(w);
    let windows;
    if (request.action === "stack") {
        const stack = workspace.stackingOrder;
        if (!stack || !stack.length)
            return {error: "Nu pot confirma ordinea ferestrelor."};
        const [x, y, width, height] = request.region;
        const visible = [], minimized = [];
        for (let i = stack.length - 1; i >= 0; --i) {
            const w = stack[i];
            if (!usable(w) || (w.minimized ? !request.include_minimized : w.hidden || w.opacity === 0))
                continue;
            const frame = w.frameGeometry;
            if (validFrame(frame) && contains({x, y, width, height},
                    [frame.x + frame.width / 2, frame.y + frame.height / 2]))
                (w.minimized ? minimized : visible).push(w);
        }
        windows = visible.concat(minimized);
    } else {
        windows = workspace.windowList().filter(usable);
    }
    if (request.action === "list" || request.action === "stack") {
        return {desktop, active: workspace.activeWindow ? String(workspace.activeWindow.internalId) : "", windows: windows.map(w => ({
            id: String(w.internalId),
            pid: w.pid,
            app: String(w.resourceClass || w.desktopFileName || ""),
            desktopFile: String(w.desktopFileName || ""),
            title: String(w.captionNormal || w.caption || ""),
            // Plasma 6 X11 does not expose a separate x11Client property.
            x11: String(w).startsWith("KWin::X11Window(")
        }))};
    }
    if (desktop !== request.desktop)
        return {error: "Desktopul activ s-a schimbat."};
    const target = windows.find(w =>
        String(w.internalId) === request.id && w.pid === request.pid);
    if (!target)
        return {error: "Fereastra nu mai este disponibilă pe desktopul activ."};
    if (request.action === "window_region") {
        const frame = target.frameGeometry;
        if (!validFrame(frame))
            return {error: "Nu pot confirma dimensiunile ferestrei alese."};
        return {ok: true, region: region(frame)};
    }
    if (request.action === "check_points" || request.action === "geometry") {
        const active = workspace.activeWindow;
        if (!active || String(active.internalId) !== request.id || active.pid !== request.pid || target.minimized)
            return {error: "Fereastra aleasă nu este în prim-plan."};
        const frame = target.frameGeometry;
        if (!validFrame(frame) || target.hidden || target.opacity === 0)
            return {error: "Nu pot confirma dimensiunile ferestrei alese."};
        const result = {ok: true};
        if (request.action === "geometry" || request.geometry)
            result.region = region(frame);
        if (request.action === "geometry")
            return result;
        if (!request.points.every(p => contains(frame, p)))
            return {error: "Nu pot confirma poziția în fereastra aleasă."};
        // KWin orders windows from bottom to top. A covering window may lack a PID.
        const stack = workspace.stackingOrder;
        if (stack) {
            const index = stack.findIndex(w => String(w.internalId) === request.id && w.pid === request.pid);
            if (index < 0)
                return {error: "Nu pot confirma ordinea ferestrelor."};
            for (let i = index + 1; i < stack.length; ++i) {
                const w = stack[i];
                if (!inScope(w) || w.minimized || w.hidden || w.opacity === 0)
                    continue;
                const other = w.frameGeometry;
                if (!validFrame(other) || request.points.some(p => contains(other, p)))
                    return {error: "O altă fereastră poate acoperi poziția aleasă."};
            }
        }
        try {
            const pos = workspace.cursorPos;
            if (pos && Number.isFinite(pos.x) && Number.isFinite(pos.y))
                result.cursor = [pos.x, pos.y];
        } catch (error) {
            // Cursor reporting is optional and independent of the window checks.
        }
        return result;
    } else if (request.action === "activate") {
        target.minimized = false;
        workspace.activeWindow = target;
    } else if (request.action === "minimize") {
        if (!target.minimized && target.minimizable)
            target.minimized = true;
        if (!target.minimized)
            return {error: "Fereastra nu poate fi minimizată."};
    } else if (request.action === "close" && target.closeable) {
        target.closeWindow();
    } else {
        return {error: "Fereastra nu poate fi închisă."};
    }
    return {ok: true};
}

callDBus(SERVICE, PATH, "org.freefall.Windows", "Request", function(data) {
    const result = execute(JSON.parse(data));
    callDBus(SERVICE, PATH, "org.freefall.Windows", "Result", JSON.stringify(result));
});
"""


def valid_points(points):
    return (
        isinstance(points, list)
        and 1 <= len(points) <= 2
        and all(
            isinstance(pair, list)
            and len(pair) == 2
            and all(type(n) in (int, float) and -sys.float_info.max <= n <= sys.float_info.max for n in pair)
            for pair in points
        )
    )


def validate(request):
    if isinstance(request, dict):
        if request in ({"action": "list"}, {"action": "monitors"}):
            return
        if request.get("action") == "stack":
            keys = {"action", "region"}
            if type(request.get("include_minimized")) is bool:
                keys.add("include_minimized")
            if request.keys() != keys:
                raise ValueError("Cerere invalidă.")
            region = request["region"]
            if isinstance(region, list) and valid_points([region[:2], region[2:]]) and min(region[2:]) > 0:
                return
        keys = {"action", "desktop", "id", "pid"}
        if request.get("action") == "check_points":
            keys.add("points")
            if request.get("geometry") is True:
                keys.add("geometry")
            if not valid_points(request.get("points")):
                raise ValueError("Poziții invalide.")
        if (
            request.keys() == keys
            and request["action"] in ("activate", "minimize", "close", "check_points", "geometry", "window_region")
            and type(request["pid"]) is int
            and 0 < request["pid"] <= 2**31 - 1
            and all(isinstance(request[k], str) and request[k] for k in ("desktop", "id"))
        ):
            return
    raise ValueError("Cerere invalidă.")


def run(request):
    import dbus
    import dbus.service
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib

    bus = dbus.SessionBus(mainloop=DBusGMainLoop())
    owner = bus.get_name_owner("org.kde.KWin")
    loop = GLib.MainLoop()
    name = "freefall_" + uuid.uuid4().hex
    path = "/" + name

    class Callback(dbus.service.Object):
        result = None

        @dbus.service.method(INTERFACE, in_signature="", out_signature="s", sender_keyword="sender")
        def Request(self, sender=None):
            return json.dumps(request) if sender == owner else ""

        @dbus.service.method(INTERFACE, in_signature="s", out_signature="", sender_keyword="sender")
        def Result(self, data, sender=None):
            if sender == owner:
                self.result = data
                loop.quit()

    callback = Callback(bus, path)
    scripting = dbus.Interface(bus.get_object(owner, "/Scripting", introspect=False), "org.kde.kwin.Scripting")
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "windows.js"
        source.write_text(f'const SERVICE = "{bus.get_unique_name()}", PATH = "{path}";\n' + SCRIPT, encoding="utf-8")
        try:
            number = scripting.loadScript(str(source), name, timeout=TIMEOUT)
            if number < 0:
                raise RuntimeError("KWin nu a încărcat scriptul.")
            script = bus.get_object(owner, f"/Scripting/Script{number}", introspect=False)
            dbus.Interface(script, "org.kde.kwin.Script").run(timeout=TIMEOUT)
            GLib.timeout_add(TIMEOUT * 1000, loop.quit)
            loop.run()
        finally:
            scripting.unloadScript(name, timeout=TIMEOUT)
    if callback.result is None:
        raise RuntimeError("KWin nu a răspuns la timp.")
    return json.loads(callback.result)


def main():
    try:
        request = json.load(sys.stdin)
        validate(request)
    except ValueError:
        sys.exit("Cerere invalidă pentru KWin.")
    try:
        response = run(request)
    except ImportError:
        sys.exit("Lipsesc dependențele python3-dbus sau python3-gi.")
    except Exception:
        sys.exit("Nu am putut comunica cu KWin. Verifică sesiunea KDE Plasma 6.")
    if "error" in response:
        sys.exit(response["error"])
    print(json.dumps(response))


if __name__ == "__main__":
    main()
