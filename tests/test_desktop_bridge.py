"""Exercise the native desktop bridge without talking to KWin or a microphone."""

import io
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from clients.linux.scripts import desktop_bridge as bridge, workspace
from clients.linux.scripts.window_system import KWin, OPERATIONS


@pytest.fixture(autouse=True)
def operations(monkeypatch):
    monkeypatch.setattr(KWin, "operations", lambda self: OPERATIONS)


@pytest.fixture
def desktop(monkeypatch):
    data = {
        "desktop": "desk",
        "active": "a",
        "windows": [
            dict(id="a", pid=42, app="firefox", title="Page", x11=False),
            dict(id="b", pid=43, app="Freefall", title="GUI", x11=False),
            dict(id="c", pid=44, app="org.kde.xwaylandvideobridge", title="", x11=True),
        ],
    }
    monkeypatch.setattr(KWin, "request", staticmethod(lambda action: data))
    monkeypatch.setattr(workspace, "started", lambda pid: pid + 100)
    monkeypatch.setattr(bridge.Workspace, "focus", Mock())
    return data


def call(monkeypatch, capsys, request, raw=b""):
    stream = io.BytesIO(json.dumps(request).encode() + b"\n" + raw)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=stream))
    with patch.dict(os.environ):
        bridge.main()
    return json.loads(capsys.readouterr().out)


def test_list_and_focus(desktop, monkeypatch, capsys):
    reply = call(monkeypatch, capsys, dict(op="list", pid=43))
    (win,) = reply["windows"]
    assert reply["desktop"] == win["desktop"] == "desk"
    assert win["pid"] == 42 and win["start"] == 142
    win["app"] = "kate"
    request = dict(op="focus", window=win, text="Deschide un tab nou")
    assert call(monkeypatch, capsys, request) == {"browser": True, "text": "Deschide un tab nou"}
    bridge.Workspace.focus.assert_called_once()
    request["op"] = "check"
    assert call(monkeypatch, capsys, request)["browser"]
    desktop["active"] = "b"
    assert "error" in call(monkeypatch, capsys, request)
    bridge.Workspace.focus.assert_called_once()


@pytest.mark.parametrize(
    "change", [dict(desktop=None), dict(desktop="other"), dict(start=143), dict(id="b"), dict(pid=43)]
)
def test_stale_selection(desktop, change):
    (win,) = bridge.dispatch(dict(op="list", pid=43), None)["windows"]
    win.update(change)
    with pytest.raises((ValueError, RuntimeError)):
        bridge.dispatch(dict(op="focus", window=win), None)
    bridge.Workspace.focus.assert_not_called()


def test_frontend_requires_unique_pid(desktop):
    request = dict(op="frontend", pid=43)
    assert bridge.dispatch(request, None)["ok"]
    assert bridge.Workspace.focus.call_args.args[0].id == "b"
    desktop["windows"][0]["pid"] = 43
    with pytest.raises(RuntimeError):
        bridge.dispatch(request, None)
    bridge.Workspace.focus.assert_called_once()


def test_open_and_close(desktop, monkeypatch, capsys):
    def open_app(space, query):
        assert query == "firefox"
        print("progress")
        return space.windows()[0]

    monkeypatch.setattr(bridge.Workspace, "open", open_app)
    monkeypatch.setattr(bridge.Workspace, "close", lambda space, win: print("closed", win.id))
    win = call(monkeypatch, capsys, dict(op="open", query="firefox"))["window"]
    assert win["desktop"] == "desk"
    assert call(monkeypatch, capsys, dict(op="close", window=win)) == {"status": "closed a"}


def test_setup(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("FREEFALL_OWNER_TOKEN", "secret")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path))
    monkeypatch.delenv("FREEFALL_APP_ID", raising=False)
    install = bridge.voice.install_portal_entry

    def checked_install(env):
        assert "FREEFALL_OWNER_TOKEN" not in env
        install(env)

    monkeypatch.setattr(bridge.voice, "install_portal_entry", checked_install)
    assert call(monkeypatch, capsys, dict(op="setup")) == {"ok": True}

    assert (tmp_path / "applications/ai.freefall.app.desktop").is_file()


def test_voice_bounds(monkeypatch, capsys):
    model = Mock()
    monkeypatch.setattr(bridge.voice, "whisper", model)
    for size in (2, 8001, bridge.MAX_PCM + 2):
        assert "error" in call(monkeypatch, capsys, dict(op="voice"), bytes(size))
    model.assert_not_called()


