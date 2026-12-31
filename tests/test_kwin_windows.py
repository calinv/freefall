"""Run the compositor-side code against a synthetic workspace, never the session bus."""

import json
import shutil
import subprocess

import pytest

from clients.linux.scripts import kwin_windows, workspace
from clients.linux.scripts.window_system import KWin, OPERATIONS

TARGET = {"action": "close", "id": "second", "desktop": "here", "pid": 42}


@pytest.mark.parametrize(
    "bad",
    [None, [], {"action": "close"}, {"action": "list", "id": "extra"}]
    + [TARGET | patch for patch in ({"action": "kill"}, {"desktop": ""}, {"id": 5}, {"pid": True}, {"pid": -1})],
)
def test_invalid_requests(bad):
    with pytest.raises(ValueError):
        kwin_windows.validate(bad)


WORKSPACE = """
const SERVICE = "mock", PATH = "/mock";
const common = {
    managed: true, normalWindow: true, pid: 42, captionNormal: 'Title "quoted"',
    caption: "Title <2>", resourceClass: "editor", desktopFileName: "org.example.Editor",
    desktops: [{id:"here"}], activities: ["work"], minimized: true,
    closeable: true, closeWindow() { this.closed = true; }
};
const windows = [
    {...common, internalId:"first", toString() {return "KWin::X11Window(0x1)";}},
    {...common, internalId:"second", desktops:[], onAllDesktops:true, activities:[]},
    {...common, internalId:"away", desktops:[{id:"there"}]},
    {...common, internalId:"other", activities:["play"]},
    {...common, internalId:"deleted", deleted:true},
    {...common, internalId:"panel", normalWindow:false}
];
const workspace = {
    activeWindow: null, currentDesktop: {id:"here"}, currentActivity: "work", windowList() {return windows;}
};
function callDBus(service, path, iface, method, arg) {
    if (method === "Request") return arg(require("fs").readFileSync(0, "utf8"));
    console.log(JSON.stringify({
        response: JSON.parse(arg),
        closed: windows.filter(w => w.closed).map(w => w.internalId),
        restored: windows.filter(w => !w.minimized).map(w => w.internalId),
        active: workspace.activeWindow?.internalId || null
    }));
}
"""


def execute(request, setup=""):
    kwin_windows.validate(request)
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required to exercise KWin JavaScript")
    return json.loads(
        subprocess.check_output(
            [node, "-e", WORKSPACE + setup + kwin_windows.SCRIPT], input=json.dumps(request), text=True, timeout=5
        )
    )


def test_script_avoids_syntax_the_kwin_engine_rejects():
    # Node runs object spread, but KWin 6.6 refuses to load the whole script.
    assert "..." not in kwin_windows.SCRIPT


def test_lists_only_current_and_pinned_windows():
    result = execute({"action": "list"})["response"]
    assert result["desktop"] == "here"
    assert result["windows"] == [
        dict(id=id_, pid=42, app="editor", desktopFile="org.example.Editor", title='Title "quoted"', x11=x11, parent="")
        for id_, x11 in (("first", True), ("second", False))
    ]


def test_list_reports_the_window_a_dialog_belongs_to():
    setup = "windows[1].transientFor = windows[0]; windows[0].transientFor = null;"
    windows = execute({"action": "list"}, setup)["response"]["windows"]
    assert [w["parent"] for w in windows] == ["", "first"]


@pytest.mark.parametrize("patch", [{"id": "away"}, {"id": "other"}, {"pid": 43}, {"desktop": "there"}])
def test_rechecks_context_before_action(patch):
    result = execute(TARGET | patch)
    assert "error" in result["response"]
    assert result["closed"] == result["restored"] == []
    assert result["active"] is None


def test_exact_window_even_when_process_and_title_match():
    assert execute(TARGET) == {"response": {"ok": True}, "closed": ["second"], "restored": [], "active": None}
    assert execute(TARGET | {"action": "activate"}) == {
        "response": {"ok": True},
        "closed": [],
        "restored": ["second"],
        "active": "second",
    }


