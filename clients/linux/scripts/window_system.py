"""Local window operations. Discovery is informational, never an input grant."""

import json
from pathlib import Path
import subprocess
from typing import Protocol

OPERATIONS = frozenset(
    {"list", "monitors", "stack", "window_region", "geometry", "check_points", "activate", "minimize", "close"}
)


def printable(value):
    # Captions and desktop file names are untrusted terminal output.
    return "".join(c if c.isprintable() else " " for c in value)[:160]


class WindowSystem(Protocol):
    """Regions and points are in the compositor's logical desktop coordinates.

    A request must recheck support, identity and scope at the compositor, even
    if an earlier discovery call reported that the operation was available.
    """

    name: str

    def operations(self) -> frozenset[str]: ...

    def request(self, action: str, **params) -> dict: ...


class KWin:
    name = "kwin"

    def operations(self) -> frozenset[str]:
        names = self.request("capabilities").get("operations")
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            raise RuntimeError("KWin nu a raportat operațiile disponibile.")
        return OPERATIONS.intersection(names)

    def request(self, action, **params):
        helper = Path(__file__).with_name("kwin_windows.py")
        try:
            proc = subprocess.run(
                ["/usr/bin/python3", "-I", str(helper)],
                input=json.dumps(dict(action=action, **params)),
                capture_output=True,
                encoding="utf-8",
                timeout=8,
            )
            if proc.returncode:
                raise RuntimeError(printable(proc.stderr.strip()) or "KWin nu a răspuns.")
            reply = json.loads(proc.stdout)
            if not isinstance(reply, dict) or "error" in reply:
                raise ValueError
            return reply
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError("Nu pot accesa ferestrele KDE prin KWin.") from exc


def local_system() -> WindowSystem:
    # Probe the session itself instead of trusting XDG_CURRENT_DESKTOP.
    return KWin()