def test_voice(monkeypatch, capsys):
    pytest.importorskip("numpy")
    model = Mock()
    model.transcribe.return_value = ([SimpleNamespace(text=" Salut\nlume ")], None)

    def load():
        print("progress")
        return model

    monkeypatch.setattr(bridge.voice, "whisper", load)
    assert call(monkeypatch, capsys, dict(op="voice"), b"\x00\x40" * 4000) == {"text": "Salut lume"}
    assert (model.transcribe.call_args.args[0] == 0.5).all()


@pytest.mark.parametrize("text", ["write\npress enter", "\x1fbrowser\twrite"])
def test_invalid_commands_do_not_focus(desktop, text, monkeypatch, capsys):
    (win,) = bridge.dispatch(dict(op="list", pid=43), None)["windows"]
    assert "error" in call(monkeypatch, capsys, dict(op="focus", window=win, text=text))
    bridge.Workspace.focus.assert_not_called()


@pytest.fixture
def intent(desktop, monkeypatch):
    desktop["windows"].extend(
        [
            dict(id="d", pid=45, app="org.kde.kate", title="Document", x11=False),
            dict(id="e", pid=46, app="kcalc", title="Calculator", x11=False),
        ]
    )
    monkeypatch.setattr(
        bridge.desktop_apps,
        "apps",
        lambda: [
            bridge.desktop_apps.App("org.kde.kate.desktop", "Kate"),
            bridge.desktop_apps.App("org.kde.dolphin.desktop", "Dolphin"),
        ],
    )

    def parse(text, window=None):
        return bridge.dispatch(dict(op="intent", pid=43, text=text, window=window), None)

    yield parse
    bridge.Workspace.focus.assert_not_called()


@pytest.mark.parametrize(
    "text",
    [
        "Deschide un tab nou",
        "Deschide google.com",
        "Click pe link",
        "Închide tabul",
        "Folosește tastatura",
        "Deschide Firefox și apoi caută ceva",
        "Închide KCalc, apoi Firefox",
        "Switch to Kate and close it",
        "Deschide Firefox acum",
        "Selectează 2",
    ],
)
def test_intent_preserves_tasks(intent, text):
    assert intent(text) == {"action": "task"}


def test_intent_is_read_only(intent, desktop):
    assert intent("Deschide Firefox.") == {"action": "open", "query": "Firefox"}
    assert intent("Pornește aplicația Dolphin") == {"action": "open", "query": "Dolphin"}
    windows = bridge.dispatch(dict(op="list", pid=43), None)["windows"]
    assert intent("Folosește Kate") == {"action": "select", "window": windows[1]}
    assert intent("Închide KCalc") == {"action": "close", "window": windows[2]}
    assert intent("Închide fereastra", windows[1]) == {"action": "close", "window": windows[1]}
    assert intent("Închide fereastra curentă", windows[1]) == {"action": "close", "window": windows[1]}
    desktop["windows"][3]["pid"] += 1
    with pytest.raises(RuntimeError):
        intent("Închide fereastra curentă", windows[1])


def test_intent_excludes_gui_and_ambiguous_names(intent, desktop):
    for text in ("Închide Freefall", "Open Freefall", "Treci la Freefall"):
        with pytest.raises(RuntimeError):
            intent(text)
    desktop["windows"].append(dict(id="f", pid=47, app="kcalc", title="Other", x11=True))
    with pytest.raises(RuntimeError):
        intent("Închide KCalc")


def test_browser_intent_needs_no_desktop_catalog(monkeypatch):
    monkeypatch.setattr(bridge.desktop_apps, "apps", Mock(side_effect=AssertionError))
    for text in ("Deschide un tab nou", "Deschide google.com", "Închide tabul"):
        assert bridge.dispatch(dict(op="intent", pid=43, text=text), None) == {"action": "task"}


