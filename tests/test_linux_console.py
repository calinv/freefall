"""Desktop identity, user input and sharing lifetime without a graphical session."""

from contextlib import contextmanager
import io
from unittest.mock import Mock, patch

import pytest

from clients.linux.scripts import console, workspace
from clients.linux.scripts.window_system import KWin, OPERATIONS
from clients.linux.scripts.desktop_apps import App
from freefall.server.interactive import visual_shortcut


@pytest.fixture
def desktop(monkeypatch):
    state = {
        "desktop": "one",
        "active": "",
        "windows": [
            dict(id="a", pid=42, app="firefox", title="Tab", x11=False),
            dict(id="b", pid=43, app="kate", title="Note", x11=False),
        ],
    }

    def kwin(action, **kw):
        if action == "list":
            return state
        assert kw["desktop"] == state["desktop"]
        if action == "activate":
            state["active"] = kw["id"]
        else:
            assert action == "close"
            state["windows"] = [w for w in state["windows"] if w["id"] != kw["id"]]
        return {"ok": True}

    monkeypatch.setattr(KWin, "operations", lambda self: OPERATIONS)
    monkeypatch.setattr(KWin, "request", staticmethod(kwin))
    monkeypatch.setattr(workspace, "started", lambda pid: pid + 100)
    monkeypatch.setattr(workspace.time, "sleep", lambda _: None)
    monkeypatch.setattr(workspace.desktop_apps, "apps", lambda: [App("firefox.desktop", "Firefox")])
    return state


@pytest.fixture
def control(desktop, monkeypatch):
    sessions = []

    @contextmanager
    def connect(cmd, env):
        session = Mock(stdin=io.StringIO(), stdout=io.StringIO("ready\n" * 10))
        session.poll.return_value = None
        sessions.append((cmd, env, session))
        try:
            yield session
        finally:
            session.close()

    monkeypatch.setattr(console.voice, "client_session", connect)
    control = console.Console()
    control.brain = ("ws://127.0.0.1:1234/v1/session", {})
    control.space.show()
    with control.sharing:
        yield control, sessions


def test_monitor_shared_once_across_input_modes_requests_and_apps(control):
    ui, sessions = control
    ui.command("Deschide Firefox")
    assert sessions[0][2].stdin.getvalue() == ""
    ui.command("Deschide un tab nou")
    ui.command("/voce")
    assert ui.mode == "voice"
    ui.command("Folosește Kate")
    ui.command("Apasă Ctrl+N")
    ui.command("/text")
    ui.command("Închide Kate.")
    assert not ui.selected
    ui.command("/alege 1")
    ui.command("Închide tabul")
    ((cmd, env, session),) = sessions
    assert "--interactive-visual" in cmd and "--private" not in cmd
    assert "FREEFALL_WINDOW_TITLE" not in env
    assert session.stdin.getvalue().splitlines() == [
        console.BROWSER_REQUEST + "Deschide un tab nou",
        "Apasă Ctrl+N",
        console.BROWSER_REQUEST + "Închide tabul",
    ]
    assert ui.mode == "text"
    session.close.assert_not_called()
    ui.command("/stop")
    session.close.assert_called_once()


def test_new_tab_requests_are_forwarded_verbatim(control):
    ui, sessions = control
    ui.command("1")
    ui.command("Deschide o filă nouă.")
    more = "Deschide un tab nou și caută ceva"
    ui.command(more)
    ui.command("Folosește Kate")
    ui.command("Deschide un tab nou")
    assert sessions[0][2].stdin.getvalue().splitlines() == [
        console.BROWSER_REQUEST + "Deschide o filă nouă.",
        console.BROWSER_REQUEST + more,
        "Deschide un tab nou",
    ]
    assert visual_shortcut("Deschide o filă nouă.") is None


