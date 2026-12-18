"""Desktop discovery and launching without a live desktop session."""

from unittest.mock import Mock

import pytest

from clients.linux.scripts import desktop_apps as desktop


def entry(id, name, *, hidden=False, visible=True):
    app = Mock()
    app.get_id.return_value = id
    app.get_name.return_value = name
    app.get_string.return_value = name
    app.get_is_hidden.return_value = hidden
    app.should_show.return_value = visible
    return app


def test_discovery(monkeypatch, capsys):
    calculator = entry("org.gnome.Calculator.desktop", "Calculátor")
    calculator.get_string.return_value = "Calculator"
    entries = [
        entry("spotify.desktop", "Spotify"),
        calculator,
        entry("hidden.desktop", "Hidden", hidden=True),
        entry("private.desktop", "Private", visible=False),
        entry("/tmp/file.desktop", "File"),
    ]
    desktop._desktop(entries, None)
    monkeypatch.setattr(desktop, "_run", Mock(return_value=capsys.readouterr().out))
    apps = desktop.apps()
    assert [app.name for app in apps] == ["Calculátor", "Spotify"]
    assert desktop.matches(" CALCULATOR ", apps) == [apps[0]]
    assert desktop.matches("spotify", apps) == [apps[1]]
    for app in entries:
        app.launch.assert_not_called()


def test_exact_names_and_ambiguity():
    first = desktop.App("firefox.desktop", "Mozilla Firefox")
    second = desktop.App("org.mozilla.firefox.desktop", "Firefox Web Browser")
    apps = [first, second]
    assert desktop.matches("Firefox", apps) == apps
    assert desktop.matches("mozilla  firefox", apps) == apps
    assert desktop.matches("org.mozilla.firefox.desktop", apps) == [second]
    assert desktop.matches("Fire", apps) == []
    assert desktop.matches("ȘTIINȚĂ", [desktop.App("science.desktop", "Știință")])
    assert desktop.matches("stiinta", [desktop.App("science.desktop", "Știință")])


@pytest.mark.parametrize(
    "query", ["", "/tmp/file.desktop", "--help", "Firefox -p", "https://example.org", "x;id", "$(x)", "a\nb"]
)
def test_non_names_rejected_even_if_an_alias_matches(query):
    assert desktop.matches(query, [desktop.App("test.desktop", "Test", (query,))]) == []


def test_launch_only_visible_desktop_id(monkeypatch):
    run = Mock()
    monkeypatch.setattr(desktop.subprocess, "run", run)
    with pytest.raises(RuntimeError):
        desktop.App("/tmp/file.desktop", "Test").open()
    run.assert_not_called()
    app = desktop.App("org.spotify.Client.desktop", "Spotify")
    app.open()
    assert run.call_args.args[0] == ["/usr/bin/python3", "-I", desktop.__file__, app.id]
    other = entry("other.desktop", "Spotify")
    selected = entry(app.id, "Spotify")
    desktop._desktop([other, selected], app.id)
    other.launch.assert_not_called()
    selected.launch.assert_called_once_with([], None)
    hidden = entry(app.id, "Spotify", visible=False)
    with pytest.raises(SystemExit):
        desktop._desktop([hidden], app.id)
    hidden.launch.assert_not_called()


def test_missing_system_python(monkeypatch):
    monkeypatch.setattr(desktop.subprocess, "run", Mock(side_effect=FileNotFoundError()))
    with pytest.raises(RuntimeError, match="python3-gi"):
        desktop.apps()
    with pytest.raises(RuntimeError, match="porni"):
        desktop.App("spotify.desktop", "Spotify").open()


@pytest.mark.parametrize("identifier", ["", "/tmp/file.desktop", "Firefox"])
def test_default_browser_requires_visible_desktop_id(monkeypatch, identifier):
    monkeypatch.setattr(desktop, "_run", Mock(return_value=identifier))
    assert desktop.default_browser() is None


def test_default_browser_hidden_or_unavailable(monkeypatch):
    assert not desktop._visible_id(entry("hidden.desktop", "Hidden", hidden=True))
    assert not desktop._visible_id(entry("private.desktop", "Private", visible=False))
    assert not desktop._visible_id(None)
    monkeypatch.setattr(desktop, "_run", Mock(side_effect=RuntimeError))
    assert desktop.default_browser() is None


def test_default_browser_discovery_only_reads_gio(monkeypatch):
    app = entry("firefox.desktop", "Firefox")
    run = Mock(return_value=Mock(stdout=desktop._visible_id(app) + "\n"))
    monkeypatch.setattr(desktop.subprocess, "run", run)
    assert desktop.default_browser() == "firefox.desktop"
    app.launch.assert_not_called()
    run.assert_called_once()
    assert run.call_args.args[0][-1] == "--default-browser"
    assert run.call_args.kwargs["stdout"] == desktop.subprocess.PIPE
