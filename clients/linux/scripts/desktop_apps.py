"""Discover and launch visible Linux desktop entries through the system's GIO."""

from dataclasses import dataclass
import json
import re
import subprocess
import sys
import unicodedata


@dataclass(frozen=True)
class App:
    id: str
    name: str
    aliases: tuple[str, ...] = ()

    def open(self) -> None:
        if not _valid_id(self.id):
            raise RuntimeError("Identificator de aplicație invalid.")
        _run(self.id)


def _valid_id(value: str) -> bool:
    return bool(re.fullmatch(r"[\w][\w.+ -]*\.desktop", value))


def _run(*args: str) -> str:
    launch = bool(args) and args != ("--default-browser",)
    # Distribution bindings are often unavailable in the voice client's venv.
    try:
        return (
            subprocess.run(
                ["/usr/bin/python3", "-I", __file__, *args],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL if launch else subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=10,
                encoding="utf-8",
            ).stdout
            or ""
        )
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        if launch:
            raise RuntimeError("Nu am putut porni aplicația.") from exc
        raise RuntimeError("Nu pot citi lista de aplicații. Verifică instalarea python3-gi.") from exc


def apps() -> list[App]:
    try:
        entries = [App(id, name, (original,)) for id, name, original in json.loads(_run())]
    except (ValueError, TypeError) as exc:
        raise RuntimeError("Lista de aplicații este invalidă.") from exc
    return sorted(entries, key=lambda app: (app.name.casefold(), app.id))


def _visible_id(browser) -> str:
    if browser and browser.should_show() and not browser.get_is_hidden():
        return browser.get_id() or ""
    return ""


def default_browser() -> str | None:
    try:
        identifier = _run("--default-browser").strip()
    except RuntimeError:
        return None
    return identifier if _valid_id(identifier) else None


def _key(text: str) -> str:
    folded = unicodedata.normalize("NFD", text.casefold())
    return " ".join("".join(c for c in folded if not unicodedata.combining(c)).split())


def matches(query: str, applications: list[App]) -> list[App]:
    """Return all exact name or identifier matches, preserving ambiguity."""
    if not query.isprintable():
        return []
    query = _key(query)
    if not re.fullmatch(r"\w[\w.+ ()-]*", query) or re.search(r" -\S", query):
        return []
    names = {query}
    if query in {"firefox", "mozilla firefox"}:
        names.update(("firefox", "mozilla firefox", "firefox web browser"))
    return [
        app
        for app in applications
        if any(_key(label) in names for label in (app.name, *app.aliases, app.id, app.id.removesuffix(".desktop")))
    ]


def _desktop(entries, target: str | None) -> None:
    # Recheck visibility at launch time. Never interpret Exec or pass user arguments.
    rows = []
    for entry in entries:
        id = entry.get_id()
        if not id or not _valid_id(id) or entry.get_is_hidden() or not entry.should_show():
            continue
        if target is None:
            rows.append((id, entry.get_name(), entry.get_string("Name") or entry.get_name()))
        elif id == target:
            if not entry.launch([], None):
                raise SystemExit(1)
            return
    if target is not None:
        raise SystemExit(1)
    print(json.dumps(rows))


if __name__ == "__main__":
    from gi.repository import Gio

    if sys.argv[1:] == ["--default-browser"]:
        browser = Gio.AppInfo.get_default_for_uri_scheme("https")
        print(_visible_id(browser))
    else:
        _desktop(Gio.AppInfo.get_all(), sys.argv[1] if len(sys.argv) > 1 else None)