MINIMIZE = TARGET | {"action": "minimize"}


def test_minimize_only_selected_window_without_focus():
    result = execute(
        MINIMIZE,
        """
        workspace.activeWindow = windows[0];
        for (const w of windows) {
            w.minimized = false;
            w.minimizable = true;
        }
    """,
    )
    assert result == {
        "response": {"ok": True},
        "closed": [],
        "restored": ["first", "away", "other", "deleted", "panel"],
        "active": "first",
    }


def test_already_minimized_needs_no_write():
    result = execute(
        MINIMIZE,
        """
        windows[1].minimizable = true;
        Object.defineProperty(windows[1], "minimized", {
            get() { return true; }, set(value) { throw Error("unexpected write"); }
        });
    """,
    )
    assert result["response"] == {"ok": True}
    assert result["active"] is None


@pytest.mark.parametrize("minimizable", [False, True])
def test_minimize_requires_confirmed_state(minimizable):
    result = execute(
        MINIMIZE,
        "windows[1].minimizable = "
        + json.dumps(minimizable)
        + """;
        Object.defineProperty(windows[1], "minimized", {
            get() { return false; },
            set(value) { if (!this.minimizable) throw Error("unexpected write"); }
        });
    """,
    )
    assert "error" in result["response"]
    assert result["active"] is None
    assert result["restored"] == ["second"]


def test_minimize_rechecks_process_and_propagates_failure(monkeypatch):
    requests = []

    def reject(action, **params):
        requests.append(dict(action=action, **params))
        return {"ok": False}

    monkeypatch.setattr(KWin, "operations", lambda self: OPERATIONS)
    monkeypatch.setattr(KWin, "request", staticmethod(reject))
    ws = workspace.Workspace()
    ws.desktop = "here"
    win = workspace.Window("second", 42, 100, "editor", "Title", False)
    monkeypatch.setattr(workspace, "started", lambda pid: 101)
    with pytest.raises(RuntimeError):
        ws.minimize(win)
    assert not requests
    monkeypatch.setattr(workspace, "started", lambda pid: 100)
    with pytest.raises(RuntimeError):
        ws.minimize(win)
    assert requests == [MINIMIZE]


CHECK = TARGET | {"action": "check_points", "points": [[-5.5, 1], [4.49, 10.99]]}
STACK = """
const [other, target] = windows;
workspace.activeWindow = target;
target.minimized = other.minimized = false;
target.frameGeometry = {x:-5.5, y:1, width:10, height:10};
other.frameGeometry = {x:4, y:10, width:10, height:10};
workspace.stackingOrder = [target, other];
"""


@pytest.mark.parametrize(
    "points",
    [None, [], [[1]], [[1, 2, 3]], [[1, 2]] * 3, [[1, True]], [["1", 2]], [[float("inf"), 0]], [[0, float("nan")]]],
)
def test_invalid_points(points):
    with pytest.raises(ValueError):
        kwin_windows.validate(CHECK | {"points": points})


@pytest.mark.parametrize(
    "setup",
    [
        "workspace.stackingOrder.reverse();",
        "other.activities = ['play'];",
        "other.desktops = [{id:'there'}];",
        "other.frameGeometry.x = 4.5;",
        "other.hidden = true;",
        "other.deleted = true;",
        "other.opacity = 0;",
    ],
)
def test_check_points_accepts_visible_points_without_writes(setup):
    assert execute(CHECK, STACK + setup) == {
        "response": {"ok": True},
        "closed": [],
        "restored": ["first", "second"],
        "active": "second",
    }


@pytest.mark.parametrize(
    "overlay",
    [
        "other.dock = true; other.onAllDesktops = true; other.desktops = [];",
        "other.notification = true; other.pid = 0;",
        "other.popupMenu = true; other.managed = false;",
        "other.appletPopup = true; other.opacity = 0.5;",
    ],
)
def test_unselectable_overlay_blocks_only_covered_points(overlay):
    setup = STACK + "other.normalWindow = false;" + overlay
    assert [w["id"] for w in execute({"action": "list"}, setup)["response"]["windows"]] == ["second"]
    assert "acoperi" in execute(CHECK, setup)["response"]["error"]
    assert execute(dict(CHECK, points=CHECK["points"][:1]), setup)["response"] == {"ok": True}


