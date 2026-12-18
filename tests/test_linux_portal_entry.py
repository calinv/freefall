"""Portal identity for launches from the Linux source checkout."""

import shutil
import subprocess
from unittest.mock import MagicMock

import pytest

from clients.linux.scripts import voice

ENTRY = "applications/ai.freefall.app.desktop"


@pytest.fixture
def env(tmp_path):
    return {
        "HOME": str(tmp_path),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_DATA_DIRS": f"{tmp_path}/first:{tmp_path}/second",
        "WAYLAND_DISPLAY": "wayland-0",
    }


@pytest.mark.parametrize(
    ("mode", "settings", "expected"),
    [
        ("drive", {}, True),
        ("drive", {"WAYLAND_DISPLAY": "", "XDG_SESSION_TYPE": "Wayland"}, True),
        ("drive", {"WAYLAND_DISPLAY": "", "XDG_SESSION_TYPE": "x11"}, False),
        ("drive", {"FREEFALL_APP_ID": "org.example.App"}, False),
        ("background", {}, True),
        ("guide", {}, False),
        ("dry-run", {}, False),
    ],
)
def test_entry_before_launch(monkeypatch, tmp_path, env, mode, settings, expected):
    env.update(settings)
    target = tmp_path / "data" / ENTRY

    def launch(*args, **kwargs):
        assert target.exists() is expected
        proc = MagicMock()
        proc.__enter__.return_value.stdout.readline.return_value = "ready\n"
        return proc

    monkeypatch.setattr(voice.subprocess, "Popen", launch)
    with voice.client_session(["freefall-linux", "--mode", mode], env):
        pass


@pytest.mark.parametrize("base", ["data", "second"])
def test_preserve_installed_entry(tmp_path, env, base):
    existing = tmp_path / base / ENTRY
    existing.parent.mkdir(parents=True)
    existing.write_text("existing")
    voice.install_portal_entry(env)
    assert existing.read_text() == "existing"
    assert list(tmp_path.glob(f"*/{ENTRY}")) == [existing]


def test_exec_escaping(tmp_path, env, monkeypatch):
    del env["XDG_DATA_HOME"]
    path = tmp_path / 'repo %f "$`\\'
    monkeypatch.setattr(voice, "__file__", str(path / "voice.py"))
    voice.install_portal_entry(env)
    target = tmp_path / ".local/share" / ENTRY
    lines = target.read_text().splitlines()
    assert "Terminal=true" in lines
    assert f'Exec="{tmp_path}/' + r'repo %%f \\"\\$\\`\\\\/console.sh"' in lines
    if shutil.which("desktop-file-validate"):
        subprocess.run(["desktop-file-validate", target], check=True)
