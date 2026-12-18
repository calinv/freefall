#!/usr/bin/env bash
# Authenticate Hermes without importing the Codex CLI's rotating credentials.
set -euo pipefail
cd "$(dirname "$0")/.."
python="${FREEFALL_HERMES_PYTHON:-.scratch/hermes-venv/bin/python}"
if [[ ! -x "$python" ]]; then
    echo "Instalează mai întâi Hermes cu scripts/install-hermes.sh." >&2
    exit 1
fi
umask 077
profile="$HOME/.local/share/freefall/hermes-codex"
mkdir -p "$profile"
if [[ -L "$profile" || ! -O "$profile" ]]; then
    echo "Directorul de autentificare Hermes nu este sigur." >&2
    exit 1
fi
chmod 700 "$profile"
echo "Conectează-te la ChatGPT pentru Hermes Agent. Oprește partajarea ecranului înainte de autentificare."
exec env -i HOME="$HOME" PATH="$PATH" LANG="${LANG:-C.UTF-8}" \
    DISPLAY="${DISPLAY:-}" WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-}" XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-}" \
    DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-}" \
    HERMES_HOME="$profile" CODEX_HOME="$profile/cli" PYTHON_DOTENV_DISABLED=1 \
    "$python" -I -m hermes_cli.main auth add openai-codex --type oauth --browser