def test_minimize_validates_before_and_after_selection(desktop, monkeypatch):
    desktop["windows"].append(dict(id="s", pid=47, app="spotify", title="Music", x11=False))
    monkeypatch.setattr(bridge.desktop_apps, "apps", lambda: [])
    minimize = Mock()
    monkeypatch.setattr(bridge.Workspace, "minimize", minimize)
    req = dict(op="intent", pid=43, can_minimize=True, text="minimizeaza fereastra spotify")
    action = bridge.dispatch(req, None)
    assert action["action"] == "minimize" and action["window"]["id"] == "s"
    win = action["window"]
    for text in [
        "Minimizează fereastra de Spotify.",
        "Minimizează Spotify",
        "minimize spotify",
        "Minimizează fereastra",
        "Minimizează",
    ]:
        assert bridge.dispatch(dict(req, text=text, window=win), None) == action
    for text in ["Minimizează Spotify și deschide Kate", "Minimizează Spotify, apoi deschide Firefox"]:
        assert bridge.dispatch(dict(req, text=text, window=win), None) == {"action": "task"}
    with pytest.raises(RuntimeError):
        bridge.dispatch(dict(req, text="Minimizează Freefall"), None)
    minimize.assert_not_called()
    actual = dict(op="minimize", pid=43, window=win)
    assert bridge.dispatch(actual, None) == {"minimized": True, "app": "spotify"}
    desktop["windows"][-1]["pid"] += 1
    with pytest.raises(RuntimeError):
        bridge.dispatch(actual, None)
    minimize.assert_called_once()
    bridge.Workspace.focus.assert_not_called()


def test_pointer_checks_active_window_and_returns_kde_position(desktop, monkeypatch):
    win = bridge.dispatch(dict(op="list", pid=43), None)["windows"][0]
    points = [[17.5, 23.5]]
    check = Mock(return_value=[12, 15])
    monkeypatch.setattr(bridge.Workspace, "check_points", check)
    req = dict(op="check", window=win, points=points)
    assert bridge.dispatch(req, None) == {"cursor": [12, 15]}
    assert check.call_args.args[-1] == points
    desktop["active"] = "b"
    with pytest.raises(RuntimeError):
        bridge.dispatch(req, None)
    check.assert_called_once()


def test_geometry_after_focus_and_during_pointer_check(desktop, monkeypatch):
    win = bridge.dispatch(dict(op="list", pid=43), None)["windows"][0]
    region = [-20.25, 10, 640, 480]
    calls = []

    def kwin(action, **params):
        if action == "list":
            return desktop
        bridge.Workspace.focus.assert_called_once()
        calls.append((action, params))
        return {"ok": True, "region": region, "cursor": [2, 20]}

    monkeypatch.setattr(KWin, "request", staticmethod(kwin))
    req = dict(op="focus", window=win, geometry=True)
    identity = dict(id="a", pid=42, desktop="desk")
    assert bridge.dispatch(req, None) == {"browser": True, "text": "", "region": region}
    assert calls == [("geometry", identity)]
    points = [[1, 11]]
    calls.clear()
    assert bridge.dispatch(dict(req, op="check", points=points), None) == {"region": region, "cursor": [2, 20]}
    assert calls == [("check_points", dict(identity, points=points, geometry=True))]


@pytest.mark.parametrize("region", [None, [], [0, 0, 0, 10], [0, False, 2, 2], [0, 0, 2, float("inf")]])
def test_requested_geometry_must_be_valid(desktop, monkeypatch, region):
    win = bridge.dispatch(dict(op="list", pid=43), None)["windows"][0]
    reply = {"ok": True} if region is None else {"ok": True, "region": region}
    monkeypatch.setattr(KWin, "request", staticmethod(lambda action, **kw: desktop if action == "list" else reply))
    with pytest.raises(RuntimeError):
        bridge.dispatch(dict(op="check", window=win, geometry=True), None)


def test_monitor_query_is_independent_of_window_selection(monkeypatch):
    output = {"name": "DP-1", "region": [0, 0, 1920, 1080]}
    kwin = Mock(return_value={"monitors": [output]})
    monkeypatch.setattr(KWin, "request", staticmethod(kwin))
    monkeypatch.setattr(bridge, "Workspace", Mock(side_effect=AssertionError))
    assert bridge.dispatch({"op": "monitors"}, None) == {"monitors": [output]}
    kwin.assert_called_once_with("monitors")
    for invalid in ([], [output, output], [dict(output, name=" ")], [dict(output, region=[0, 0, 1, -1])]):
        kwin.return_value = {"monitors": invalid}
        with pytest.raises(RuntimeError):
            bridge.dispatch({"op": "monitors"}, None)


