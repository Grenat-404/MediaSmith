#!/bin/sh
set -eu
repo_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repo_dir"
if unshare --net -- python3 deploy/network_lab.py "$$"; then
    exit 0
else
    exit $?
fi
