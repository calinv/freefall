#!/usr/bin/env bash
# Keep the optional Hermes Agent, including its Python runtime, out of Freefall's venv.
set -euo pipefail
cd "$(dirname "$0")/.."
version=1.0.7
archive=".scratch/hermes-$version.zip"
project=".scratch/hermes-agent-$version"
mkdir -p .scratch
if [[ ! -f "$archive" ]]; then
    curl -fsSL "https://codeload.github.com/NousResearch/hermes-agent/zip/refs/tags/v$version" -o "$archive.part"
    mv "$archive.part" "$archive"
fi
echo "a10d521e924ee3cdb267f1eb4b2a008bb7bb21ca32e8713544cc0d9aecf67599  $archive" | sha256sum --check
unzip -qn "$archive" -d .scratch
# Keep the tested Hermes dependency set. Freefall communicates over private JSON lines.
UV_PROJECT_ENVIRONMENT="$PWD/.scratch/hermes-venv" uv sync --project "$project" --frozen --python 3.14 --no-dev --extra mcp
