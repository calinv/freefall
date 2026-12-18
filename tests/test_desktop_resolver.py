"""The local resolver sees identifiers, never titles or screen content."""

import pytest

from freefall.brain.desktop import resolve_desktop


def resolve(text, *apps, **fields):
    return resolve_desktop(dict(request_id="r", text=text, apps=list(apps), **fields))


@pytest.mark.parametrize(
    "text",
    [
        "Deschide browserul",
        "Deschide-mi browserul",
        "Poți să îmi deschizi browserul?",
        "Aș vrea să deschizi browser-ul",
        "I want you to open the browser",
        "Treci la browser!",
        "open the browser",
        "adu browserul în prim-plan",
        "Adu în față browser-ul",
        "Schimbă pe browserul web",
        "Please switch to my browser.",
        "Bring the browser to the front",
    ],
)
def test_selected_browser_first(text):
    assert resolve(text, "firefox", "google-chrome", selected=1, default_browser="firefox") == dict(
        action="focus", index=1
    )


def test_default_before_topmost_unless_selected_browser():
    apps = ("org.mozilla.firefox", "org.gnome.TextEditor", "msedge", "chromium")
    assert resolve("open my browser", *apps, selected=1, default_browser="microsoft-edge") == dict(
        action="focus", index=2
    )
    assert resolve("open my browser", *apps, selected=1, default_browser="brave") == dict(action="focus", index=0)
    assert resolve("open my browser", *reversed(apps)) == dict(action="focus", index=0)


@pytest.mark.parametrize(
    ("target", "app"),
    [
        ("Firefox", "org.mozilla.firefox"),
        ("Firefox", "firefox-esr"),
        ("Google Chrome", "com.google.Chrome"),
        ("Chrome", "google-chrome-stable"),
        ("Edge", "msedge"),
        ("Microsoft Edge", "microsoft-edge"),
        ("Chromium", "chromium-browser"),
        ("Brave", "com.brave.Browser"),
        ("Orbit", "org.orbit.Client.desktop"),
        ("Quill", "io.example.Quill"),
    ],
)
def test_named_window_overrides_selected_other_app(target, app):
    assert resolve(f"Treci la {target}", "org.gnome.Terminal", app, selected=0) == dict(action="focus", index=1)


def test_specific_target_preserves_order_and_selection():
    apps = ["orbit-helper", "orbit", "Orbit"]
    assert resolve("switch to Orbit", *apps) == dict(action="focus", index=1)
    assert resolve("switch to Orbit", *apps, selected=2) == dict(action="focus", index=2)
    assert resolve("Deschide Firefox", *apps, "chrome", default_browser="google-chrome") == dict(action="continue")


def test_generic_role_requires_a_whole_product_name():
    apps = ("org.orbit.Editor", "org.orbital.Client", "orbit.Client", "org.orbit.ClientHelper")
    assert resolve("switch to Orbit", *apps) == dict(action="continue")
    assert resolve("switch to Client", "org.orbit.Client", "io.quill.Client") == dict(action="continue")
    assert resolve("open browser", "org.orbit.Browser")["action"] == "ask"


def test_no_open_browser():
    assert resolve("Deschide browserul", "editor", default_browser="org.example.Custom") == dict(
        action="default_browser"
    )
    for result in (resolve("Open a browser"), resolve("treci la browser", "editor", default_browser="firefox")):
        assert result["action"] == "ask" and "browser" in result["message"]


@pytest.mark.parametrize(
    "text",
    [
        "Deschide browserul și caută ceva",
        "open Firefox and click",
        "open Chrome settings",
        "open https://firefox.com",
        "open firefox.com",
        "open new tab",
        "switch to the next tab",
        "press ctrl+t",
        "open orb",
    ],
)
def test_normal_tasks_continue(text):
    assert resolve(text, "firefox", "chrome", "orbit", default_browser="chrome") == dict(action="continue")


@pytest.mark.parametrize(
    "invalid",
    [
        {"request_id": "x" * 129},
        {"request_id": ""},
        {"request_id": 1},
        {"text": ""},
        {"text": True},
        {"text": "a" * 16001},
        {"apps": "firefox"},
        {"apps": [1]},
        {"apps": ["a" * 257]},
        {"apps": [""]},
        {"apps": ["a"] * 257},
        {"selected": True},
        {"selected": -1},
        {"selected": 1},
        {"selected": None},
        {"default_browser": ""},
        {"default_browser": 1},
        {"default_browser": "firefox.desktop"},
        {"default_browser": "a" * 257},
        {"titles": []},
    ],
)
def test_invalid_metadata(invalid):
    with pytest.raises(ValueError):
        resolve_desktop(dict(request_id="r", text="open browser", apps=["firefox"]) | invalid)


@pytest.mark.parametrize(
    "text",
    [
        "arata-mi fereastra firefox",
        "Arată-mi fereastra de Firefox, te rog!",
        "Arată mi Firefox",
        "Te rog, arată-mi fereastra de la Mozilla Firefox",
        "Poți să îmi arăți Firefox?",
        "Show me the Firefox window",
        "Show the browser",
    ],
)
def test_show_switches_to_named_window_without_visual_actions(text):
    assert resolve(text, "spotify", "org.mozilla.firefox", selected=0) == {"action": "focus", "index": 1}


def test_show_is_application_independent_and_requires_an_available_target():
    assert resolve("Arată-mi fereastra Quill", "io.example.Quill", "Orbit", selected=1) == dict(action="focus", index=0)
    for apps in [("spotify",), ("spotify", "firefox", "firefox")]:
        result = resolve("arata-mi fereastra firefox", *apps, selected=0)
        assert result["action"] == "ask" and "index" not in result
    assert resolve("Arată-mi fereastra Quill", "Orbit", selected=0)["action"] == "ask"


def test_application_mention_alone_is_never_permission_to_switch_or_click():
    for text in ["Vreau să ajung în Quill", "Zeig mir Quill", "Scrie Quill în câmp", "Nu trece la Quill"]:
        reply = resolve(text, "Orbit", "io.example.Quill", selected=0)
        assert reply["action"] == "ask" and reply["index"] == 1
    assert resolve("Scrie Quill în câmp", "Orbit", "io.example.Quill", selected=1) == dict(action="continue")
    assert resolve("Caută quill.com", "Orbit", "io.example.Quill", selected=0) == dict(action="continue")
