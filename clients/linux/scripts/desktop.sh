#!/bin/bash
# Run from the repository root so the desktop can find its local brain.
set -eu
cd "$(dirname "$0")/../../.."
desktop=clients/target/debug/freefall-desktop
if [[ ! -x "$desktop" ]] || [[ -n $(find clients/{desktop,linux,core,protocol}/{src,Cargo.toml} \
    clients/Cargo.toml clients/Cargo.lock -type f -newer "$desktop" -print -quit) ]]; then
    # Keep the optional build sysroot and toolchain out of the running app.
    (
        if [[ -f .scratch/linux-env.sh ]]; then
            source .scratch/linux-env.sh
        fi
        export CARGO_TARGET_DIR="$PWD/clients/target"
        cargo build --locked --manifest-path clients/Cargo.toml -p freefall-desktop --features pipewire
    )
fi
if [[ -z "${FREEFALL_CODEX_BIN:-}" && -x .scratch/desktop-codex/codex ]]; then
    export FREEFALL_CODEX_BIN="$PWD/.scratch/desktop-codex/codex"
fi
exec "$desktop" "$@"
