"""Simulate a non-KWin desktop without global input or a session bus."""

import io
from unittest.mock import Mock

import pytest

from clients.linux.scripts import console, desktop_bridge, workspace
from clients.linux.scripts.window_system import OPERATIONS, KWin


class Desktop:
    name = "fixture"

    def __init__(self):
        self.supported = OPERATIONS
        self.calls = []
        self.active = "other"

    def operations(self):
        return self.supported

    def request(self, action, **params):
        self.calls.append(action)
        assert action in self.supported
        if action == "list":
            return {
                "desktop": "desk",
                "active": self.active,
                "windows": [
                    dict(id="target", pid=42, app="Editor", title="Document", x11=False),
                    dict(id="other", pid=43, app="Viewer", title="Document", x11=False),
                ],
            }
        if action == "activate":
            self.active = params["id"]
            return {"ok": True}
        if action in ("geometry", "window_region", "check_points"):
            return {"ok": True, "region": [-100, 0, 100, 80], "cursor": [-50, 40]}
        if action == "monitors":
            return {"monitors": [{"name": "output", "region": [-100, 0, 100, 80]}]}
        raise AssertionError(action)

    def dispatch(self, op, **params):
        return desktop_bridge.dispatch(dict(op=op, pid=99, **params), None, system=self)


@pytest.fixture
def system(monkeypatch):
    monkeypatch.setattr(workspace, "started", lambda pid: pid + 100)
    monkeypatch.setattr(workspace.time, "sleep", lambda _: None)
    return Desktop()


def test_enumeration_is_independent_of_control(system):
    system.supported = frozenset({"list", "monitors"})
    assert system.dispatch("capabilities") == {"backend": "fixture", "operations": ["list", "monitors"]}
    assert system.dispatch("monitors")["monitors"][0]["name"] == "output"
    win = system.dispatch("list")["windows"][0]
    with pytest.raises(RuntimeError, match="activate"):
        system.dispatch("focus", window=win, geometry=True)
    with pytest.raises(RuntimeError, match="activate"):
        system.dispatch("open", query="Editor")
    assert system.active == "other"
    assert system.calls == ["monitors", "list", "list"]


def test_revoke_control_between_selection_and_command_never_submits_input(system):
    cli = console.Console(system=system)
    cli.space.show()
    cli.client = Mock(stdin=io.StringIO())
    cli.client.poll.return_value = None
    cli.command("1")
    system.supported -= {"activate"}
    client = cli.client
    with pytest.raises(RuntimeError, match="activate"):
        cli.command("Apasă Enter")
    assert client.stdin.getvalue() == ""
    assert cli.client is cli.selected is None
    assert "activate" not in system.calls
    cli.command("/workspace")
    assert cli.space.system is system


def test_missing_activation_blocks_visual_authorization(system):
    system.supported = frozenset({"list"})
    cli = console.Console(system=system)
    cli.connect = Mock(side_effect=AssertionError)
    cli.space.show()
    with pytest.raises(RuntimeError, match="activate"):
        cli.command("1")
    cli.connect.assert_not_called()


def test_no_click_when_pointer_checks_disappear_or_focus_changes(system):
    win = system.dispatch("list")["windows"][0]
    assert system.dispatch("focus", window=win, geometry=True)["region"] == [-100, 0, 100, 80]
    check = dict(window=win, geometry=True, points=[[-50, 40]])
    assert system.dispatch("check", **check)["cursor"] == [-50, 40]
    system.supported -= {"check_points"}
    with pytest.raises(RuntimeError, match="check_points"):
        system.dispatch("check", **check)
    system.active = "other"
    system.supported = OPERATIONS
    with pytest.raises(RuntimeError, match="prim-plan"):
        system.dispatch("check", **check)
    assert system.calls.count("check_points") == 1


@pytest.mark.parametrize("op, text", [("minimize", "Minimizează Editor"), ("close", "Închide Editor")])
def test_unsupported_window_action_cannot_turn_into_visual_request(system, op, text):
    system.supported -= {op}
    with pytest.raises(RuntimeError, match=op):
        system.dispatch("intent", text=text, can_minimize=True)
    assert system.dispatch("intent", text="Închide tabul") == {"action": "task"}
    assert not system.calls


@pytest.mark.parametrize("names", [None, "list", ["list", 0], ["list", {}]])
def test_invalid_discovery_does_not_grant_control(names):
    system = KWin()
    system.request = Mock(return_value={"operations": names})
    with pytest.raises(RuntimeError):
        system.operations()


def test_accessibility_check_takes_live_title_and_rechecks_focus_and_point(system):
    win = system.dispatch("list")["windows"][0] | {"title": "stale"}
    system.active = "target"
    reply = system.dispatch("check", window=win, verify=True)
    assert reply == {"title": "Document", "region": [-100, 0, 100, 80]}
    system.dispatch("check", window=win, verify=True, points=[[-50, 40]])
    assert system.calls[-1] == "check_points"
    system.active = "other"
    with pytest.raises(RuntimeError, match="prim-plan"):
        system.dispatch("check", window=win, verify=True)
    assert system.calls[-1] == "list"
