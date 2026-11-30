#!/usr/bin/env bash
# Import LCSC parts into lib/<lib_name>.* (see scripts/project.py):  scripts/add_part.sh C25804 C2040 [--overwrite]
source "$(dirname "$0")/_common.sh"
exec "$PY" "$REPO_ROOT/scripts/add_part.py" "$@"