@pytest.mark.parametrize("kind", ["tooltip", "outline", "dndIcon", "onScreenDisplay"])
def test_passive_overlay_does_not_block_input(kind):
    setup = STACK + f"other.normalWindow = false; other.{kind} = true;"
    assert execute(CHECK, setup)["response"] == {"ok": True}


@pytest.mark.parametrize(
    "setup",
    [
        "",
        "other.pid = 0;",
        "other.normalWindow = false; other.dialog = true;",
        "other.normalWindow = false; other.utility = true;",
        "delete other.frameGeometry;",
        "workspace.stackingOrder = [other];",
        "delete workspace.stackingOrder;",
        "workspace.stackingOrder = [];",
        "workspace.stackingOrder = [target, null];",
        "workspace.stackingOrder = [target, {}];",
        "workspace.stackingOrder = [target, target];",
        "Object.defineProperty(workspace, 'stackingOrder', {get() { throw Error(); }});",
        "other.minimized = true; target.minimized = true;",
        "other.minimized = true; workspace.activeWindow = other;",
        "other.minimized = true; delete target.frameGeometry;",
        "other.minimized = true; target.frameGeometry.width = Infinity;",
    ],
)
def test_check_points_rejects_unconfirmed_target(setup):
    assert "error" in execute(CHECK, STACK + setup)["response"]


@pytest.mark.parametrize("point", [[-5.51, 1], [4.5, 1], [0, 0.99], [0, 11]])
def test_check_points_rejects_outside_half_open_frame(point):
    request = CHECK | {"points": [point]}
    assert "error" in execute(request, STACK + "other.minimized = true;")["response"]


def test_check_points_skips_minimized_window_above():
    result = execute(CHECK, STACK + "other.minimized = true;")
    assert result["response"] == {"ok": True}
    assert result["restored"] == ["second"]


@pytest.mark.parametrize(
    "setup, expected",
    [
        ("workspace.cursorPos = {x:-200, y:0.25};", [-200, 0.25]),
        ("workspace.cursorPos = {x:NaN, y:1};", None),
        ("Object.defineProperty(workspace, 'cursorPos', {get() { throw Error(); }});", None),
        ("", None),
    ],
)
def test_workspace_check_points_rechecks_start_and_returns_cursor(monkeypatch, setup, expected):
    requests = []

    def check(action, **params):
        requests.append(dict(action=action, **params))
        return execute(requests[-1], STACK + "other.minimized = true;" + setup)["response"]

    monkeypatch.setattr(KWin, "operations", lambda self: OPERATIONS)
    monkeypatch.setattr(KWin, "request", staticmethod(check))
    ws = workspace.Workspace()
    ws.desktop = "here"
    win = workspace.Window("second", 42, 100, "editor", "Title", False)
    monkeypatch.setattr(workspace, "started", lambda pid: 101)
    with pytest.raises(RuntimeError):
        ws.check_points(win, CHECK["points"])
    assert not requests
    monkeypatch.setattr(workspace, "started", lambda pid: 100)
    assert ws.check_points(win, CHECK["points"]) == expected
    assert requests == [CHECK]


GEOMETRY = TARGET | {"action": "geometry"}


def test_geometry_and_pointer_share_logical_coordinates():
    region = [-5.5, 1, 10, 10]
    assert execute(GEOMETRY, STACK)["response"] == {"ok": True, "region": region}
    request = CHECK | {"geometry": True}
    assert "error" in execute(request, STACK)["response"]
    setup = STACK + "other.minimized = true; workspace.cursorPos = {x:-4.25, y:2};"
    assert execute(request, setup)["response"] == {"ok": True, "region": region, "cursor": [-4.25, 2]}


