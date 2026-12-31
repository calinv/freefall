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

// Height of a title bar drawn by KWin, which then also owns the close button.
// Absent when the application draws its own or when KWin cannot tell.
function placement(w) {
    const frame = w.frameGeometry, client = w.clientGeometry;
    const result = {region: region(frame)};
    if (validFrame(client)) {
        const height = Math.round((client.y - frame.y) * 100) / 100;
        const inside = client.x >= frame.x - 1 && client.x + client.width <= frame.x + frame.width + 1 &&
            client.y + client.height <= frame.y + frame.height + 1;
        if (inside && height >= 16)
            result.titlebar = height;
    }
    return result;
}

function read(probe) {
    try {
        return probe();
    } catch (error) {
        return undefined;
    }
}

function readStack() {
    const stack = workspace.stackingOrder;
    if (!stack || !Number.isInteger(stack.length) || stack.length <= 0)
        return null;
    const seen = new Set();
    const order = [];
    for (let i = 0; i < stack.length; ++i) {
        const w = stack[i];
        if (!w || typeof w.managed !== "boolean" || !w.internalId || seen.has(String(w.internalId)))
            return null;
        seen.add(String(w.internalId));
        order.push(w);
    }
    return order;
}

function readMonitors() {
    const screens = workspace.screens;
    if (!screens || !Number.isInteger(screens.length) || screens.length <= 0)
        return null;
    const monitors = [];
    for (let i = 0; i < screens.length; ++i) {
        const output = screens[i];
        if (!output || typeof output.name !== "string" || !output.name.trim() || !validFrame(output.geometry))
            return null;
        monitors.push({name: output.name, region: region(output.geometry)});
    }
    return monitors;
}

// Read only the APIs needed for this request. A probe checks them all.
function capabilities(action) {
    const operations = [];
    const probe = action === "capabilities";
    const monitors = (probe || action === "monitors") && read(readMonitors);
    const desktop = action !== "monitors" && read(() => workspace.currentDesktop.id);
    const list = desktop && action !== "stack" && read(() => workspace.windowList());
    const stack = desktop && (probe || action === "stack" || action === "check_points") && read(readStack);
    // A session can expose activeWindow even when nothing has focus.
    const active = desktop ? read(() => workspace.activeWindow) : undefined;
    const windows = list && typeof list.filter === "function";
    if (windows) operations.push("list");
    if (stack) operations.push("stack");
    if (monitors) operations.push("monitors");
    if (windows) {
        operations.push("window_region");
        if (active !== undefined) {
            operations.push("geometry");
            if (stack) operations.push("check_points");
            operations.push("activate");
        }
        operations.push("minimize", "close");
    }
    return {operations, monitors, desktop, list, stack, active};
}

function execute(request) {
    const {operations, monitors, desktop, list, stack, active} = capabilities(request.action);
    if (request.action === "capabilities")
        return {operations};
    if (operations.indexOf(request.action) === -1) {
        if (request.action === "monitors")
            return {error: "Nu pot identifica monitoarele active."};
        if (!stack && (request.action === "stack" || request.action === "check_points"))
            return {error: "Nu pot confirma ordinea ferestrelor."};
        return {error: "Operația nu este disponibilă în această sesiune KWin."};
    }
    if (request.action === "monitors")
        return {monitors};
    const activity = workspace.currentActivity;
    const inScope = w =>
        !w.deleted &&
        (w.onAllDesktops || w.desktops.some(d => d.id === desktop)) &&
        (!w.activities.length || w.activities.indexOf(activity) !== -1);
    const usable = w => w.pid > 0 && w.internalId && w.managed &&
        (w.normalWindow || w.dialog || w.utility) && inScope(w);
    let windows;
    if (request.action === "stack") {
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
        windows = list.filter(usable);
    }
    if (request.action === "list" || request.action === "stack") {
        return {desktop, active: active ? String(active.internalId) : "", windows: windows.map(w => ({
            id: String(w.internalId),
            pid: w.pid,
            app: String(w.resourceClass || w.desktopFileName || ""),
            desktopFile: String(w.desktopFileName || ""),
            title: String(w.captionNormal || w.caption || ""),
            // The window this dialog belongs to, as declared by its application.
            parent: w.transientFor && w.transientFor.internalId ? String(w.transientFor.internalId) : "",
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
        return Object.assign({ok: true}, placement(target));
    }
    if (request.action === "check_points" || request.action === "geometry") {
        if (!active || String(active.internalId) !== request.id || active.pid !== request.pid || target.minimized)
            return {error: "Fereastra aleasă nu este în prim-plan."};
        const frame = target.frameGeometry;
        if (!validFrame(frame) || target.hidden || target.opacity === 0)
            return {error: "Nu pot confirma dimensiunile ferestrei alese."};
        const result = {ok: true};
        if (request.action === "geometry" || request.geometry)
            Object.assign(result, placement(target));
        if (request.action === "geometry")
            return result;
        const points = request.points;
        if (!Array.isArray(points) || points.length < 1 || points.length > 2 ||
                !points.every(p => Array.isArray(p) && p.length === 2 &&
                    p.every(Number.isFinite) && contains(frame, p)))
            return {error: "Nu pot confirma poziția în fereastra aleasă."};
        // KWin orders windows from bottom to top. Panels, notifications and
        // unmanaged menus can intercept input even when we cannot select them.
        const index = stack.findIndex(w => String(w.internalId) === request.id && w.pid === request.pid);
        if (index < 0)
            return {error: "Nu pot confirma ordinea ferestrelor."};
        for (let i = index + 1; i < stack.length; ++i) {
            const w = stack[i];
            if (w.minimized || w.hidden || w.opacity === 0 ||
                    w.tooltip || w.dndIcon || w.outline || w.onScreenDisplay || !inScope(w))
                continue;
            const other = w.frameGeometry;
            if (!validFrame(other) || points.some(p => contains(other, p)))
                return {error: "O altă fereastră poate acoperi poziția aleasă."};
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
        if request in ({"action": "list"}, {"action": "monitors"}, {"action": "capabilities"}):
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
