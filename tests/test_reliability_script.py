"""The reliability tool judges runs from evidence. Its rules need no display."""

import importlib.util
from pathlib import Path
import sys

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts/reliability.py"


@pytest.fixture(scope="module")
def tool():
    spec = importlib.util.spec_from_file_location("reliability", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    del sys.modules[spec.name]


def scenario(tool, name):
    return next(s for s in tool.SCENARIOS if s.name == name)


@pytest.mark.parametrize(
    "name,title,good",
    [
        ("dolphin-deschide", "Facturi — Dolphin", True),
        ("dolphin-deschide", "acte — Dolphin", False),
        ("web-clicuri", "Freefall • 2 • — Mozilla Firefox", True),
        ("web-clicuri", "Freefall • 3 • — Mozilla Firefox", False),
        ("web-formular", "Freefall • 1 • Luca — Mozilla Firefox", True),
        ("web-formular", "Freefall • 1 • LucaLuca — Mozilla Firefox", False),
        ("player-redare", "Player x2112 — Mozilla Firefox", True),
        ("player-redare", "Player x202 — Mozilla Firefox", False),  # next track, but paused
        ("player-pauza", "Player x312 — Mozilla Firefox", False),  # one track too far
    ],
)
def test_window_titles_decide_the_result(tool, tmp_path, name, title, good):
    assert scenario(tool, name).check(tmp_path, [title]) == good


def test_files_decide_the_result(tool, tmp_path):
    write, create = scenario(tool, "kate-scrie"), scenario(tool, "dolphin-creeaza")
    write.start(tmp_path)
    assert not write.check(tmp_path, [])
    (tmp_path / "document.txt").write_text("Salut din Freefall\n", encoding="utf-8")
    assert write.check(tmp_path, [])

    create.start(tmp_path)
    assert not create.check(tmp_path, [])
    (tmp_path / "acte/New FolderArhiva").mkdir()
    assert not create.check(tmp_path, [])
    (tmp_path / "acte/New FolderArhiva").rename(tmp_path / "acte/Arhiva")
    assert create.check(tmp_path, [])


def test_summary_counts_only_verified_success(tool):
    outcomes = [tool.OUTCOMES[True, True], tool.OUTCOMES[False, True], tool.OUTCOMES[True, False]]
    results = [
        tool.Result("a", n, outcome, seconds=10.0 * n, approvals=["press Return"])
        for n, outcome in enumerate(outcomes, 1)
    ]
    text = tool.summary(results)
    assert "| a | 1/3 | 10 s | 3 | 1 × încheiat fără rezultat, 1 × efect corect, raportat ca oprit |" in text
    assert text.endswith("Total 1/3")


def test_refuses_the_real_display(tool, monkeypatch, tmp_path):
    monkeypatch.setenv("DISPLAY", ":99999")
    monkeypatch.setenv(tool.INNER, str(tmp_path))
    with pytest.raises((SystemExit, FileNotFoundError)):
        tool.require_private_display()