def test_private_rebinds_only_on_new_target(control, desktop):
    ui, sessions = control
    ui.private = True
    ui.command("1")
    assert sessions[0][2].stdin.getvalue() == ""
    ui.command("Fă ceva")
    desktop["windows"][0]["title"] = "New"
    ui.command("Folosește Firefox")
    ui.command("Încă o dată")
    assert len(sessions) == 1
    ui.command("Folosește Kate")
    assert len(sessions) == 2
    sessions[0][2].close.assert_called_once()
    ui.command("Apasă Plus")
    cmd, env, _ = sessions[1]
    assert "--interactive-window" in cmd and "pid:43" in cmd
    assert env["FREEFALL_WINDOW_TITLE"] == "Note" and env["FREEFALL_WINDOW_START"] == "143"


def test_number_not_retargeted_after_reorder_or_process_reuse(control, desktop):
    ui, _ = control
    desktop["windows"].reverse()
    ui.command("/alege 1")
    assert ui.selected.id == "a"
    with patch.object(workspace, "started", return_value=777), pytest.raises(RuntimeError):
        ui.command("Închide fereastra")
    assert len(desktop["windows"]) == 2


def test_no_stale_window_control_across_workspaces(control, desktop):
    ui, sessions = control
    ui.command("1")
    desktop["desktop"] = "two"
    for text in ["Apasă Plus", "Închide Firefox", "Deschide Kate"]:
        with pytest.raises(RuntimeError):
            ui.command(text)
    assert len(desktop["windows"]) == 2
    assert sessions[0][2].stdin.getvalue() == ""
    sessions[0][2].close.assert_called_once()
    ui.command("/workspace")
    assert not ui.selected
    assert ui.space.desktop == "two"


def test_ambiguous_window_never_closes_all_instances(control, desktop):
    ui, _ = control
    desktop["windows"].append(dict(desktop["windows"][0], id="c"))
    with pytest.raises(RuntimeError, match="mai multe"):
        ui.command("Închide Firefox")
    ui.command("Închide fereastra 1")
    assert {win["id"] for win in desktop["windows"]} == {"b", "c"}


def test_cannot_execute_an_arbitrary_launch_string(control):
    ui, sessions = control
    with pytest.raises(RuntimeError):
        ui.command("Deschide /bin/echo HELLO")
    assert not sessions


def test_transcript_and_keyboard_share_the_same_client(control, monkeypatch):
    ui, sessions = control
    monkeypatch.setattr(console.voice, "transcribe", lambda: "Apasă tasta A")
    monkeypatch.setattr("builtins.input", Mock(side_effect=["1", "/voce", "", "", "/text", "Salut", "/iesire"]))
    with pytest.raises(EOFError):
        ui.run()
    ((_, _, session),) = sessions
    assert session.stdin.getvalue() == "\x1fbrowser\tApasă tasta A\n\x1fbrowser\tSalut\n"


@pytest.mark.parametrize("reply, verb", [("DA\n", "approve"), ("\n", "deny"), ("da\n", "deny")])
def test_confirmation_is_bound_to_a_single_request(control, reply, verb):
    ui, _ = control
    ui.command("2")
    ui.command("Apasă 2")
    key = "a" * 32
    ui.client.stdout = io.StringIO(f"confirm {key} type text\nready\n")
    with (
        patch("builtins.open", return_value=io.StringIO(reply)),
        patch.object(console.select, "select", return_value=([1], [], [])),
    ):
        ui.command("Scrie text")
    assert ui.client.stdin.getvalue().endswith(f"{verb} {key}\n")


def test_only_explicit_key_commands_match_shortcuts():
    assert visual_shortcut("press 8").keys == ("8",)
    assert visual_shortcut("press ctrl+t").keys == ("control", "t")
    for request in (
        "Apasă tasta 8",
        "Apasă Ctrl+N.",
        "Scrie „Maria”",
        'type "Maria"',
        "Apasă Plus",
        "Dă click pe 7",
        "Apasă tasta 8 apoi adună 2",
        'Scrie "Maria" în formular',
    ):
        assert visual_shortcut(request) is None


