"""Resolve a whole desktop request locally against ordered application IDs."""

import re
import unicodedata

from ..instant import is_browser

_REQUEST = re.compile(
    r"(?:(?P<open>deschide(?:-mi)?|porneste(?:-mi)?|open|launch|start)|"
    r"treci (?:la|pe)|(?:schimba|comuta) (?:la|pe)|alege|selecteaza|foloseste|"
    r"switch to|select|focus|activate|adu in prim[- ]plan|adu in fata) (.+)"
    r"|(?:adu (.+) in (?:prim[- ]plan|fata)|bring (.+) to (?:the )?front)"
)
_BROWSER = re.compile(
    r"(?:(?:web )?browser(?:ul|-ul)?(?: web)?(?: meu| implicit)?|navigator(?:ul)?(?: web)?|default (?:web )?browser)"
)
# is_browser accepts arbitrary channel names. Limit those suffixes here so that
# e.g. "Firefox and open a tab" cannot match the application "Firefox".
_CHANNEL = re.compile(r" (?:stable|esr|beta|dev|nightly|canary|developer edition|technology preview)$")
_ALIASES = {
    "google chrome": "chrome",
    "googlechrome": "chrome",
    "mozilla firefox": "firefox",
    "microsoft edge": "msedge",
    "edge": "msedge",
    "brave browser": "brave",
    "bravebrowser": "brave",
    "chromium browser": "chromium",
    "zen browser": "zen",
    "gnome web": "epiphany",
}


def _key(value: str) -> str:
    folded = unicodedata.normalize("NFD", value.casefold())
    return " ".join("".join(c for c in folded if not unicodedata.combining(c)).split())


def _app(identifier: str) -> str:
    name = _key(identifier).removesuffix(".desktop")
    if name == "org.torproject.torbrowser-launcher":
        return "tor browser"
    # Reverse-DNS IDs may end in a generic role. Only use the preceding
    # component for those roles, never as a fallback for arbitrary products.
    parts = name.rsplit(".", 2)
    if len(parts) == 3 and parts[0] and parts[1] and parts[-1] in {"client", "browser"}:
        return parts[1]
    return parts[-1]


def _browser(name: str) -> str | None:
    base = _CHANNEL.sub("", name.replace("-", " "))
    base = _ALIASES.get(base, base)
    if " " in base and base not in {"tor browser", "mullvad browser", "naver whale"}:
        return None
    return base if is_browser(base) else None


def _identifier(value, limit=256):
    return isinstance(value, str) and 1 <= len(value) <= limit and value.isprintable() and bool(value.strip())


def _other_window(phrase, apps, selected):
    """A mention is evidence of ambiguity, never permission to act on a window."""
    current = selected if selected is not None else 0
    words = {word.strip(",;:!?()") for word in phrase.split()}
    products = {_browser(word) for word in words if word}
    products.discard(None)
    names = [_app(app) for app in apps]
    candidates = []
    for index, name in enumerate(names):
        if not name or name == "unknown" or names[current] == name:
            continue
        if name in words or _browser(name) in products or (" " in name and f" {name} " in f" {phrase} "):
            candidates.append(index)
    if len(candidates) == 1:
        return {"action": "ask", "index": candidates[0], "message": "Ai menționat o altă aplicație. Schimbi fereastra?"}
    if candidates:
        return {"action": "ask", "message": "Alege fereastra din listă înainte de comandă."}
    return {"action": "continue"}


def _show_target(phrase):
    # These are conveniences for standalone requests. Unknown wording goes
    # through the catalog check, independent of the language of the verb.
    for prefix in (
        "arata-mi ",
        "arata mi ",
        "arata ",
        "imi arati ",
        "poti sa-mi arati ",
        "poti sa imi arati ",
        "vreau sa vad ",
        "afiseaza ",
        "show me ",
        "show ",
    ):
        if phrase.startswith(prefix):
            return phrase[len(prefix) :].removesuffix(" window")
    return None


def resolve_desktop(data: dict) -> dict:
    """Return only a local action and, for focus, an index into this request."""
    if not isinstance(data, dict) or data.keys() - {"request_id", "text", "apps", "selected", "default_browser"}:
        raise ValueError("invalid desktop request")
    text, apps = data.get("text"), data.get("apps")
    selected, default = data.get("selected"), data.get("default_browser")
    if (
        not _identifier(data.get("request_id"), 128)
        or not isinstance(text, str)
        or not 1 <= len(text) <= 16000
        or not text.strip()
        or not isinstance(apps, list)
        or len(apps) > 256
        or not all(_identifier(app) for app in apps)
        or ("selected" in data and (type(selected) is not int or not 0 <= selected < len(apps)))
        or ("default_browser" in data and (not _identifier(default) or default.casefold().endswith(".desktop")))
    ):
        raise ValueError("invalid desktop request")

    phrase = _key(text).rstrip(".!?")
    phrase = re.sub(r"^(?:te rog|please),? |,? (?:te rog|please)$", "", phrase)
    phrase = re.sub(r"^(?:(?:poti|as vrea|vreau|te rog) sa (?:imi |mi )?|sa (?:imi )?)deschizi ", "deschide ", phrase)
    phrase = re.sub(r"^(?:can you|could you|i want you to) (?:please )?open ", "open ", phrase)
    request = _REQUEST.fullmatch(phrase)
    show = _show_target(phrase)
    if request:
        target = next(group for group in request.groups()[1:] if group)
    elif show:
        target = show
    else:
        return _other_window(phrase, apps, selected)
    # Even a compound request must not silently go to a different pinned app.
    onward = _other_window(phrase, apps, selected) if selected is not None or show else {"action": "continue"}
    explicit_window = target.startswith("fereastra ") or (show and phrase.endswith(" window"))
    target = re.sub(r"^(?:the|my|un|a|aplicatia|fereastra(?: de(?: la)?)?) ", "", target)
    if not re.fullmatch(r"\w[\w+ -]*", target) or target.isdecimal():
        return onward

    generic = bool(_BROWSER.fullmatch(target))
    named = _browser(re.sub(r"^browser(?:ul|-ul)? | browser$", "", target)) or _browser(target)
    if not generic and not named and re.search(r"\b(tab|tabul|fila|and|then|si|apoi|link|linkul)\b", target):
        return onward
    preferred = _app(default or "")
    preferred_browser = _browser(preferred)
    matches, defaults = [], []
    for index, app in enumerate(apps):
        name = _app(app)
        browser = _browser(name)
        if generic:
            is_default = bool(preferred and (name == preferred or (browser and browser == preferred_browser)))
            if not (browser or is_default):
                continue
            if is_default:
                defaults.append(index)
        elif not (named and named == browser) and name != target:
            continue
        matches.append(index)

    if matches:
        if show and not generic and len(matches) > 1 and selected not in matches:
            return {"action": "ask", "message": "Sunt mai multe ferestre potrivite. Alege una din listă."}
        return {"action": "focus", "index": selected if selected in matches else (defaults or matches)[0]}
    if generic:
        if request and request["open"] and default:
            return {"action": "default_browser"}
        return {
            "action": "ask",
            "message": "Nu găsesc un browser în zona partajată. Adu aici o fereastră de browser sau verifică browserul implicit.",
        }
    if explicit_window or (show and named):
        return {"action": "ask", "message": "Nu găsesc fereastra cerută în zona partajată. Verifică lista de ferestre."}
    return onward