@pytest.mark.parametrize(
    "client,titlebar",
    [
        ("{x:100, y:28, width:800, height:572}", 28),
        ("{x:101, y:27.996, width:798, height:571}", 28),
        ("{x:100, y:0, width:800, height:600}", None),  # drawn by the application, or borderless
        ("{x:100, y:4, width:800, height:596}", None),  # only a resize border
        ("{x:20, y:28, width:800, height:572}", None),  # inconsistent, such as a video bridge
        ("{x:100, y:28, width:800, height:700}", None),
        ("{x:100, y:NaN, width:800, height:572}", None),
        ("undefined", None),
    ],
)
def test_titlebar_is_reported_only_when_the_compositor_draws_it(client, titlebar):
    setup = (
        STACK
        + "target.frameGeometry = {x:100, y:0, width:800, height:600}; other.minimized = true;"
        + f"target.clientGeometry = {client};"
    )
    for request in (GEOMETRY, TARGET | {"action": "window_region"}, CHECK | {"geometry": True, "points": [[110, 35]]}):
        response = execute(request, setup)["response"]
        assert response["ok"] and response["region"] == [100, 0, 800, 600]
        assert response.get("titlebar") == titlebar


@pytest.mark.parametrize(
    "change",
    [
        "workspace.activeWindow = other;",
        "target.minimized = true;",
        "target.hidden = true;",
        "target.opacity = 0;",
        "delete target.frameGeometry;",
        "target.frameGeometry.x = NaN;",
        "target.frameGeometry.height = 0;",
    ],
)
def test_geometry_requires_visible_focused_window_and_valid_frame(change):
    assert "error" in execute(GEOMETRY, STACK + change)["response"]


def test_monitors_preserve_logical_positions_without_listing_windows():
    setup = """
    delete workspace.windowList;
    workspace.screens = [
        {name:"DP-1", geometry:{x:0, y:0, width:1920, height:1080}},
        {name:"DP-2", geometry:{x:-1280, y:200, width:1280, height:720}}
    ];
    """
    assert execute({"action": "monitors"}, setup)["response"] == {
        "monitors": [
            {"name": "DP-1", "region": [0, 0, 1920, 1080]},
            {"name": "DP-2", "region": [-1280, 200, 1280, 720]},
        ]
    }


@pytest.mark.parametrize(
    "screens", ["undefined", "[]", "[{}]", "[{name:'DP-1'}]", "[{name:'', geometry:target.frameGeometry}]"]
)
def test_monitors_require_usable_outputs(screens):
    assert "error" in execute({"action": "monitors"}, STACK + f"workspace.screens = {screens};")["response"]


STACK_QUERY = {"action": "stack", "region": [-0.5, 6, 10, 10]}


@pytest.mark.parametrize("kind", ["normalWindow", "dialog", "utility"])
def test_stack_is_top_first_and_read_only(kind):
    setup = STACK + f"other.normalWindow = false; other.{kind} = true;"
    result = execute(STACK_QUERY, setup)
    assert result["active"] == "second"
    assert result["response"]["desktop"] == "here"
    assert [w["id"] for w in result["response"]["windows"]] == ["first", "second"]


@pytest.mark.parametrize(
    "change",
    [
        "other.minimized = true;",
        "other.hidden = true;",
        "other.opacity = 0;",
        "other.frameGeometry.x = 4.5;",
        "other.frameGeometry.y = 11;",
        "other.activities = ['play'];",
        "other.desktops = [{id:'there'}];",
        "other.managed = false;",
    ],
)
def test_stack_checks_visibility_scope_and_half_open_centres(change):
    result = execute(STACK_QUERY, STACK + change)
    assert [w["id"] for w in result["response"]["windows"]] == ["second"]


@pytest.mark.parametrize("stack", ["undefined", "[]"])
def test_stack_requires_known_order(stack):
    result = execute(STACK_QUERY, STACK + f"workspace.stackingOrder = {stack};")
    assert "error" in result["response"]


@pytest.mark.parametrize("region", [None, [], [1, 2, 3], [0, 0, 0, 5], [0, 0, True, 5], [0, 0, 4, float("inf")]])
def test_stack_requires_valid_region(region):
    with pytest.raises(ValueError):
        kwin_windows.validate(dict(STACK_QUERY, region=region))


