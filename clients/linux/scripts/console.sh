#!/bin/bash
# Keep the console, the selected client and the local brain alive between requests.
set -eu
cd "$(dirname "$0")/../../.."
python=.scratch/voice/bin/python
[[ -x "$python" ]] || python=python3
exec "$python" -m clients.linux.scripts.console "$@"