def test_top_and_next_skip_frontend_and_overlay(desktop, monkeypatch):
    region = [-500, 0, 500, 500]
    request = dict(op="top", pid=43, desktop="desk", region=region)
    first, gui, overlay = desktop["windows"]
    desktop["windows"] = [gui, first, overlay]
    kwin = Mock(return_value=desktop)
    monkeypatch.setattr(KWin, "request", staticmethod(kwin))
    assert bridge.dispatch(request, None) == {"window": dict(first, start=142, desktop_file="", desktop="desk")}
    kwin.assert_called_once_with("stack", region=region, include_minimized=False)
    with pytest.raises(RuntimeError):
        bridge.dispatch(dict(request, next=True), None)
    desktop["windows"].append(dict(first, id="d"))
    assert bridge.dispatch(dict(request, next=True), None)["window"]["id"] == "d"
    for change in (dict(next=1), dict(pid=True), dict(desktop=""), dict(region=None)):
        with pytest.raises(ValueError):
            bridge.dispatch(request | change, None)
    with pytest.raises(RuntimeError):
        bridge.dispatch(dict(request, desktop="away"), None)
    desktop["windows"] = [gui, overlay]
    with pytest.raises(RuntimeError):
        bridge.dispatch(request, None)
    bridge.Workspace.focus.assert_not_called()


@pytest.mark.parametrize(
    "titlebar,kept", [(28, True), (27.5, True), (0, False), (480, False), (True, False), ("28", False)]
)
def test_geometry_forwards_only_a_plausible_titlebar(desktop, monkeypatch, titlebar, kept):
    win = bridge.dispatch(dict(op="list", pid=43), None)["windows"][0]
    reply = dict(ok=True, region=[0, 0, 640, 480], titlebar=titlebar)
    monkeypatch.setattr(KWin, "request", staticmethod(lambda action, **_: desktop if action == "list" else reply))
    result = bridge.dispatch(dict(op="focus", window=win, geometry=True), None)
    assert result.get("titlebar") == (titlebar if kept else None)


def test_window_region_checks_live_identity_and_eligibility(desktop, monkeypatch):
    win = bridge.dispatch(dict(op="list", pid=43), None)["windows"][0]
    request = dict(op="window_region", pid=43, window=win)
    region = [0, -100, 50, 100]
    kwin = Mock(side_effect=lambda action, **params: desktop if action == "list" else dict(ok=True, region=region))
    monkeypatch.setattr(KWin, "request", staticmethod(kwin))
    assert bridge.dispatch(request, None) == {"region": region}
    kwin.assert_called_with("window_region", id="a", pid=42, desktop="desk")
    for change in (dict(id="b", pid=43, start=143), dict(id="c", pid=44, start=144)):
        with pytest.raises(ValueError):
            bridge.dispatch(dict(request, window=win | change), None)
    with pytest.raises(RuntimeError):
        bridge.dispatch(dict(request, window=dict(win, start=143)), None)
    bridge.Workspace.focus.assert_not_called()


@pytest.mark.parametrize(
    "text",
    ["Schimbă pe Kate", "Schimba la fereastra Kate", "Comută la fereastra de Kate", "Comută pe fereastra de la Kate"],
)
def test_switch_by_name(intent, text):
    assert intent(text) == intent("Alege Kate")
    assert intent(text + " și apoi închide") == {"action": "task"}


@pytest.mark.parametrize(
    "text",
    [
        "Schimbă fereastra",
        "Următoarea fereastră!",
        "Treci la urmatoarea fereastra",
        "Comută între ferestre",
        "Next window",
        "Switch window",
    ],
)
def test_next_intent_requires_capability_and_entire_command(intent, text):
    assert intent(text) == {"action": "task"}
    request = dict(op="intent", pid=43, text=text, can_switch=True)
    assert bridge.dispatch(request, None) == {"action": "next"}
    assert bridge.dispatch(dict(request, text=text + " and close it"), None) == {"action": "task"}


@pytest.mark.parametrize("text", ["Deschide Firefox", "Deschide Kate"])
def test_open_existing_selects_for_guarded_switch(intent, text):
    request = dict(op="intent", pid=43, can_switch=True, text=text)
    assert bridge.dispatch(request, None) == intent("Alege " + text.split()[-1])


