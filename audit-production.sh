#!/bin/sh
set -eu
if ! command -v python3 >/dev/null 2>&1; then
    printf '%s\n' 'NON VÉRIFIÉ | Python 3 est requis pour lancer cet audit.' >&2
    exit 2
fi
project_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$project_dir"
exec python3 deploy/audit_production.py "$@"