def test_window_region_does_not_restore_or_focus():
    request = dict(TARGET, action="window_region")
    setup = STACK + "target.minimized = true; workspace.activeWindow = other;"
    assert execute(request, setup) == {
        "response": {"ok": True, "region": [-5.5, 1, 10, 10]},
        "closed": [],
        "restored": ["first"],
        "active": "first",
    }
    assert "error" in execute(dict(request, pid=40), setup)["response"]
    assert "error" in execute(request, setup + "target.frameGeometry.width = 0;")["response"]


def test_stack_catalog_keeps_top_order_with_minimized_last():
    setup = (
        STACK
        + """
    workspace.stackingOrder.push(
        {...target, internalId:"small", minimized:true},
        {...target, internalId:"hidden", hidden:true},
        {...target, internalId:"outside", minimized:true, frameGeometry: {...target.frameGeometry, x:100}},
        {...target, internalId:"recent", minimized:true, hidden:true}
    );
    """
    )
    result = execute(dict(STACK_QUERY, include_minimized=True), setup)
    assert [w["id"] for w in result["response"]["windows"]] == ["first", "second", "recent", "small"]
    assert result["active"] == "second"
    assert result["restored"] == ["first", "second"]
    with pytest.raises(ValueError):
        kwin_windows.validate(dict(STACK_QUERY, include_minimized=1))


CAPABILITIES = {"action": "capabilities"}
SCREEN = 'workspace.screens = [{name:"DP-1", geometry:target.frameGeometry}];'


def test_capabilities_read_only():
    result = execute(CAPABILITIES, STACK + SCREEN + "windows.forEach(Object.freeze); Object.freeze(workspace);")
    assert result == {
        "response": {
            "operations": [
                "list",
                "stack",
                "monitors",
                "window_region",
                "geometry",
                "check_points",
                "activate",
                "minimize",
                "close",
            ]
        },
        "active": "second",
        "restored": ["first", "second"],
        "closed": [],
    }
    with pytest.raises(ValueError):
        kwin_windows.validate(dict(CAPABILITIES, id="second"))


@pytest.mark.parametrize(
    "change, expected",
    [
        ("delete workspace.currentDesktop;", ["monitors"]),
        ("delete workspace.windowList;", ["stack", "monitors"]),
        ("delete workspace.activeWindow;", ["list", "stack", "monitors", "window_region", "minimize", "close"]),
        (
            "workspace.activeWindow = null; delete workspace.stackingOrder; workspace.screens = [];",
            ["list", "window_region", "geometry", "activate", "minimize", "close"],
        ),
        (
            "Object.defineProperty(workspace, 'stackingOrder', {get() { throw Error(); }});",
            ["list", "monitors", "window_region", "geometry", "activate", "minimize", "close"],
        ),
    ],
)
def test_degraded_capabilities(change, expected):
    assert execute(CAPABILITIES, STACK + SCREEN + change)["response"] == {"operations": expected}


@pytest.mark.parametrize("points", [[], [[0, 1, 2]], [[True, 1]], [["0", 2]], [None]])
def test_compositor_rejects_malformed_points(monkeypatch, points):
    monkeypatch.setattr(kwin_windows, "validate", lambda request: None)
    assert "error" in execute(dict(CHECK, points=points), STACK + "other.minimized = true;")["response"]


@pytest.mark.parametrize(
    "request_data, setup",
    [
        (dict(TARGET, action="activate"), "delete workspace.activeWindow;"),
        (TARGET, "delete workspace.windowList;"),
        (MINIMIZE, "delete workspace.currentDesktop;"),
        ({"action": "list"}, "workspace.windowList = () => { throw Error(); };"),
    ],
)
def test_unsupported_operation_fails_without_writes(request_data, setup):
    result = execute(request_data, setup)
    assert "error" in result["response"]
    assert result["closed"] == result["restored"] == []
    assert result["active"] is None