@pytest.mark.parametrize("text", ["Treci la Firefox", "Deschide Firefox"])
def test_browser_ambiguity_uses_shared_region_without_activation(desktop, intent, monkeypatch, text):
    desktop["windows"].append(dict(id="z", pid=48, app="org.mozilla.firefox", title="Other", x11=False))
    request = dict(op="intent", pid=43, can_switch=True, text=text)
    with pytest.raises(RuntimeError, match="mai multe ferestre"):
        bridge.dispatch(request, None)

    def geometry(space, win, *, require_active):
        assert require_active is False
        return {"region": [-10 if win.id == "z" else 90, 0, 20, 20]}

    monkeypatch.setattr(bridge.Workspace, "geometry", geometry)
    result = bridge.dispatch(dict(request, region=[0, 0, 100, 100]), None)
    assert result["action"] == "select"
    assert result["window"]["id"] == "z"
    with pytest.raises(RuntimeError, match="zona partajată"):
        bridge.dispatch(dict(request, region=[1, 0, 99, 100]), None)


def test_open_matches_one_running_browser_with_multiple_installations(intent, monkeypatch):
    monkeypatch.setattr(
        bridge.desktop_apps,
        "apps",
        lambda: [
            bridge.desktop_apps.App("firefox.desktop", "Firefox"),
            bridge.desktop_apps.App("org.mozilla.firefox.desktop", "Firefox"),
        ],
    )
    request = dict(op="intent", pid=43, can_switch=True, text="Deschide Firefox")
    result = bridge.dispatch(request, None)
    assert result["action"] == "select"
    assert result["window"]["id"] == "a"


def test_generic_browser_request_is_left_to_brain(intent, monkeypatch):
    monkeypatch.setattr(bridge.desktop_apps, "default_browser", Mock(return_value="firefox.desktop"))
    for text in ("Deschide browserul", "Adu browserul în prim-plan", "Open the browser"):
        assert bridge.dispatch(dict(op="intent", pid=43, can_switch=True, text=text), None) == {"action": "task"}
    bridge.desktop_apps.default_browser.assert_not_called()


@pytest.mark.parametrize("default", ["org.mozilla.firefox.desktop", None])
def test_catalog_is_scoped_read_only_and_preserves_order(desktop, monkeypatch, default):
    desktop["windows"].append(dict(id="s", pid=47, app="spotify", title="Music", x11=False))
    expected = bridge.dispatch(dict(op="list", pid=43), None)["windows"]
    monkeypatch.setattr(bridge.desktop_apps, "default_browser", Mock(return_value=default))
    kwin = Mock(return_value=desktop)
    monkeypatch.setattr(KWin, "request", staticmethod(kwin))
    request = dict(op="catalog", pid=43, region=[-800, 0, 800, 600], desktop="desk")
    assert bridge.dispatch(request, None) == {"windows": expected, "default_browser": default}
    kwin.assert_called_once_with("stack", region=request["region"], include_minimized=True)
    with pytest.raises(RuntimeError):
        bridge.dispatch(dict(request, desktop="away"), None)
    for change in (dict(pid=False), dict(desktop=""), dict(region=[0, 0, 0, 1])):
        with pytest.raises(ValueError):
            bridge.dispatch(request | change, None)
    bridge.Workspace.focus.assert_not_called()


def test_running_default_browser_waits_for_monitor_check(desktop, monkeypatch):
    app = bridge.desktop_apps.App("firefox.desktop", "Firefox")
    monkeypatch.setattr(bridge.desktop_apps, "apps", lambda: [app])
    activate = Mock()
    monkeypatch.setattr(workspace.Workspace, "request", activate)
    result = bridge.dispatch(dict(op="open", query=app.id, defer_focus=True), None)
    assert result["window"]["id"] == "a"
    activate.assert_not_called()


