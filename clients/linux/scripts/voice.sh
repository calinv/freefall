#!/bin/bash
# Local launcher for the Freefall checkout. Start the brain first on port 28765.
set -eu
cd "$(dirname "$0")/../../.."
python=.scratch/voice/bin/python
[[ -x "$python" ]] || python=python3
voice=("$python" clients/linux/scripts/voice.py --port 28765)
case "${1:-}" in
  --demo)
    # Keep the demo browser and the client on a dedicated accessibility bus.
    if [[ -z "${FREEFALL_DEMO_BUS:-}" ]]; then
      exec dbus-run-session -- env FREEFALL_DEMO_BUS=1 bash clients/linux/scripts/voice.sh "$@"
    fi
    unset WAYLAND_DISPLAY AT_SPI_BUS_ADDRESS
    export XDG_SESSION_TYPE=x11 GDK_BACKEND=x11 NO_AT_BRIDGE=0 GTK_A11Y=atspi
    /usr/libexec/at-spi-bus-launcher --launch-immediately &
    sleep .5
    shift
    profile=$(mktemp -d)
    pid=
    cleanup_demo() {
      if [[ -n "$pid" ]] && jobs -pr | grep -Fxq -- "$pid"; then
        kill "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
      fi
      rm -rf -- "${profile:?}"
    }
    trap cleanup_demo EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    echo "Firefox de test · profil temporar $profile"
    GDK_BACKEND=x11 MOZ_ENABLE_WAYLAND=0 MOZ_ACCESSIBILITY_ATSPI=1 \
      firefox --no-remote --new-instance --profile "$profile" \
      "file://$PWD/clients/linux/scripts/voice-demo.html" </dev/null >"$profile/firefox.log" 2>&1 &
    pid=$!
    sleep 4
    kill -0 "$pid" || { echo "Firefox nu a pornit."; exit 1; }
    echo 'Exemple: „Apasă pe butonul Plus”, „Apasă pe butonul Minus”, „Scrie Maria în câmpul Nume”.'
    "${voice[@]}" "$@" --x11 --app "pid:$pid"
    ;;
  *) exec "${voice[@]}" "$@" ;;
esac