def test_explicit_physical_keyboard_is_not_an_app_switch(control):
    ui, sessions = control
    ui.command("1")
    text = "Folosește tastatura fizică pentru a apăsa tasta 8 o singură dată."
    ui.command(text)
    assert sessions[0][2].stdin.getvalue() == console.BROWSER_REQUEST + text + "\n"
    assert visual_shortcut(text) is None


def test_native_wayland_window_matches_application_desktop_id(control, desktop, monkeypatch):
    ui, _ = control
    desktop["windows"][1]["app"] = "org.kde.kate"
    monkeypatch.setattr(workspace.desktop_apps, "apps", lambda: [App("org.kde.kate.desktop", "Kate")])
    ui.command("Folosește Kate")
    assert ui.selected.id == "b"
    ui.command("Închide Kate")
    assert [w["id"] for w in desktop["windows"]] == ["a"]


@pytest.mark.parametrize("private", [False, True])
def test_open_restores_terminal_before_consent_and_after_portal(control, desktop, private):
    ui, sessions = control
    ui.private = private
    ui.terminal = ui.space.menu[1]
    connect = ui.connect

    def consent(win):
        assert desktop["active"] == ui.terminal.id
        assert ui.selected is None
        connect(win)
        desktop["active"] = win.id

    with patch.object(ui, "connect", consent):
        ui.command("Deschide Firefox")
    assert desktop["active"] == ui.terminal.id
    assert sessions[0][2].stdin.getvalue() == ""


def test_cancel_prevents_combined_request_and_allows_retry(control):
    ui, sessions = control
    with patch.object(console.voice, "client_session", side_effect=SystemExit), pytest.raises(SystemExit):
        ui.command("Deschide Firefox apoi apasă Enter")
    assert ui.selected is ui.client is None
    with pytest.raises(RuntimeError, match="Alege întâi"):
        ui.command("Apasă Enter")
    assert not sessions
    ui.command("1")
    assert ui.client is sessions[0][2]


def test_stale_during_consent_stops_session_before_combined_request(control, desktop):
    ui, sessions = control
    connect = ui.connect

    def consent(win):
        connect(win)
        desktop["windows"].pop(0)

    with patch.object(ui, "connect", consent), pytest.raises(RuntimeError, match="nu mai este"):
        ui.command("Deschide Firefox apoi apasă Enter")
    assert ui.selected is ui.client is None
    assert sessions[0][2].stdin.getvalue() == ""
    sessions[0][2].close.assert_called_once()


def test_dead_client_reconnects_only_on_selection(control):
    ui, sessions = control
    ui.command("1")
    ui.client.poll.return_value = 1
    with pytest.raises(RuntimeError, match="Sesiunea"):
        ui.command("Apasă Enter")
    assert len(sessions) == 1
    assert ui.selected is ui.client is None
    ui.command("2")
    assert ui.client is sessions[1][2]


def test_console_itself_cannot_start_sharing(control):
    ui, sessions = control
    ui.terminal = ui.space.menu[0]
    with pytest.raises(RuntimeError, match="consola"):
        ui.command("/alege 1")
    assert not sessions


def test_portal_failure_restores_terminal(control, desktop):
    ui, _ = control
    ui.terminal = ui.space.menu[1]

    def cancel(win):
        desktop["active"] = win.id
        raise SystemExit("refuz")

    with patch.object(ui, "connect", cancel), pytest.raises(SystemExit, match="refuz"):
        ui.command("Deschide Firefox")
    assert desktop["active"] == ui.terminal.id
    assert ui.selected is ui.client is None


def test_browser_marker_tracks_focus_and_cannot_be_injected(control):
    ui, sessions = control
    ui.command("1")
    ui.command("Deschide google.com")
    ui.command("Folosește Kate")
    with pytest.raises(RuntimeError, match="control"):
        ui.task(console.BROWSER_REQUEST + "Deschide google.com")
    ui.command("Navighează la google.com")
    assert sessions[0][2].stdin.getvalue().splitlines() == [
        "\x1fbrowser\tDeschide google.com",
        "Navighează la google.com",
    ]