def test_show_switches_between_two_windows_by_identity_without_closing_either(monkeypatch):
    from freefall.brain.desktop import resolve_desktop

    region = [2048, 0, 1920, 1080]
    state = dict(
        desktop="desk",
        active="player",
        windows=[
            dict(id="player", pid=42, app="spotify", title="Music", x11=False),
            dict(id="web", pid=43, app="firefox", title="Page", x11=False),
        ],
    )
    activations = []

    def kwin(action, **kw):
        if action in ("list", "stack"):
            return state
        if action == "activate":
            activations.append(kw["id"])
            state["active"] = kw["id"]
            state["windows"].reverse()
            return {"ok": True}
        assert action == "geometry" and kw["id"] == state["active"]
        return {"ok": True, "region": region}

    monkeypatch.setattr(KWin, "request", staticmethod(kwin))
    monkeypatch.setattr(workspace, "started", lambda pid: pid + 100)
    monkeypatch.setattr(bridge.desktop_apps, "default_browser", lambda: None)
    for text, expected in [("arata-mi fereastra firefox", "web"), ("Arată-mi Spotify", "player")]:
        catalog = bridge.dispatch(dict(op="catalog", region=region, pid=99, desktop="desk"), None)
        windows = catalog["windows"]
        assert windows[0]["id"] == state["active"]
        reply = resolve_desktop(dict(request_id="r", text=text, apps=[w["app"] for w in windows], selected=0))
        assert reply["action"] == "focus"
        target = windows[reply["index"]]
        result = bridge.dispatch(dict(op="focus", window=target, geometry=True), None)
        assert result["region"] == region and state["active"] == expected
        assert {w["id"] for w in state["windows"]} == {"web", "player"}
    assert activations == ["web", "player"]


@pytest.fixture
def dialogs(desktop, monkeypatch):
    """`a` has a dialog, which has its own dialog. The others only look related."""
    windows = desktop["windows"]
    windows += [
        dict(id="child", pid=42, app="firefox", title="Save", x11=False, parent="a"),
        dict(id="nested", pid=42, app="firefox", title="Replace?", x11=False, parent="child"),
        dict(id="sibling", pid=42, app="firefox", title="Other page", x11=False, parent=""),
        dict(id="foreign", pid=50, app="other", title="Fake", x11=False, parent="a"),
        dict(id="loop", pid=42, app="firefox", title="Loop", x11=False, parent="loop"),
    ]
    regions = {"a": [0, 0, 800, 600], "child": [100, 100, 400, 200], "nested": [150, 150, 200, 100]}
    calls = []

    def kwin(action, **params):
        if action == "list":
            return desktop
        calls.append((action, params["id"]))
        reply = {"ok": True, "region": regions[params["id"]]}
        return reply | ({"cursor": [1, 2]} if action == "check_points" else {})

    monkeypatch.setattr(KWin, "request", staticmethod(kwin))
    win = bridge.dispatch(dict(op="list", pid=43), None)["windows"][0]
    return desktop, win, calls


@pytest.mark.parametrize("active", ["child", "nested"])
def test_input_reaches_a_dialog_of_the_selected_window(dialogs, active):
    desktop, win, calls = dialogs
    desktop["active"] = active
    reply = bridge.dispatch(dict(op="check", window=win, geometry=True, points=[[160, 160]]), None)
    # The client still compares the selected window with its original place.
    assert reply["region"] == [0, 0, 800, 600]
    assert reply["dialog"]["id"] == active and reply["dialog"]["region"][0] >= 100
    assert reply["cursor"] == [1, 2] and reply["title"] == "Page"
    # The point is confirmed in the dialog, which receives the click.
    assert calls == [("check_points", active), ("window_region", "a")]


@pytest.mark.parametrize("active", ["sibling", "foreign", "loop", "b", "", None])
def test_other_windows_in_front_still_block_input(dialogs, active):
    desktop, win, calls = dialogs
    desktop["active"] = active
    for extra in ({}, {"points": [[160, 160]]}, {"verify": True}):
        with pytest.raises(RuntimeError, match="prim-plan"):
            bridge.dispatch(dict(op="check", window=win, geometry=True, **extra), None)
    assert not calls


def test_approval_returns_to_the_same_dialog_only_if_it_belongs_to_the_window(dialogs):
    desktop, win, _ = dialogs
    desktop["active"] = "child"
    dialog = bridge.dispatch(dict(op="check", window=win, geometry=True), None)["dialog"]
    reply = bridge.dispatch(dict(op="focus", window=win, dialog=dialog, geometry=True), None)
    assert bridge.Workspace.focus.call_args.args[0].id == reply["dialog"]["id"] == "child"
    bridge.Workspace.focus.reset_mock()
    for other, pid in (("sibling", 42), ("foreign", 50)):
        with pytest.raises(RuntimeError, match="aparține"):
            bridge.dispatch(dict(op="focus", window=win, dialog=dict(dialog, id=other, pid=pid, start=pid + 100)), None)
    bridge.Workspace.focus.assert_not_called()
